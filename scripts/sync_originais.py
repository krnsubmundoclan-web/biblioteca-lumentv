#!/usr/bin/env python3
"""Gera `data/originais.json`: por plataforma, o que e original dela e o que so ficou conhecido por la.

Roda depois do sync_vod.py e le o que ele ja gravou em data/. Regras:
- Original: a emissora original (Wikidata P449) e a propria plataforma, ela produziu (P272), ou a Wikipedia em
  portugues lista como original e nada na Wikidata diz o contrario. Filme distribuido so por ela tambem conta.
- Famoso: o fornecedor poe na categoria dela, ou passou num canal que mora nela (Showtime, TV Globo), e popular e
  nao e original de outra. A categoria do fornecedor nunca torna um titulo original.
- Ficha trocada: dois titulos com o mesmo codigo do IMDb nao sao os dois certos; fica o que tem o nome da ficha.
- Ordem: os mais conhecidos primeiro (votos do IMDb). Nada e cortado pelos mais novos.
Se a Wikidata falhar, o arquivo anterior fica como esta.
"""
from __future__ import annotations

import concurrent.futures
import difflib
import gzip
import io
import json
import re
import sys
import time
import urllib.parse
import urllib.request
from typing import Any

try:
    from . import common, sync_extras
except ImportError:
    import common
    import sync_extras

RATINGS_URL = "https://datasets.imdbws.com/title.ratings.tsv.gz"
MIN_VOTOS_FAMOSO = 3000
# Novela e serie brasileira tem poucos votos no IMDb.
MIN_VOTOS_FAMOSO_BR = 100
MAX_FAMOSOS = 200
# Nome curto igual ao de outro titulo engana ("Up", "Dark"): pela Wikipedia, so nome com este tamanho.
MIN_NOME_WIKI = 6

# Filme mais velho que os originais da plataforma so esta no catalogo dela ("Enrolados" no Disney+).
FILMES_DESDE = {
    "netflix": 2015, "prime_video": 2015, "disney_plus": 2019, "max": 1990,
    "globoplay": 2018, "apple_tv": 2019, "paramount_plus": 2021, "crunchyroll": 2018,
}
# Donas do proprio canal: basta ela estar entre as emissoras, mesmo com uma parceira de fora (Chernobyl, HBO e Sky).
BASTA_UMA = {"max", "globoplay"}

# proprias: a plataforma. producao: a produtora dela. parceiras: canais cujo catalogo mora nela no Brasil.
PLATAFORMAS: dict[str, dict[str, tuple[str, ...]]] = {
    "netflix": {"proprias": ("Q907311",), "producao": ("Q907311", "Q116452644"), "parceiras": ()},
    "prime_video": {"proprias": ("Q4740856",), "producao": (), "parceiras": ()},
    "disney_plus": {"proprias": ("Q54958752",), "producao": (), "parceiras": ("Q104146224", "Q1630304", "Q108409114")},
    "max": {"proprias": ("Q65359104", "Q23633"), "producao": (), "parceiras": ("Q249892",)},
    "globoplay": {"proprias": ("Q10290155",), "producao": ("Q10290155",), "parceiras": ("Q3587",)},
    "apple_tv": {"proprias": ("Q62446736",), "producao": (), "parceiras": ()},
    "paramount_plus": {"proprias": ("Q27903045",), "producao": (), "parceiras": ("Q23589", "Q47460738")},
    "crunchyroll": {"proprias": ("Q1142035",), "producao": ("Q1142035",), "parceiras": ()},
}


# Logos oficiais (Wikimedia Commons), em PNG com fundo transparente.
_COMMONS = "https://commons.wikimedia.org/wiki/Special:FilePath/{}?width=500"
LOGOS = {
    "netflix": _COMMONS.format("Netflix%202015%20logo.svg"),
    "prime_video": _COMMONS.format("Prime%20Video%20logo%20%282024%29.svg"),
    "disney_plus": _COMMONS.format("Disney%2B%202024.svg"),
    "max": _COMMONS.format("HBO%20Max%20%282025%29.svg"),
    "globoplay": _COMMONS.format("Globoplay2020%20red.svg"),
    "apple_tv": _COMMONS.format("Apple%20TV%20logo.svg"),
    "paramount_plus": _COMMONS.format("Paramount%20Plus.svg"),
    "crunchyroll": _COMMONS.format("Crunchyroll%202024.svg"),
}


def consultar(sparql: str, timeout: int = 60) -> list[dict[str, Any]] | None:
    corpo = urllib.parse.urlencode({"query": sparql, "format": "json"}).encode()
    for tentativa in range(3):
        try:
            req = urllib.request.Request(
                sync_extras.WIKIDATA_SPARQL_URL,
                data=corpo,
                headers={"User-Agent": common.USER_AGENT, "Accept": "application/sparql-results+json"},
            )
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return json.loads(resp.read().decode("utf-8"))["results"]["bindings"]
        except Exception as exc:  # rede ou limite da Wikidata
            print(f"[WARN] Wikidata tentativa {tentativa + 1}: {type(exc).__name__}")
            time.sleep(4 * (tentativa + 1))
    return None


def ligacoes(imdbs: set[str]) -> dict[str, dict[str, set[str]]] | None:
    """imdb -> {"449": emissoras, "750": distribuidoras, "272": produtoras, "nome": chaves dos nomes}, so dos titulos em imdbs."""

    def da_plataforma(pedido: tuple[str, str]) -> list[dict[str, Any]] | None:
        prop, qid = pedido
        return consultar(f"SELECT DISTINCT ?imdb WHERE {{ ?x wdt:{prop} wd:{qid} ; wdt:P345 ?imdb }}")

    def detalhes(lote: list[str]) -> list[dict[str, Any]] | None:
        valores = " ".join(f'"{i}"' for i in lote)
        return consultar(
            f"""SELECT ?imdb ?p ?v WHERE {{ VALUES ?imdb {{ {valores} }} ?x wdt:P345 ?imdb .
  {{ ?x wdt:P449 ?v BIND("449" AS ?p) }} UNION {{ ?x wdt:P750 ?v BIND("750" AS ?p) }}
  UNION {{ ?x wdt:P272 ?v BIND("272" AS ?p) }}
  UNION {{ ?x rdfs:label ?v BIND("nome" AS ?p) FILTER(lang(?v) IN ("pt","pt-br","en","mul","es")) }} }}"""
        )

    pedidos = sorted({(p, q) for r in PLATAFORMAS.values() for g in r.values() for q in g for p in ("P449", "P750", "P272")})
    achados: set[str] = set()
    out: dict[str, dict[str, set[str]]] = {}
    # Primeiro quem toca numa plataforma; depois os detalhes so dos titulos que temos. Duas consultas por vez.
    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as fila:
        for pedido, linhas in zip(pedidos, fila.map(da_plataforma, pedidos)):
            if linhas is None:
                print(f"[WARN] Sem resposta para {pedido}.")
                return None
            achados |= {b["imdb"]["value"] for b in linhas} & imdbs
        ids = sorted(achados)
        print(f"[INFO] {len(ids)} titulos da biblioteca ligados a alguma plataforma.")
        for linhas in fila.map(detalhes, [ids[i : i + 250] for i in range(0, len(ids), 250)]):
            if linhas is None:
                return None
            for b in linhas:
                item = out.setdefault(b["imdb"]["value"], {"449": set(), "750": set(), "272": set(), "nome": set()})
                p, v = b["p"]["value"], b["v"]["value"]
                item[p].add(common.title_key(v) if p == "nome" else v.rsplit("/", 1)[-1])
    return out


def votos_imdb() -> dict[str, int]:
    try:
        req = urllib.request.Request(RATINGS_URL, headers={"User-Agent": common.USER_AGENT})
        with urllib.request.urlopen(req, timeout=60) as resp:
            texto = io.TextIOWrapper(gzip.GzipFile(fileobj=io.BytesIO(resp.read())), encoding="utf-8")
            next(texto)
            return {p[0]: int(p[2]) for p in (linha.rstrip("\n").split("\t") for linha in texto) if len(p) == 3}
    except Exception as exc:
        print(f"[WARN] Votos do IMDb indisponiveis: {type(exc).__name__}")
        return {}


def titulos_wiki() -> dict[str, set[str]]:
    out: dict[str, set[str]] = {}
    for plat in sync_extras.PLATFORM_DEFS:
        nomes: set[str] = set()
        for cat in plat["ptwiki_categories"]:
            nomes |= sync_extras._fetch_ptwiki_category_titles(cat)
        out[plat["id"]] = {n for n in nomes if len(n) >= MIN_NOME_WIKI}
    return out


def nome_confere(chave: str, nomes: set[str]) -> bool:
    """O titulo da lista e o da ficha? ("lacasadepapelberlim" e "berlim", "thechosenosescolhidos" e "thechosen")."""
    for n in nomes:
        if n and (n == chave or min(len(n), len(chave)) >= 4 and (n in chave or chave in n)):
            return True
    return False


def donos(itens: list[dict[str, Any]], lig: dict[str, dict[str, set[str]]]) -> dict[tuple[str, str], str]:
    """(tipo, imdb) -> nome do titulo dono do codigo. A biblioteca as vezes liga dois titulos ao mesmo registro:
    vale o de nome igual ao da ficha, depois o de nome mais parecido e, sem nome que decida, o mais antigo."""
    melhor: dict[tuple[str, str], tuple[tuple[float, int], str]] = {}
    for it in itens:
        imdb = str(it.get("imdbId") or "")
        nome = str(it.get("key") or "").split("|")[0]
        if not imdb or not nome:
            continue
        nomes = lig[imdb]["nome"] if imdb in lig else set()
        parecido = 0.0
        if nome in nomes:
            parecido = 2.0
        elif nome_confere(nome, nomes):
            parecido = max(difflib.SequenceMatcher(None, nome, n).ratio() for n in nomes)
        nota = (parecido, -(common.to_int(it.get("year"), 0) or 9999))
        cod = (it["contentType"], imdb)
        if cod not in melhor or nota > melhor[cod][0]:
            melhor[cod] = (nota, nome)
    return {k: v[1] for k, v in melhor.items()}


def do_fornecedor(categorias: list[str]) -> set[str]:
    cats = common.normalize_ascii(" | ".join(categorias or []))
    return {
        p["id"]
        for p in sync_extras.PLATFORM_DEFS
        if any(re.search(rf"\b{re.escape(h)}\b", cats) for h in p["xtream_hints"])
    }


def classificar(
    tipo: str,
    chave: str,
    ano: int,
    marcadas: set[str],
    lig: dict[str, set[str]] | None,
    wiki: dict[str, set[str]],
) -> tuple[set[str], set[str]]:
    """(plataformas de que e original, plataformas em que e conhecido). marcadas: as do fornecedor."""
    lig = lig or {}
    emissoras, distrib, produtoras = (lig.get(k) or set() for k in ("449", "750", "272"))
    originais: set[str] = set()
    famosas: set[str] = set(marcadas)
    for pid, regra in PLATAFORMAS.items():
        proprias, producao, parceiras = (set(regra[k]) for k in ("proprias", "producao", "parceiras"))
        na_wiki = chave in wiki.get(pid, set())
        if emissoras & proprias:
            da_casa = emissoras <= proprias or pid in BASTA_UMA or na_wiki
        else:
            da_casa = na_wiki and not emissoras
        if tipo == "movie":
            if ano and ano < FILMES_DESDE[pid]:
                continue
            # Varias distribuidoras por pais nao quer dizer nada (Blade Runner 2049 e a Netflix).
            da_casa = da_casa and not (distrib - proprias - producao) or bool(distrib) and distrib <= (proprias | producao)
        if da_casa or produtoras & producao:
            originais.add(pid)
        elif tipo == "series" and emissoras & parceiras:
            famosas.add(pid)
    return originais, set() if originais else famosas


def montar(
    itens: list[dict[str, Any]],
    lig: dict[str, dict[str, set[str]]],
    wiki: dict[str, set[str]],
    votos: dict[str, int],
    agora: int,
) -> dict[str, Any]:
    originais: dict[str, list[dict[str, Any]]] = {p: [] for p in PLATAFORMAS}
    famosos: dict[str, list[dict[str, Any]]] = {p: [] for p in PLATAFORMAS}
    # Mesmo codigo do IMDb em titulos diferentes: quem tem o nome da ficha fica, os outros perdem o codigo.
    certos: set[tuple[str, str]] = set()
    dono = donos(itens, lig)
    for it in itens:
        imdb = str(it.get("imdbId") or "")
        if imdb in lig and nome_confere(str(it.get("key") or "").split("|")[0], lig[imdb]["nome"]):
            certos.add((it["contentType"], imdb))
    for it in itens:
        chave = str(it.get("key") or "")
        if not chave:
            continue
        tipo = "movie" if it.get("contentType") == "movie" else "series"
        imdb = str(it.get("imdbId") or "")
        nome = chave.split("|")[0]
        marcadas = do_fornecedor(it.get("categories") or [])
        if imdb and dono.get((it["contentType"], imdb)) != nome:
            # O registro e de outro titulo. Se este traz o nome da ficha inteiro, e o mesmo titulo repetido na lista.
            if not any(len(n) >= 4 and n in nome for n in lig.get(imdb, {}).get("nome", ())):
                imdb = ""
        ficha = lig.get(imdb)
        if ficha and not nome_confere(nome, ficha["nome"]) and ((tipo, imdb) in certos or marcadas):
            # Sem o nome da ficha: so vale se o fornecedor aponta a mesma plataforma e ninguem mais usa o codigo.
            so_ele = (tipo, imdb) not in certos
            if not (so_ele and classificar(tipo, nome, 0, set(), ficha, {})[0] & marcadas):
                ficha, imdb = None, ""
        o, f = classificar(tipo, nome, common.to_int(it.get("year"), 0) or 0, marcadas, ficha, wiki)
        if not o and not f:
            continue
        n = votos.get(imdb, 0)
        if n >= 50000 and not ficha and (common.to_int(it.get("year"), 0) or 0) >= time.gmtime(agora).tm_year:
            # Estreia deste ano com votos de classico e sem ficha que confirme: registro trocado.
            n, imdb = 0, ""
        entrada = {
            "key": chave,
            "contentType": tipo,
            "title": it.get("title", ""),
            "year": it.get("year"),
            "imdbId": imdb,
            "votes": n,
        }
        for pid in o:
            originais[pid].append(entrada)
        for pid in f:
            if n >= (MIN_VOTOS_FAMOSO_BR if pid == "globoplay" else MIN_VOTOS_FAMOSO):
                famosos[pid].append(entrada)

    def ordem(e: dict[str, Any]) -> tuple[int, str]:
        return -e["votes"], e["title"]

    secoes = []
    for pid in PLATAFORMAS:
        lista = sorted(originais[pid], key=ordem)
        conhecidos = sorted(famosos[pid], key=ordem)[:MAX_FAMOSOS]
        if not lista and not conhecidos:
            continue
        secoes.append(
            {
                "id": pid,
                "title": sync_extras.PLATFORM_TITLES[pid],
                "logo": LOGOS.get(pid, ""),
                "total": len(lista),
                "moviesCount": sum(e["contentType"] == "movie" for e in lista),
                "seriesCount": sum(e["contentType"] == "series" for e in lista),
                "items": lista,
                "famous": conhecidos,
            }
        )
    return {"version": 2, "updatedAt": agora, "sections": secoes}


def ler_itens() -> list[dict[str, Any]]:
    data = common.get_project_root() / "data"
    out: list[dict[str, Any]] = []
    for arq in sorted((data / "filmes").glob("*.json")):
        doc = common.load_json_file(arq, {})
        for it in doc.get("items") or doc.get("movies") or []:
            out.append({**it, "contentType": "movie"})
    for it in common.load_json_file(data / "series_index.json", {}).get("items") or []:
        out.append({**it, "contentType": "series"})
    return out


def main() -> int:
    itens = ler_itens()
    if not itens:
        print("[WARN] Biblioteca vazia; originais preservados.")
        return 0
    with concurrent.futures.ThreadPoolExecutor(max_workers=3) as fila:
        f_lig, f_votos, f_wiki = fila.submit(ligacoes, {str(i.get("imdbId") or "") for i in itens}), fila.submit(votos_imdb), fila.submit(titulos_wiki)
        lig, votos, wiki = f_lig.result(), f_votos.result(), f_wiki.result()
    # Sem a Wikidata ou sem os votos o resultado sairia pior que o de antes.
    if not lig or not votos:
        print("[WARN] Fontes fora do ar; originais anteriores preservados.")
        return 0
    doc = montar(itens, lig, wiki, votos, int(time.time()))
    common.atomic_write_json(common.get_project_root() / "data" / "originais.json", doc, compact=True)
    print("[OK] " + ", ".join(f"{s['id']}={s['total']} originais/{len(s['famous'])} famosos" for s in doc["sections"]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
