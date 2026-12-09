"""Enriquecimento com fontes abertas gratuitas: Wikidata (CC0), Wikipedia PT (CC BY-SA) e TVmaze (CC BY-SA).

Fornece:
- Lookup em lote na Wikidata por IMDb IDs (ptwiki, ano, generos, tvmazeId, tvdbId, logo)
- Busca na Wikidata em portugues para titulos sem IMDb ID
- Sinopses em portugues em lote via MediaWiki API da Wikipedia PT
- Series (backdrop 16:9 + episodios completos) via TVmaze por tvmazeId / imdbId / tvdbId / titulo
"""

from __future__ import annotations

import concurrent.futures
import re
import time
import urllib.parse
from typing import Any

try:
    from . import common
except ImportError:
    import common

WIKIDATA_SPARQL_URL = "https://query.wikidata.org/sparql"
WIKIDATA_API_URL = "https://www.wikidata.org/w/api.php"
WIKIPEDIA_PT_API_URL = "https://pt.wikipedia.org/w/api.php"

MEDIA_DESC_HINTS = (
    "film",
    "filme",
    "movie",
    "television",
    "televisão",
    "televisao",
    "série",
    "serie",
    "series",
    "telenovela",
    "novela",
    "anime",
    "animação",
    "animacao",
    "minissérie",
    "minisserie",
    "miniseries",
    "sitcom",
    "documentário",
    "documentario",
    "documentary",
)

BAD_DESC_HINTS = (
    "banda",
    "band",
    "álbum",
    "album",
    "canção",
    "cancao",
    "song",
    "single",
    "livro",
    "book",
    "romance de",
    "novel by",
    "bairro",
    "neighborhood",
    "município",
    "municipio",
    "personagem",
    "character",
    "video game",
    "jogo eletrônico",
)


def upgrade_https(url: str | None) -> str:
    """Garante URL HTTPS valida para imagens publicas."""
    raw = str(url or "").strip()
    if not raw:
        return ""
    if raw.startswith("http://"):
        raw = "https://" + raw[len("http://") :]
    return raw if raw.startswith("https://") else ""


def truncate_summary(text: str | None, limit: int = 600) -> str:
    """Limpa HTML e limita sinopse em texto puro ate ~600 caracteres."""
    cleaned = common.strip_html(text)
    if not cleaned or cleaned.lower() == "null":
        return ""
    if len(cleaned) <= limit:
        return cleaned
    cut = cleaned[: limit - 3].rsplit(" ", 1)[0].rstrip(" ,;:-")
    return (cut or cleaned[: limit - 3]) + "..."


def query_wikidata_sparql_by_imdb(
    imdb_ids: list[str],
    batch_size: int = 40,
    max_workers: int = 2,
) -> dict[str, dict[str, Any]]:
    """Consulta Wikidata SPARQL em lotes leves e paralelos de IMDb IDs."""
    results: dict[str, dict[str, Any]] = {}
    unique_ids = [i for i in dict.fromkeys(imdb_ids) if i and i.startswith("tt")]
    if not unique_ids:
        return results

    headers = {"Accept": "application/sparql-results+json"}
    batches = [unique_ids[s : s + batch_size] for s in range(0, len(unique_ids), batch_size)]

    def run_batch(batch: list[str]) -> list[dict[str, Any]]:
        values_clause = " ".join(f'"{i}"' for i in batch)
        sparql = f"""
SELECT ?imdb ?ptwiki ?tvmaze ?tvdb
       (MIN(YEAR(?pub)) AS ?year)
       (SAMPLE(?logo) AS ?logoUrl)
WHERE {{
  VALUES ?imdb {{ {values_clause} }}
  ?item wdt:P345 ?imdb .
  OPTIONAL {{ ?item wdt:P577 ?pub . }}
  OPTIONAL {{ ?item wdt:P8600 ?tvmaze . }}
  OPTIONAL {{ ?item wdt:P4835 ?tvdb . }}
  OPTIONAL {{ ?item wdt:P154 ?logo . }}
  OPTIONAL {{
    ?article schema:about ?item ;
             schema:isPartOf <https://pt.wikipedia.org/> ;
             schema:name ?ptwiki .
  }}
}}
GROUP BY ?imdb ?ptwiki ?tvmaze ?tvdb
"""
        url = f"{WIKIDATA_SPARQL_URL}?{urllib.parse.urlencode({'query': sparql, 'format': 'json'})}"
        payload = common.fetch_json(url, headers=headers, timeout=30, retries=1)
        time.sleep(0.25)
        if not isinstance(payload, dict):
            return []
        parsed: list[dict[str, Any]] = []
        for row in (payload.get("results") or {}).get("bindings") or []:
            imdb = (row.get("imdb") or {}).get("value", "").strip()
            if not imdb:
                continue
            parsed.append(
                {
                    "imdbId": imdb,
                    "ptwiki": (row.get("ptwiki") or {}).get("value", "").strip(),
                    "tvmazeId": (row.get("tvmaze") or {}).get("value", "").strip(),
                    "tvdbId": (row.get("tvdb") or {}).get("value", "").strip(),
                    "year": common.to_int((row.get("year") or {}).get("value")),
                    "logo": upgrade_https((row.get("logoUrl") or {}).get("value")),
                    "genres": [],
                }
            )
        return parsed

    with concurrent.futures.ThreadPoolExecutor(max_workers=max_workers) as pool:
        for batch_entries in pool.map(run_batch, batches):
            for entry in batch_entries:
                imdb = entry["imdbId"]
                prev = results.get(imdb)
                if prev is None or (entry["ptwiki"] and not prev.get("ptwiki")):
                    results[imdb] = entry
    return results


def search_wikidata_entity_pt(title: str, expected_kind: str) -> dict[str, Any] | None:
    """Busca entidade de filme ou serie na Wikidata usando o titulo em portugues."""
    if not title:
        return None
    params = urllib.parse.urlencode(
        {
            "action": "wbsearchentities",
            "search": title,
            "language": "pt",
            "uselang": "pt",
            "type": "item",
            "limit": 5,
            "format": "json",
        }
    )
    data = common.fetch_json(f"{WIKIDATA_API_URL}?{params}", timeout=15, retries=1)
    time.sleep(0.15)
    if not isinstance(data, dict):
        return None

    candidates = data.get("search") or []
    best_qid = ""
    for cand in candidates:
        if not isinstance(cand, dict):
            continue
        desc = common.normalize_ascii(cand.get("description") or "")
        if any(bad in desc for bad in BAD_DESC_HINTS):
            continue
        if expected_kind == "movie" and any(k in desc for k in ("filme", "film", "movie", "longa")):
            best_qid = str(cand.get("id") or "")
            break
        if expected_kind == "series" and any(
            k in desc for k in ("serie", "series", "television", "televisao", "novela", "anime", "sitcom", "minisserie")
        ):
            best_qid = str(cand.get("id") or "")
            break
        if not best_qid and any(k in desc for k in MEDIA_DESC_HINTS):
            best_qid = str(cand.get("id") or "")

    if not best_qid:
        return None

    ent_params = urllib.parse.urlencode(
        {
            "action": "wbgetentities",
            "ids": best_qid,
            "props": "labels|claims|sitelinks",
            "languages": "pt-br|pt|en",
            "sitefilter": "ptwiki",
            "format": "json",
        }
    )
    ent_data = common.fetch_json(f"{WIKIDATA_API_URL}?{ent_params}", timeout=15, retries=1)
    time.sleep(0.15)
    entity = ((ent_data or {}).get("entities") or {}).get(best_qid)
    if not isinstance(entity, dict):
        return None

    claims = entity.get("claims") or {}

    def first_claim_str(prop: str) -> str:
        arr = claims.get(prop) or []
        if not arr:
            return ""
        val = ((arr[0].get("mainsnak") or {}).get("datavalue") or {}).get("value")
        return str(val).strip() if val else ""

    # Ano de lancamento (P577)
    year: int | None = None
    for cl in claims.get("P577") or []:
        tval = (((cl.get("mainsnak") or {}).get("datavalue") or {}).get("value") or {})
        if isinstance(tval, dict) and tval.get("time"):
            y = common.extract_year(tval["time"])
            if y and (year is None or y < year):
                year = y

    ptwiki = str((((entity.get("sitelinks") or {}).get("ptwiki") or {}).get("title")) or "").strip()
    labels = entity.get("labels") or {}
    orig_label = str((labels.get("en") or labels.get("pt-br") or labels.get("pt") or {}).get("value") or "").strip()
    logo_file = first_claim_str("P154")
    logo_url = (
        f"https://commons.wikimedia.org/wiki/Special:FilePath/{urllib.parse.quote(logo_file)}"
        if logo_file
        else ""
    )

    return {
        "qid": best_qid,
        "imdbId": first_claim_str("P345"),
        "tvdbId": first_claim_str("P4835"),
        "tvmazeId": first_claim_str("P8600"),
        "year": year,
        "ptwiki": ptwiki,
        "englishTitle": orig_label,
        "logo": logo_url,
    }


def fetch_wikipedia_pt_summaries(
    ptwiki_titles: list[str],
    batch_size: int = 25,
    max_workers: int = 4,
) -> dict[str, str]:
    """Busca sinopses em portugues em lote paralelo na Wikipedia PT (ate 600 chars)."""
    summaries: dict[str, str] = {}
    clean_titles = [t for t in dict.fromkeys(ptwiki_titles) if t]
    if not clean_titles:
        return summaries

    batches = [clean_titles[s : s + batch_size] for s in range(0, len(clean_titles), batch_size)]

    def run_batch(batch: list[str]) -> dict[str, str]:
        out: dict[str, str] = {}
        params = urllib.parse.urlencode(
            {
                "action": "query",
                "prop": "extracts",
                "exintro": "1",
                "explaintext": "1",
                "exchars": "600",
                "redirects": "1",
                "titles": "|".join(batch),
                "format": "json",
            }
        )
        data = common.fetch_json(f"{WIKIPEDIA_PT_API_URL}?{params}", timeout=20, retries=1)
        if not isinstance(data, dict):
            return out

        query_node = data.get("query") or {}
        norm_map = {n["to"]: n["from"] for n in query_node.get("normalized") or [] if "from" in n and "to" in n}
        redir_map = {r["to"]: r["from"] for r in query_node.get("redirects") or [] if "from" in r and "to" in r}

        for page in (query_node.get("pages") or {}).values():
            if not isinstance(page, dict) or page.get("missing") is not None:
                continue
            page_title = str(page.get("title") or "")
            extract = truncate_summary(page.get("extract"), 600)
            if not extract:
                continue
            if "pode referir-se a:" in extract.lower() or "desambiguação" in extract.lower():
                continue

            orig = redir_map.get(page_title, page_title)
            orig = norm_map.get(orig, orig)
            out[page_title] = extract
            out[orig] = extract
        return out

    with concurrent.futures.ThreadPoolExecutor(max_workers=max_workers) as pool:
        for part in pool.map(run_batch, batches):
            summaries.update(part)

    return summaries


def search_wikipedia_pt_summaries_by_title(
    items: list[tuple[str, str]],
    max_workers: int = 1,
) -> dict[str, str]:
    """Busca direta na Wikipedia PT para titulos sem ptwiki ligado na Wikidata.

    Recebe lista de (key, query_title) e retorna {key: summary_pt}.
    """
    if not items:
        return {}
    results: dict[str, str] = {}

    def search_one(pair: tuple[str, str]) -> tuple[str, str]:
        key, title = pair
        params = urllib.parse.urlencode(
            {
                "action": "query",
                "list": "search",
                "srsearch": title,
                "srlimit": "3",
                "format": "json",
            }
        )
        data = common.fetch_json(f"{WIKIPEDIA_PT_API_URL}?{params}", timeout=12, retries=1)
        time.sleep(0.25)
        hits = ((data or {}).get("query") or {}).get("search") or []
        target_k = common.title_key(title)
        for h in hits:
            if not isinstance(h, dict):
                continue
            page_title = str(h.get("title") or "")
            snippet = common.normalize_ascii(h.get("snippet") or "")
            p_key = common.title_key(re.sub(r"\([^)]*\)", "", page_title))
            if p_key == target_k or (
                target_k in p_key
                and any(w in snippet for w in ("filme", "serie", "telenovela", "animacao", "anime", "longa"))
            ):
                return key, page_title
        return key, ""

    matched_pages: list[tuple[str, str]] = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=max_workers) as pool:
        for key, page_title in pool.map(search_one, items):
            if page_title:
                matched_pages.append((key, page_title))

    if matched_pages:
        page_summaries = fetch_wikipedia_pt_summaries([p for _, p in matched_pages])
        for key, page_title in matched_pages:
            if page_summaries.get(page_title):
                results[key] = page_summaries[page_title]
    return results


def fetch_tvmaze_show_full(
    title: str,
    imdb_id: str = "",
    tvmaze_id: str = "",
    tvdb_id: str = "",
    alt_title: str = "",
) -> dict[str, Any] | None:
    """Busca serie completa no TVmaze (com episodios e imagens 16:9) usando IDs primeiro."""
    resolved_id = str(tvmaze_id or "").strip()

    if not resolved_id and imdb_id:
        lookup = common.fetch_json(
            f"https://api.tvmaze.com/lookup/shows?imdb={urllib.parse.quote(imdb_id)}",
            timeout=15,
            retries=1,
        )
        time.sleep(0.25)
        if isinstance(lookup, dict) and lookup.get("id"):
            resolved_id = str(lookup["id"])

    if not resolved_id and tvdb_id:
        lookup = common.fetch_json(
            f"https://api.tvmaze.com/lookup/shows?thetvdb={urllib.parse.quote(tvdb_id)}",
            timeout=15,
            retries=1,
        )
        time.sleep(0.25)
        if isinstance(lookup, dict) and lookup.get("id"):
            resolved_id = str(lookup["id"])

    if resolved_id:
        show = common.fetch_json(
            f"https://api.tvmaze.com/shows/{urllib.parse.quote(resolved_id)}?embed[]=episodes&embed[]=images",
            timeout=20,
            retries=1,
        )
        time.sleep(0.25)
        if isinstance(show, dict):
            return show

    for candidate in (alt_title, title):
        cand = (candidate or "").strip()
        if not cand:
            continue
        q = urllib.parse.urlencode({"q": cand})
        found = common.fetch_json(f"https://api.tvmaze.com/singlesearch/shows?{q}", timeout=15, retries=1)
        time.sleep(0.25)
        if isinstance(found, dict) and found.get("id"):
            show = common.fetch_json(
                f"https://api.tvmaze.com/shows/{found['id']}?embed[]=episodes&embed[]=images",
                timeout=20,
                retries=1,
            )
            time.sleep(0.25)
            if isinstance(show, dict):
                return show

    return None


def extract_tvmaze_backdrop(tvmaze_show: dict[str, Any] | None) -> str:
    """Extrai imagem de fundo 16:9 (background) retornada por embed[]=images no TVmaze."""
    if not isinstance(tvmaze_show, dict):
        return ""
    images = (tvmaze_show.get("_embedded") or {}).get("images") or []
    for img in images:
        if isinstance(img, dict) and img.get("type") == "background":
            res = img.get("resolutions") or {}
            url = (res.get("original") or {}).get("url") or (res.get("medium") or {}).get("url")
            safe = upgrade_https(url)
            if safe:
                return safe
    return ""
