"""Sinopse sempre em portugues e so com a historia.

Roda depois do sync_vod.py e mexe apenas no campo "summary" dos shards. Para cada titulo:
1. data/sinopses_pt.json (escrita a mao, por imdbId) ganha de tudo;
2. texto em portugues que ja conta a historia fica como esta;
3. texto em ingles e traduzido; ficha tecnica (elenco, ano, direcao) ou vazio usa a historia do
   Cinemeta, traduzida. Sem fonte nenhuma, o titulo fica como estava: nada e inventado.

As traducoes ficam em data/traducoes/ (chave: hash do texto em ingles), entao cada texto e
traduzido uma vez so. O que nao couber no tempo da rodada (MINUTOS_TRADUCAO) continua na proxima.
O tradutor (modelo aberto, roda no proprio Action, sem chave) so e carregado se houver o que traduzir.
"""

from __future__ import annotations

import hashlib
import os
import re
import sys
import time
from typing import Any, Callable

try:
    from . import common, sync_cinemeta, sync_open_meta
except ImportError:
    import common
    import sync_cinemeta
    import sync_open_meta

MODELO = "Helsinki-NLP/opus-mt-tc-big-en-pt"
LOTE = 16
MAX_CINEMETA = int(os.environ.get("MAX_CINEMETA_SINOPSES", "4000"))
MINUTOS = float(os.environ.get("MINUTOS_TRADUCAO", "90"))

INGLES = re.compile(
    r"\b(?:the|and|of|to|with|his|her|their|from|who|is|are|an|in|for|by|on|when|they|that|he|she|after|into|at|this|it|its)\b", re.I
)
PORTUGUES = re.compile(
    r"\b(?:de|da|do|dos|das|que|um|uma|e|em|na|no|os|para|com|seu|sua|por|ao|se|não|é|mais|ele|ela)\b", re.I
)
FICHA = re.compile(
    r"\b(?:é|foi|são) (?:um|uma|o|a)\b.{0,60}\b(?:filme|longa|curta|série|minissérie|telessérie|novela|telenovela|documentário|animação|anime|programa|sitcom)"
    r"|\b(?:dirigid|estrelad|protagonizad|produzid|lançad|exibid|roteirizad)[oa]s? (?:\w+ ){0,3}?(?:por|pel[oa]s?|em)\b|\broteiro de\b",
    re.I,
)
FRASE = re.compile(r"(?<=[.!?…])\s+(?=[\"“'A-Z0-9])")


def em_ingles(texto: str) -> bool:
    en, pt = len(INGLES.findall(texto)), len(PORTUGUES.findall(texto))
    return en > pt


def serve(texto: str) -> bool:
    """Ja esta em portugues e conta a historia."""
    return bool(texto) and not em_ingles(texto) and not FICHA.search(texto)


def marca(texto: str) -> str:
    return hashlib.sha1(texto.encode("utf-8")).hexdigest()[:16]


def carregar_tradutor() -> Callable[[list[str]], list[str]]:
    import torch
    from transformers import MarianMTModel, MarianTokenizer

    torch.set_num_threads(os.cpu_count() or 2)
    tok = MarianTokenizer.from_pretrained(MODELO)
    modelo = MarianMTModel.from_pretrained(MODELO).eval()

    def traduzir(frases: list[str]) -> list[str]:
        entrada = tok([">>pob<< " + f for f in frases], return_tensors="pt", padding=True, truncation=True, max_length=256)
        with torch.inference_mode():
            saida = modelo.generate(**entrada, num_beams=4, max_new_tokens=256)
        return [tok.decode(s, skip_special_tokens=True).strip() for s in saida]

    return traduzir


def boa(original: str, pt: str) -> bool:
    """Barra traducao vazia, repetida em laco ou que continuou em ingles."""
    if len(pt) < 20 or em_ingles(pt) or not (0.5 < len(pt) / max(1, len(original)) < 2.2):
        return False
    palavras = pt.lower().split()
    return len(set(palavras)) > len(palavras) * 0.4


def traduzir_tudo(textos: list[str], auto: dict[str, str], salvar: Callable[[], None], tradutor=None) -> int:
    """Traduz por frase (o modelo rende mais assim) ate acabar a lista ou o tempo."""
    if not textos:
        return 0
    fim = time.monotonic() + MINUTOS * 60
    tradutor = tradutor or carregar_tradutor()
    feitas = 0
    for i in range(0, len(textos), LOTE):
        if time.monotonic() > fim:
            print(f"[INFO] Tempo da rodada acabou; faltam {len(textos) - i} textos para a proxima.")
            break
        grupo = textos[i : i + LOTE]
        partes = [FRASE.split(t) for t in grupo]
        # Frases de tamanho parecido juntas: menos preenchimento, mais rapido.
        soltas = [(g, n, f) for g, p in enumerate(partes) for n, f in enumerate(p)]
        soltas.sort(key=lambda x: len(x[2]))
        prontas: dict[tuple[int, int], str] = {}
        for j in range(0, len(soltas), LOTE):
            b = soltas[j : j + LOTE]
            for (g, n, _), pt in zip(b, tradutor([x[2] for x in b])):
                prontas[(g, n)] = pt
        for g, t in enumerate(grupo):
            pt = " ".join(prontas[(g, n)] for n in range(len(partes[g])))
            auto[marca(t)] = pt if boa(t, pt) else ""
            feitas += 1
        if (i // LOTE) % 100 == 99:
            salvar()
            print(f"[INFO] {feitas}/{len(textos)} textos traduzidos.")
    salvar()
    return feitas


def prioridade(item: dict[str, Any]) -> tuple[int, int]:
    """Lancamentos e titulos novos primeiro."""
    lancamento = any("LANÇAMENTO" in str(c).upper() for c in item.get("categories") or [])
    return (0 if lancamento else 1, -(common.to_int(item.get("year"), 0) or 0))


def main(tradutor=None) -> int:
    data = common.get_project_root() / "data"
    mao: dict[str, str] = common.load_json_file(data / "sinopses_pt.json", {})
    guardadas = data / "traducoes"
    auto: dict[str, str] = {}
    for letra in "0123456789abcdef":
        auto.update(common.load_json_file(guardadas / f"{letra}.json", {}))
    # imdbId -> texto em ingles do Cinemeta
    historia: dict[str, str] = common.load_json_file(guardadas / "historia.json", {})

    def salvar() -> None:
        for letra in "0123456789abcdef":
            parte = {k: v for k, v in sorted(auto.items()) if k[0] == letra}
            if parte:
                common.atomic_write_json(guardadas / f"{letra}.json", parte)
        common.atomic_write_json(guardadas / "historia.json", dict(sorted(historia.items())))

    shards = []
    for pasta, tipo in (("filmes", "movie"), ("series", "series")):
        for arq in sorted((data / pasta).glob("*.json")):
            shards.append((arq, tipo, common.load_json_file(arq, {})))

    titulos = [(t, o) for _, t, d in shards for o in d.get("items", [])]
    titulos.sort(key=lambda x: prioridade(x[1]))
    faltam = [(t, o) for t, o in titulos if o.get("imdbId") not in mao and not serve(str(o.get("summary") or ""))]

    # Ficha tecnica ou vazio: pede a historia em ingles (uma vez por titulo).
    pedir = list(dict.fromkeys(
        (t, o["imdbId"]) for t, o in faltam
        if o.get("imdbId") and o["imdbId"] not in historia and not em_ingles(str(o.get("summary") or ""))
    ))[:MAX_CINEMETA]
    achados = sync_cinemeta.batch_fetch_cinemeta(pedir)
    for par, meta in achados.items():
        texto = sync_open_meta.truncate_summary(meta.get("description"), 400)
        historia[par[1]] = texto if em_ingles(texto) else ""
    print(f"[INFO] {len(faltam)} titulos sem historia em portugues; {len(pedir)} consultados no Cinemeta.")

    def origem(o: dict[str, Any]) -> str:
        texto = str(o.get("summary") or "")
        return texto if texto and em_ingles(texto) else historia.get(o.get("imdbId") or "", "")

    textos = list(dict.fromkeys(x for x in (origem(o) for _, o in faltam) if x and marca(x) not in auto))
    episodios = [
        e for _, _, d in shards for o in d.get("items", []) for s in o.get("seasons") or [] for e in s.get("episodes") or []
        if em_ingles(str(e.get("summary") or ""))
    ]
    textos += [x for x in dict.fromkeys(str(e["summary"]) for e in episodios) if marca(x) not in auto]
    reviews_en = [
        r
        for _, o in titulos
        for r in (o.get("reviews") or [])
        if isinstance(r, dict) and r.get("text") and em_ingles(str(r.get("text") or ""))
    ]
    textos += [x for x in dict.fromkeys(str(r["text"]) for r in reviews_en) if marca(x) not in auto]
    print(f"[INFO] {len(textos)} textos para traduzir.")
    feitas = 0
    try:
        feitas = traduzir_tudo(textos, auto, salvar, tradutor)
    except Exception as erro:  # tradutor fora do ar: aplica o que ja existe e tenta na proxima
        print(f"[WARN] Tradutor indisponivel: {erro}")
    salvar()

    trocados = 0

    def novo(o: dict[str, Any]) -> str:
        atual = str(o.get("summary") or "")
        if o.get("imdbId") in mao:
            return mao[o["imdbId"]]
        if serve(atual):
            return atual
        return auto.get(marca(origem(o)), "") or atual

    for e in episodios:
        pt = auto.get(marca(str(e["summary"])), "")
        if pt:
            e["summary"] = pt
            trocados += 1
    for r in reviews_en:
        orig_txt = str(r.get("text") or "")
        if not em_ingles(orig_txt):
            if r.get("lang") != "pt":
                r["lang"] = "pt"
                trocados += 1
            continue
        pt = auto.get(marca(orig_txt), "")
        if pt:
            r["text"] = pt
            r["lang"] = "pt"
            trocados += 1
    indice = common.load_json_file(data / "series_index.json", {})
    por_chave: dict[str, str] = {}
    for _, tipo, d in shards:
        for o in d.get("items", []):
            pt = novo(o)
            if pt != str(o.get("summary") or ""):
                o["summary"] = pt
                trocados += 1
            if tipo == "series":
                por_chave[str(o.get("key"))] = pt
    for o in indice.get("items", []):
        o["summary"] = por_chave.get(str(o.get("key")), o.get("summary"))

    if trocados:
        agora = int(time.time())
        for arq, _, d in shards:
            d["updatedAt"] = agora
            common.atomic_write_json(arq, d, compact=True)
        if indice:
            indice["updatedAt"] = agora
            common.atomic_write_json(data / "series_index.json", indice, compact=True)
        # O app so baixa a letra de novo quando esta data muda.
        manifesto = common.load_json_file(data / "manifest.json", {})
        manifesto["updatedAt"] = agora
        common.atomic_write_json(data / "manifest.json", manifesto)
    sem = sum(1 for _, o in titulos if not serve(str(o.get("summary") or "")) and o.get("imdbId") not in mao)
    print(f"[OK] {feitas} traduzidos agora, {trocados} textos trocados, {sem} titulos ainda sem historia em portugues.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
