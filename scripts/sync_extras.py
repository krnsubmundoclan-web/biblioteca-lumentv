"""Fontes extras para Biblioteca LumenTV: Originais por plataforma, Em Alta e AniList/TMDB."""

from __future__ import annotations

import concurrent.futures
import csv
import html as html_lib
import io
import json
import os
import re
import time
import urllib.parse
import urllib.request
from typing import Any

try:
    from . import common, sync_open_meta
except ImportError:
    import common
    import sync_open_meta

USER_AGENT = common.USER_AGENT
WIKIDATA_SPARQL_URL = "https://query.wikidata.org/sparql"
WIKIPEDIA_PT_API_URL = "https://pt.wikipedia.org/w/api.php"
ANILIST_URL = "https://graphql.anilist.co"
CINEMETA_TOP_MOVIES_URL = "https://v3-cinemeta.strem.io/catalog/movie/top.json"
CINEMETA_TOP_SERIES_URL = "https://v3-cinemeta.strem.io/catalog/series/top.json"
GITHUB_NETFLIX_CSV_URL = "https://raw.githubusercontent.com/prasertcbs/basic-dataset/master/NetflixOriginals.csv"

PLATFORM_DEFS: tuple[dict[str, Any], ...] = (
    {
        "id": "netflix",
        "title": "Original Netflix",
        "qids": ("Q907311",),
        "xtream_hints": ("netflix",),
        "ptwiki_categories": (
            "Categoria:Programas originais da Netflix",
            "Categoria:Séries originais da Netflix",
            "Categoria:Filmes originais da Netflix",
        ),
        "tmdb_network": 213,
        "tmdb_provider_br": 8,
    },
    {
        "id": "apple_tv",
        "title": "Original Apple TV+",
        "qids": ("Q62446736",),
        "xtream_hints": ("apple tv", "appletv"),
        "ptwiki_categories": (
            "Categoria:Programas originais da Apple TV+",
            "Categoria:Filmes originais da Apple TV+",
        ),
        "tmdb_network": 2552,
        "tmdb_provider_br": 350,
    },
    {
        "id": "prime_video",
        "title": "Original Prime Video",
        "qids": ("Q4740856", "Q4740868", "Q21988565"),
        "xtream_hints": ("amazon prime", "prime video"),
        "ptwiki_categories": (
            "Categoria:Programas originais do Prime Video",
            "Categoria:Filmes originais do Prime Video",
        ),
        "tmdb_network": 1024,
        "tmdb_provider_br": 119,
    },
    {
        "id": "disney_plus",
        "title": "Original Disney+",
        "qids": ("Q54958752",),
        "xtream_hints": ("disney", "star plus"),
        "ptwiki_categories": (
            "Categoria:Programas originais do Disney+",
            "Categoria:Filmes originais do Disney+",
            "Categoria:Séries originais do Star+",
        ),
        "tmdb_network": 2739,
        "tmdb_provider_br": 337,
    },
    {
        "id": "max",
        "title": "Original Max",
        "qids": ("Q65359104", "Q23633", "Q65206970"),
        "xtream_hints": ("max", "hbo"),
        "ptwiki_categories": (
            "Categoria:Programas originais da HBO Max",
            "Categoria:Filmes originais da HBO Max",
            "Categoria:Séries originais da HBO",
        ),
        "tmdb_network": 49,
        "tmdb_provider_br": 1899,
    },
    {
        "id": "paramount_plus",
        "title": "Original Paramount+",
        "qids": ("Q27903045", "Q23589"),
        "xtream_hints": ("paramount",),
        "ptwiki_categories": (
            "Categoria:Programas originais do Paramount+",
            "Categoria:Filmes originais do Paramount+",
        ),
        "tmdb_network": 4330,
        "tmdb_provider_br": 531,
    },
    {
        "id": "globoplay",
        "title": "Original Globoplay",
        "qids": ("Q10290155",),
        "xtream_hints": ("globoplay",),
        "ptwiki_categories": (
            "Categoria:Programas originais do Globoplay",
            "Categoria:Séries originais do Globoplay",
            "Categoria:Filmes originais do Globoplay",
            "Categoria:Telenovelas originais do Globoplay",
        ),
        "tmdb_network": 3437,
        "tmdb_provider_br": 307,
    },
    {
        "id": "crunchyroll",
        "title": "Original Crunchyroll",
        "qids": ("Q1142035",),
        "xtream_hints": ("crunchyroll",),
        "ptwiki_categories": (
            "Categoria:Animes da Crunchyroll",
            "Categoria:Originais da Crunchyroll",
        ),
        "tmdb_network": 1112,
        "tmdb_provider_br": 283,
    },
)

PLATFORM_ORDER: tuple[str, ...] = tuple(p["id"] for p in PLATFORM_DEFS)
PLATFORM_TITLES: dict[str, str] = {p["id"]: p["title"] for p in PLATFORM_DEFS}
DISAMBIG_SUFFIX_RE = re.compile(r"\s*\([^)]*\)\s*$")


def _fetch_text(url: str, timeout: int = 30) -> str | None:
    req = urllib.request.Request(
        url,
        headers={"User-Agent": USER_AGENT, "Accept": "application/json,text/plain,*/*"},
    )
    for attempt in range(3):
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return resp.read().decode("utf-8", errors="replace")
        except Exception:
            if attempt < 2:
                time.sleep(1.5 * (attempt + 1))
    return None


def _query_wikidata_platform_imdb(qids: tuple[str, ...]) -> set[str]:
    """Busca IMDb IDs associados a uma lista de QIDs na Wikidata (P750/P449/P272)."""
    values = " ".join(f"wd:{q}" for q in qids)
    sparql = f"""
SELECT DISTINCT ?imdb WHERE {{
  VALUES ?plat {{ {values} }}
  ?item wdt:P345 ?imdb .
  {{ ?item wdt:P750 ?plat . }} UNION {{ ?item wdt:P449 ?plat . }} UNION {{ ?item wdt:P272 ?plat . }}
}} LIMIT 25000
""".strip()
    url = f"{WIKIDATA_SPARQL_URL}?{urllib.parse.urlencode({'query': sparql, 'format': 'json'})}"
    raw = _fetch_text(url, timeout=45)
    if not raw:
        return set()
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError:
        return set()
    out: set[str] = set()
    for binding in (payload.get("results") or {}).get("bindings") or []:
        val = str((binding.get("imdb") or {}).get("value") or "").strip()
        if val.startswith("tt"):
            out.add(val)
    return out


def _fetch_ptwiki_category_titles(category_title: str, limit: int = 500) -> set[str]:
    """Lista titulos normalizados de uma categoria da Wikipedia PT."""
    titles: set[str] = set()
    cmcontinue = ""
    while len(titles) < limit:
        params: dict[str, Any] = {
            "action": "query",
            "list": "categorymembers",
            "cmtitle": category_title,
            "cmnamespace": "0",
            "cmlimit": "500",
            "format": "json",
        }
        if cmcontinue:
            params["cmcontinue"] = cmcontinue
        data = common.fetch_json(f"{WIKIPEDIA_PT_API_URL}?{urllib.parse.urlencode(params)}", timeout=20)
        if not isinstance(data, dict):
            break
        members = ((data.get("query") or {}).get("categorymembers") or [])
        for m in members:
            raw_title = str(m.get("title") or "").strip()
            clean = DISAMBIG_SUFFIX_RE.sub("", raw_title).strip()
            tkey = common.title_key(clean)
            if tkey:
                titles.add(tkey)
        cont = (data.get("continue") or {}).get("cmcontinue")
        if not cont or cont == cmcontinue:
            break
        cmcontinue = str(cont)
    return titles


def _fetch_github_netflix_titles() -> set[str]:
    """Carrega dataset aberto de filmes originais Netflix do GitHub."""
    raw = _fetch_text(GITHUB_NETFLIX_CSV_URL, timeout=20)
    if not raw:
        return set()
    titles: set[str] = set()
    reader = csv.DictReader(io.StringIO(raw))
    for row in reader:
        tkey = common.title_key(str(row.get("Title") or ""))
        if tkey:
            titles.add(tkey)
    return titles


def fetch_platform_indexes() -> dict[str, dict[str, set[str]]]:
    """Coleta indices por plataforma (IMDb IDs + titleKeys) de fontes online."""
    indexes: dict[str, dict[str, set[str]]] = {
        p["id"]: {"imdb": set(), "titles": set()} for p in PLATFORM_DEFS
    }

    for plat in PLATFORM_DEFS:
        pid = plat["id"]
        imdbs = _query_wikidata_platform_imdb(plat["qids"])
        indexes[pid]["imdb"].update(imdbs)
        time.sleep(1.1)

        for cat in plat["ptwiki_categories"]:
            indexes[pid]["titles"].update(_fetch_ptwiki_category_titles(cat))

    indexes["netflix"]["titles"].update(_fetch_github_netflix_titles())

    summary_log = ", ".join(
        f"{pid}={len(v['imdb'])}imdb/{len(v['titles'])}tit"
        for pid, v in indexes.items()
    )
    print(f"[OK] Plataformas carregadas: {summary_log}")
    return indexes


def match_item_platforms(
    title: str,
    categories: list[str],
    imdb_id: str,
    platform_indexes: dict[str, dict[str, set[str]]],
    extra_title: str = "",
) -> list[str]:
    """Determina plataformas associadas a um filme ou serie preservando ordem."""
    matched: list[str] = []
    cats_norm = common.normalize_ascii(" ".join(categories or []))
    tkey = common.title_key(title)
    alt_key = common.title_key(extra_title) if extra_title else ""

    for plat in PLATFORM_DEFS:
        pid = plat["id"]
        idx = platform_indexes.get(pid) or {}
        imdb_set = idx.get("imdb") or set()
        title_set = idx.get("titles") or set()

        hit = False
        if imdb_id and imdb_id in imdb_set:
            hit = True
        elif tkey and tkey in title_set:
            hit = True
        elif alt_key and alt_key in title_set:
            hit = True
        else:
            for hint in plat["xtream_hints"]:
                # Evita falso positivo de "max" dentro de palavras como "mad max" em generos;
                # categorias de serie ja usam o nome exato da produtora/plataforma.
                if re.search(rf"(?:^|\b){re.escape(hint)}(?:\b|$)", cats_norm):
                    hit = True
                    break

        if hit and pid not in matched:
            matched.append(pid)
    return matched


def build_originals_payload(
    movies: list[dict[str, Any]],
    series_list: list[dict[str, Any]],
    updated_at: int,
    max_per_section: int = 400,
) -> dict[str, Any]:
    """Monta `data/originais.json` com secoes por plataforma ordenadas por relevancia."""
    buckets: dict[str, list[dict[str, Any]]] = {pid: [] for pid in PLATFORM_ORDER}

    def add_item(item: dict[str, Any], content_type: str) -> None:
        platforms = item.get("platforms") or []
        if not platforms:
            return
        img = item.get("image") or {}
        entry = {
            "key": item.get("key", ""),
            "contentType": content_type,
            "title": item.get("title", ""),
            "year": item.get("year"),
            "rating": item.get("rating"),
            "imdbId": item.get("imdbId", ""),
            "genres": item.get("genres") or [],
            "image": {
                "poster": img.get("poster", ""),
                "backdrop": img.get("backdrop", ""),
                "logo": img.get("logo", ""),
            },
        }
        for pid in platforms:
            if pid in buckets:
                buckets[pid].append(entry)

    for m in movies:
        add_item(m, "movie")
    for s in series_list:
        add_item(s, "series")

    def rank_key(it: dict[str, Any]) -> tuple[int, int, float, str]:
        img = it.get("image") or {}
        has_media = (1 if img.get("backdrop") else 0) + (1 if it.get("imdbId") else 0)
        return (
            -has_media,
            -int(it.get("year") or 0),
            -float(it.get("rating") or 0.0),
            str(it.get("title") or ""),
        )

    sections: list[dict[str, Any]] = []
    for pid in PLATFORM_ORDER:
        items = buckets[pid]
        if not items:
            continue
        items.sort(key=rank_key)
        movies_cnt = sum(1 for x in items if x["contentType"] == "movie")
        series_cnt = sum(1 for x in items if x["contentType"] == "series")
        sections.append(
            {
                "id": pid,
                "title": PLATFORM_TITLES[pid],
                "total": len(items),
                "moviesCount": movies_cnt,
                "seriesCount": series_cnt,
                "items": items[:max_per_section] if max_per_section > 0 else items,
            }
        )

    return {"updatedAt": updated_at, "sections": sections}


def fetch_trending_catalog() -> list[dict[str, Any]]:
    """Busca lista Em Alta no Cinemeta Top (filmes e series)."""
    trending: list[dict[str, Any]] = []
    for content_type, url in (("movie", CINEMETA_TOP_MOVIES_URL), ("series", CINEMETA_TOP_SERIES_URL)):
        payload = common.fetch_json(url, timeout=20)
        if not isinstance(payload, dict):
            continue
        for meta in payload.get("metas") or []:
            if not isinstance(meta, dict):
                continue
            name = str(meta.get("name") or "").strip()
            imdb_id = str(meta.get("imdb_id") or meta.get("id") or "").strip()
            if not name and not imdb_id:
                continue
            trending.append(
                {
                    "nome": name,
                    "titleKey": common.title_key(name),
                    "imdbId": imdb_id if imdb_id.startswith("tt") else "",
                    "contentType": content_type,
                    "year": common.extract_year(meta.get("releaseInfo")),
                    "rating": common.to_float(meta.get("imdbRating")),
                }
            )
    return trending


def build_trending_payload(
    movies: list[dict[str, Any]],
    series_list: list[dict[str, Any]],
    updated_at: int,
    limit: int = 80,
) -> dict[str, Any]:
    """Gera `data/em_alta.json` cruzando Cinemeta Top com o catalogo disponivel."""
    raw_trending = fetch_trending_catalog()
    by_imdb: dict[str, dict[str, Any]] = {}
    by_tkey: dict[tuple[str, str], dict[str, Any]] = {}
    for ctype, items in (("movie", movies), ("series", series_list)):
        for it in items:
            iid = str(it.get("imdbId") or "")
            if iid:
                by_imdb.setdefault(iid, it)
            tk = common.title_key(str(it.get("title") or ""))
            if tk:
                by_tkey.setdefault((ctype, tk), it)

    result_items: list[dict[str, Any]] = []
    seen_keys: set[str] = set()
    for tr in raw_trending:
        matched = None
        if tr["imdbId"]:
            matched = by_imdb.get(tr["imdbId"])
        if matched is None and tr["titleKey"]:
            matched = by_tkey.get((tr["contentType"], tr["titleKey"]))
        nome = str((matched or {}).get("title") or tr["nome"] or "").strip()
        if not nome:
            continue
        mkey = str((matched or {}).get("key") or tr["titleKey"])
        if mkey in seen_keys:
            continue
        seen_keys.add(mkey)
        entry: dict[str, Any] = {
            "nome": nome,
            "key": mkey,
            "contentType": tr["contentType"],
            "imdbId": tr["imdbId"] or str((matched or {}).get("imdbId") or ""),
            "year": (matched or {}).get("year") or tr["year"],
            "rating": (matched or {}).get("rating") or tr["rating"],
        }
        if matched and matched.get("platforms"):
            entry["platforms"] = matched["platforms"]
        result_items.append(entry)
        if len(result_items) >= limit:
            break

    # Intercala melhor se necessario; ja vem ordenado pela relevancia do Cinemeta Top
    return {"updatedAt": updated_at, "count": len(result_items), "items": result_items}


def clean_review_text(raw: Any, max_len: int = 360) -> str:
    """Limpa HTML/markdown basico e limita tamanho de um comentario/avaliacao."""
    txt = str(raw or "")
    txt = re.sub(r"<[^>]+>", " ", txt)
    txt = re.sub(r"!\[[^\]]*\]\([^)]*\)|\[([^\]]+)\]\([^)]*\)", r"\1", txt)
    txt = re.sub(r"[*_`~#>]+", " ", txt)
    txt = re.sub(r"https?://\S+", "", txt)
    txt = re.sub(r"\s+", " ", txt).strip()
    if len(txt) <= max_len:
        return txt
    return txt[: max_len - 3].rstrip() + "..."


def _normalize_reviews(raw_reviews: list[dict[str, Any]], limit: int = 3) -> list[dict[str, Any]]:
    """Filtra reviews validos, sem duplicacao e dentro dos limites."""
    out: list[dict[str, Any]] = []
    seen_texts: set[str] = set()
    for rev in raw_reviews:
        if not isinstance(rev, dict):
            continue
        txt = clean_review_text(rev.get("text"))
        if len(txt) < 20:
            continue
        sig = common.normalize_ascii(txt[:90])
        if sig in seen_texts:
            continue
        seen_texts.add(sig)
        item: dict[str, Any] = {
            "author": str(rev.get("author") or "Usuário").strip()[:60],
            "source": str(rev.get("source") or "").strip(),
            "lang": "pt" if str(rev.get("lang") or "").lower().startswith("pt") else "en",
            "text": txt,
        }
        rating = common.to_float(rev.get("rating"))
        if rating is not None and 0 < rating <= 10:
            item["rating"] = round(rating, 1)
        out.append(item)
        if len(out) >= limit:
            break
    return out


def query_anilist_anime(title: str, include_reviews: bool = True) -> dict[str, Any] | None:
    """Fallback gratuito sem chave na API GraphQL do AniList para animes e reviews."""
    clean = re.sub(r"\([^)]*\)|\[[^\]]*\]", " ", str(title or "")).strip()
    if not clean:
        return None
    reviews_block = (
        "reviews(perPage: 3, sort: RATING_DESC) { nodes { summary body score user { name } } } "
        if include_reviews
        else ""
    )
    query = (
        "query ($search: String) { "
        "Media(search: $search, type: ANIME) { "
        "id averageScore genres description(asHtml: false) bannerImage "
        f"startDate {{ year }} coverImage {{ extraLarge large }} {reviews_block}"
        "} }"
    )
    body = json.dumps({"query": query, "variables": {"search": clean}}).encode("utf-8")
    req = urllib.request.Request(
        ANILIST_URL,
        data=body,
        headers={"Content-Type": "application/json", "Accept": "application/json", "User-Agent": USER_AGENT},
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
        media = (payload.get("data") or {}).get("Media")
        if not isinstance(media, dict):
            return None
        score = common.to_float(media.get("averageScore"))
        rating = round(score / 10.0, 1) if score and score > 0 else None
        cover = media.get("coverImage") or {}
        raw_revs: list[dict[str, Any]] = []
        for node in ((media.get("reviews") or {}).get("nodes") or []):
            if not isinstance(node, dict):
                continue
            r_score = common.to_float(node.get("score"))
            r_rating = round(r_score / 10.0, 1) if r_score and r_score > 0 else None
            txt = str(node.get("summary") or "").strip()
            if len(txt) < 40 and node.get("body"):
                txt = str(node.get("body") or "")
            raw_revs.append(
                {
                    "author": ((node.get("user") or {}).get("name") or "AniList"),
                    "source": "AniList",
                    "rating": r_rating,
                    "lang": "en",
                    "text": txt,
                }
            )
        return {
            "year": common.to_int((media.get("startDate") or {}).get("year")),
            "rating": rating,
            "genres": [str(g) for g in (media.get("genres") or []) if g],
            "summary": sync_open_meta.truncate_summary(media.get("description")),
            "poster": sync_open_meta.upgrade_https(cover.get("extraLarge") or cover.get("large")),
            "backdrop": sync_open_meta.upgrade_https(media.get("bannerImage")),
            "reviews": _normalize_reviews(raw_revs),
        }
    except Exception:
        return None


def fetch_tmdb_reviews(tmdb_id: int | str, api_key: str, media_type: str = "movie", limit: int = 3) -> list[dict[str, Any]]:
    """Busca reviews do TMDB priorizando pt-BR e completando com en-US."""
    if not api_key or not tmdb_id:
        return []
    endpoint = "movie" if media_type == "movie" else "tv"
    collected: list[dict[str, Any]] = []
    for lang_code, short_lang in (("pt-BR", "pt"), ("en-US", "en")):
        if len(collected) >= limit:
            break
        url = (
            f"https://api.themoviedb.org/3/{endpoint}/{urllib.parse.quote(str(tmdb_id))}/reviews"
            f"?api_key={urllib.parse.quote(api_key)}&language={lang_code}&page=1"
        )
        data = common.fetch_json(url, timeout=15)
        if not isinstance(data, dict):
            continue
        for hit in (data.get("results") or [])[:5]:
            if not isinstance(hit, dict):
                continue
            details = hit.get("author_details") or {}
            collected.append(
                {
                    "author": hit.get("author") or details.get("username") or "TMDB",
                    "source": "TMDB",
                    "rating": details.get("rating"),
                    "lang": short_lang,
                    "text": hit.get("content") or "",
                }
            )
    return _normalize_reviews(collected, limit=limit)


def fetch_trakt_comments(imdb_id: str, client_id: str, media_type: str = "movie", limit: int = 3) -> list[dict[str, Any]]:
    """Busca comentarios curtidos (sem spoilers) no Trakt quando TRAKT_CLIENT_ID esta configurado."""
    if not client_id or not imdb_id:
        return []
    endpoint = "movies" if media_type == "movie" else "shows"
    url = f"https://api.trakt.tv/{endpoint}/{urllib.parse.quote(imdb_id)}/comments/likes?limit=6"
    headers = {
        "Content-Type": "application/json",
        "trakt-api-version": "2",
        "trakt-api-key": client_id,
    }
    data = common.fetch_json(url, headers=headers, timeout=15)
    if not isinstance(data, list):
        return []
    collected: list[dict[str, Any]] = []
    for item in data:
        if not isinstance(item, dict) or item.get("spoiler"):
            continue
        user = item.get("user") or {}
        stats = item.get("user_stats") or {}
        collected.append(
            {
                "author": user.get("name") or user.get("username") or "Trakt",
                "source": "Trakt",
                "rating": stats.get("rating"),
                "lang": "en",
                "text": item.get("comment") or "",
            }
        )
    return _normalize_reviews(collected, limit=limit)


def query_tmdb_by_imdb(imdb_id: str, api_key: str, media_type: str = "movie") -> dict[str, Any] | None:
    """Busca opcional no TMDB em pt-BR caso TMDB_API_KEY esteja configurada."""
    if not api_key or not imdb_id:
        return None
    url = (
        f"https://api.themoviedb.org/3/find/{urllib.parse.quote(imdb_id)}"
        f"?api_key={urllib.parse.quote(api_key)}&external_source=imdb_id&language=pt-BR"
    )
    data = common.fetch_json(url, timeout=15)
    if not isinstance(data, dict):
        return None
    results = data.get("movie_results" if media_type == "movie" else "tv_results") or []
    if not results or not isinstance(results[0], dict):
        return None
    hit = results[0]
    poster_p = str(hit.get("poster_path") or "").strip()
    back_p = str(hit.get("backdrop_path") or "").strip()
    date_field = hit.get("release_date") if media_type == "movie" else hit.get("first_air_date")
    return {
        "tmdbId": hit.get("id"),
        "summary": sync_open_meta.truncate_summary(hit.get("overview")),
        "poster": f"https://image.tmdb.org/t/p/w500{poster_p}" if poster_p else "",
        "backdrop": f"https://image.tmdb.org/t/p/w1280{back_p}" if back_p else "",
        "year": common.extract_year(date_field),
        "rating": common.to_float(hit.get("vote_average")),
    }


FILMOW_SEARCH_HIT_RE = re.compile(r'href="(/(?:[a-z0-9-]+)-t\d+/)"')
FILMOW_JSONLD_RE = re.compile(r'<script type="application/ld\+json">(.*?)</script>', re.S)
FILMOW_SEASON_RE = re.compile(r"\s*\(\d+[ªa]?\s*temporada\)\s*$", re.I)
MOZ_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "pt-BR,pt;q=0.9,en;q=0.8",
}


def _fetch_html(url: str, timeout: int = 12) -> str | None:
    req = urllib.request.Request(url, headers=MOZ_HEADERS)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.read().decode("utf-8", errors="replace")
    except Exception:
        return None


def parse_filmow_reviews_from_html(
    page_html: str,
    expected_title: str,
    media_type: str,
    expected_year: int | None = None,
    limit: int = 3,
) -> tuple[bool, list[dict[str, Any]]]:
    """Valida metadado JSON-LD do Filmow e extrai comentarios em PT-BR sem spoilers."""
    matched_meta = False
    exp_key = common.title_key(expected_title)
    for jld_raw in FILMOW_JSONLD_RE.findall(page_html):
        try:
            obj = json.loads(jld_raw)
        except json.JSONDecodeError:
            continue
        if not isinstance(obj, dict):
            continue
        otype = obj.get("@type")
        if media_type == "movie" and otype != "Movie":
            continue
        if media_type == "series" and otype not in ("TVSeries", "TVSeason"):
            continue
        j_name = FILMOW_SEASON_RE.sub("", str(obj.get("name") or "")).strip()
        j_key = common.title_key(j_name)
        if exp_key and j_key and exp_key != j_key and exp_key not in j_key and j_key not in exp_key:
            continue
        j_year = common.extract_year(obj.get("datePublished"))
        if media_type == "movie" and expected_year and j_year and abs(j_year - expected_year) > 1:
            continue
        matched_meta = True
        break

    if not matched_meta:
        return False, []

    parts = page_html.split('<div class="comment-header">')
    collected: list[dict[str, Any]] = []
    for chunk in parts[1:20]:
        auth_m = re.search(r'class="comment-author"[^>]*>(.*?)</a>', chunk, re.S)
        rate_m = re.search(r'title="Nota:\s*([0-9.,]+)\s*estrelas?"', chunk, re.I)
        txt_m = re.search(
            r'<div class="comment-text[^"]*">(.*?)<div class="comment-edit-textarea"',
            chunk,
            re.S,
        )
        if not txt_m:
            continue
        raw_html = txt_m.group(1)
        raw_html = re.sub(r'<div class="spoilerHidden">.*?</div>\s*</div>', " ", raw_html, flags=re.S)
        raw_html = re.sub(r'<div class="spoiler"[^>]*>.*?</div>', " ", raw_html, flags=re.S)
        txt = html_lib.unescape(re.sub(r"<[^>]+>", " ", raw_html))
        txt = re.sub(r"\s+", " ", txt).strip()
        if len(txt) < 30:
            continue
        rating_5 = common.to_float(rate_m.group(1).replace(",", ".")) if rate_m else None
        collected.append(
            {
                "author": html_lib.unescape(auth_m.group(1)).strip() if auth_m else "Filmow",
                "source": "Filmow",
                "rating": round(rating_5 * 2.0, 1) if rating_5 and 0 < rating_5 <= 5 else None,
                "lang": "pt",
                "text": txt,
            }
        )
    # Prefere comentarios com nota informada antes dos sem nota
    collected.sort(key=lambda r: (0 if r.get("rating") else 1, -len(r["text"])))
    return True, _normalize_reviews(collected, limit=limit)


def fetch_filmow_reviews(
    title: str,
    media_type: str = "movie",
    year: int | None = None,
    limit: int = 3,
) -> list[dict[str, Any]]:
    """Busca avaliacoes reais em portugues no Filmow sem exigir API key."""
    clean = re.sub(r"\([^)]*\)|\[[^\]]*\]", " ", str(title or "")).strip()
    if not clean:
        return []
    query = f"{clean} {year}" if (media_type == "movie" and year) else clean
    search_html = _fetch_html(f"https://filmow.com/buscar/?q={urllib.parse.quote(query)}", timeout=10)
    if not search_html:
        return []

    seen_slugs: list[str] = []
    for slug in FILMOW_SEARCH_HIT_RE.findall(search_html):
        if slug not in seen_slugs:
            seen_slugs.append(slug)
        if len(seen_slugs) >= 3:
            break

    # Para series, prioriza slugs da 1a temporada ou principal
    if media_type == "series":
        seen_slugs.sort(key=lambda s: (0 if "1a-temporada" in s or "temporada" not in s else 1))

    for slug in seen_slugs:
        page = _fetch_html(f"https://filmow.com{slug}", timeout=10)
        if not page:
            continue
        ok, revs = parse_filmow_reviews_from_html(
            page, expected_title=clean, media_type=media_type, expected_year=year, limit=limit
        )
        if ok and revs:
            return revs
        time.sleep(0.15)
    return []


def fetch_wikipediapt_critique_batch(ptwiki_titles: list[str]) -> dict[str, list[dict[str, Any]]]:
    """Extrai consenso critico em portugues das secoes de Recepcao/Critica na Wikipedia PT."""
    unique = [t for t in dict.fromkeys(ptwiki_titles) if t]
    out: dict[str, list[dict[str, Any]]] = {}
    for idx in range(0, len(unique), 10):
        chunk = unique[idx : idx + 10]
        params = urllib.parse.urlencode(
            {
                "action": "query",
                "titles": "|".join(chunk),
                "prop": "extracts",
                "explaintext": "1",
                "exsectionformat": "wiki",
                "redirects": "1",
                "format": "json",
            }
        )
        data = common.fetch_json(f"{WIKIPEDIA_PT_API_URL}?{params}", timeout=20)
        if not isinstance(data, dict):
            continue
        pages = ((data.get("query") or {}).get("pages") or {})
        for page in pages.values():
            if not isinstance(page, dict):
                continue
            ptitle = str(page.get("title") or "").strip()
            extract = str(page.get("extract") or "")
            if not ptitle or not extract:
                continue
            secs = re.findall(r"={2,4}\s*([^=]+?)\s*={2,4}\n+(.+?)(?=\n={2,4}|\Z)", extract, re.S)
            for heading, body in secs:
                if not re.search(r"recep[çc][ãa]o|cr[ií]tica|avalia[çc][ãa]o", heading, re.I):
                    continue
                cleaned = re.sub(r"\s+", " ", body).strip()
                if len(cleaned) < 50:
                    continue
                revs = _normalize_reviews(
                    [{"author": "Consenso da Crítica", "source": "Wikipedia PT", "lang": "pt", "text": cleaned}],
                    limit=1,
                )
                if revs:
                    out[ptitle] = revs
                    break
        time.sleep(0.2)
    return out


def batch_fetch_filmow_reviews(
    targets: list[tuple[str, str, str, int | None]],
    max_workers: int = 4,
) -> dict[str, list[dict[str, Any]]]:
    """Busca reviews no Filmow em paralelo leve para `(key, media_type, title, year)`."""
    if not targets:
        return {}
    results: dict[str, list[dict[str, Any]]] = {}

    def work(tgt: tuple[str, str, str, int | None]) -> tuple[str, list[dict[str, Any]]]:
        key, mtype, title, year = tgt
        return key, fetch_filmow_reviews(title, mtype, year)

    with concurrent.futures.ThreadPoolExecutor(max_workers=max_workers) as pool:
        for key, revs in pool.map(work, targets):
            if revs:
                results[key] = revs
    return results
