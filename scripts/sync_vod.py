"""Gera e atualiza a Biblioteca de Informacoes LumenTV (Filmes, Series e Episodios).

Extrai titulos via Xtream Codes (sem expor URLs/credenciais quando
PUBLIC_METADATA_ONLY=true), enriquece em lote via IMDb Datasets, Wikidata (CC0)
e Wikipedia PT (CC BY-SA), e de forma incremental via TVmaze (CC BY-SA), Jikan,
Trakt e Fanart.tv, salvando em shards leves em `data/filmes/` e `data/series/`.
"""

from __future__ import annotations

import concurrent.futures
import os
import re
import sys
import time
import urllib.parse
from pathlib import Path
from typing import Any

try:
    from . import common, sync_cinemeta, sync_extras, sync_imdb, sync_open_meta
except ImportError:
    import common
    import sync_cinemeta
    import sync_extras
    import sync_imdb
    import sync_open_meta

TAG_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("4K", re.compile(r"(?i)\b(?:4K|UHD|2160P?)\b")),
    ("HDR", re.compile(r"(?i)\bHDR\b|\[HDR\]")),
    ("Dolby Vision", re.compile(r"(?i)\[DV\]")),
    ("Legendado", re.compile(r"(?i)\[L\]|\b(?:LEG|LEGENDAD[OA]S?)\b")),
    ("Dublado", re.compile(r"(?i)\[D\]|\b(?:DUB|DUBLAD[OA]S?)\b")),
    ("Lançamento", re.compile(r"(?i)\[LAN[ÇC]AMENTO\]|\bLAN[ÇC]AMENTO\b")),
    ("Cinema", re.compile(r"(?i)\[CINEMA\]|\b(?:CAM|HDCAM|HDTS|TS)\b")),
)

CLEAN_BRACKETS_RE = re.compile(r"\[[^\]]*\]|\([^)]*\)")
CLEAN_TECH_RE = re.compile(
    r"(?i)\b(?:4K|UHD|FHD|HD|SD|DV|HDR|DUB|DUBLADO|LEG|LEGENDADO|DUAL|NACIONAL|LAN[ÇC]AMENTO)\b"
)
MULTI_SPACE_RE = re.compile(r"\s+")
EPISODE_CODE_RE = re.compile(
    r"(?i)(?:\b[ST]\s?\d{1,2}\s*[.\-:_x|]?\s*(?:EP?|CAP)?\s*\d{1,4}\b|\b\d{1,2}x\d{1,3}\b)"
)

EXTERNAL_DELAY_SECONDS = 0.25
ANIME_CATEGORY_HINTS = ("crunchyroll", "funimation", "anime", "animacao", "animação")

# Mapeia generos reais padronizados (separa de categorias do fornecedor)
CANONICAL_GENRES: dict[str, str] = {
    "acao": "Ação",
    "action": "Ação",
    "aventura": "Aventura",
    "adventure": "Aventura",
    "animacao": "Animação",
    "animation": "Animação",
    "biografia": "Biografia",
    "biography": "Biografia",
    "comedia": "Comédia",
    "comedy": "Comédia",
    "crime": "Crime",
    "policial": "Crime",
    "documentario": "Documentário",
    "documentary": "Documentário",
    "drama": "Drama",
    "esporte": "Esporte",
    "sport": "Esporte",
    "sports": "Esporte",
    "familia": "Família",
    "family": "Família",
    "infantil": "Infantil",
    "infantis": "Infantil",
    "kids": "Infantil",
    "fantasia": "Fantasia",
    "fantasy": "Fantasia",
    "faroeste": "Faroeste",
    "western": "Faroeste",
    "ficcao cientifica": "Ficção Científica",
    "sci-fi": "Ficção Científica",
    "science fiction": "Ficção Científica",
    "guerra": "Guerra",
    "war": "Guerra",
    "historia": "História",
    "history": "História",
    "misterio": "Mistério",
    "mystery": "Mistério",
    "musica": "Música",
    "music": "Música",
    "musical": "Musical",
    "romance": "Romance",
    "suspense": "Suspense",
    "thriller": "Suspense",
    "terror": "Terror",
    "horror": "Terror",
    "reality": "Reality",
    "reality-tv": "Reality",
}


def normalize_clean_genres(raw_genres: list[str]) -> list[str]:
    """Filtra e padroniza apenas generos reais, removendo categorias de fornecedor."""
    cleaned: list[str] = []
    for item in raw_genres:
        if not item:
            continue
        for part in re.split(r"[,/&|]+", str(item)):
            norm = common.normalize_ascii(part).strip()
            norm = re.sub(r"\s+", " ", norm)
            canonical = CANONICAL_GENRES.get(norm)
            if canonical and canonical not in cleaned:
                cleaned.append(canonical)
    return cleaned


def clean_media_title(raw_name: str) -> tuple[str, int | None, list[str]]:
    """Limpa tags IPTV/pontuacao do titulo e extrai ano e tags detectadas."""
    text = raw_name or ""
    year = common.extract_year(text)
    tags = [label for label, pat in TAG_PATTERNS if pat.search(text)]

    cleaned = CLEAN_BRACKETS_RE.sub(" ", text)
    cleaned = cleaned.replace("_", " ")
    cleaned = CLEAN_TECH_RE.sub(" ", cleaned)
    cleaned = re.sub(r"\s*[-|:]\s*(19\d{2}|20\d{2})\s*$", "", cleaned)
    cleaned = MULTI_SPACE_RE.sub(" ", cleaned).strip(" -|:")
    return cleaned or text.strip(), year, tags


def clean_category_label(raw_cat: str) -> str:
    """Remove emojis/prefixos de categoria do provedor para rotulo limpo."""
    text = re.sub(r"^[^\wÀ-ÿ]+", "", raw_cat or "").strip()
    text = re.sub(r"(?i)^filmes\s*[-|:]\s*", "", text).strip()
    return re.sub(r"\s+", " ", text)


def clean_episode_name(raw_ep_title: str, series_title: str) -> str:
    """Extrai apenas o titulo real do episodio, descartando codigos S01E01 e '_'."""
    raw = str(raw_ep_title or "").strip()
    if not raw or raw.lower() == "null":
        return ""
    if "_" in raw:
        # Remove '_' comum em nomes de arquivo e verifica se sobrou algo util alem do codigo
        raw = raw.replace("_", " ")

    # Se tiver codigo S01E01 / 1x02, pega apenas o que vier DEPOIS do codigo
    m = EPISODE_CODE_RE.search(raw)
    if m:
        after = raw[m.end() :].strip(" -–—:|·.")
        if not after or after.isdigit() or EPISODE_CODE_RE.search(after):
            return ""
        candidate = after
    else:
        candidate = raw

    candidate = MULTI_SPACE_RE.sub(" ", candidate).strip(" -–—:|·.")
    if not candidate or candidate.isdigit():
        return ""
    if common.title_key(candidate) == common.title_key(series_title):
        return ""
    if EPISODE_CODE_RE.search(candidate):
        return ""
    return candidate


def normalize_id(raw_id: Any) -> int | str:
    """Converte IDs numericos para int preservando strings nao numericas."""
    parsed = common.to_int(raw_id)
    return parsed if parsed is not None else str(raw_id or "")


def build_xtream_api_url(config: dict[str, str], action: str, **extra_params: Any) -> str:
    """Monta URL da player_api.php do Xtream Codes."""
    params: dict[str, Any] = {
        "username": config["user"],
        "password": config["password"],
        "action": action,
    }
    params.update(extra_params)
    return f"{config['url']}/player_api.php?{urllib.parse.urlencode(params)}"


def build_stream_url(
    config: dict[str, str], media_kind: str, stream_id: Any, extension: str
) -> str:
    """Gera URL direta de reproducao no padrao Xtream Codes."""
    ext = (extension or "mp4").lstrip(".")
    return f"{config['url']}/{media_kind}/{config['user']}/{config['password']}/{stream_id}.{ext}"


def make_media_key(title: str, year: int | None) -> str:
    """Gera chave unica estavel compativel com o Lumen TV."""
    tk = common.title_key(title)
    return f"{tk}|{year}" if year else tk


def query_jikan_anime(title: str) -> dict[str, Any] | None:
    """Busca anime na API publica Jikan v4 (MyAnimeList) como fallback gratuito."""
    if not title:
        return None
    query = urllib.parse.urlencode({"q": title, "limit": 1})
    data = common.fetch_json(f"https://api.jikan.moe/v4/anime?{query}")
    time.sleep(0.35)
    if isinstance(data, dict) and isinstance(data.get("data"), list) and data["data"]:
        first = data["data"][0]
        return first if isinstance(first, dict) else None
    return None


def query_trakt(title: str, expected_type: str, trakt_client_id: str) -> dict[str, Any] | None:
    """Busca filme ou serie na API do Trakt usando TRAKT_CLIENT_ID."""
    if not title or not trakt_client_id:
        return None
    query = urllib.parse.urlencode({"query": title, "extended": "full"})
    headers = {
        "Content-Type": "application/json",
        "trakt-api-version": "2",
        "trakt-api-key": trakt_client_id,
    }
    results = common.fetch_json(f"https://api.trakt.tv/search/movie,show?{query}", headers=headers)
    time.sleep(EXTERNAL_DELAY_SECONDS)
    if not isinstance(results, list):
        return None
    for item in results:
        if isinstance(item, dict) and item.get("type") == expected_type:
            entity = item.get(expected_type)
            if isinstance(entity, dict):
                return entity
    return None


def pick_fanart_image(entries: Any) -> str:
    """Seleciona a melhor URL HTTPS nas listas do Fanart.tv."""
    if not isinstance(entries, list):
        return ""
    for lang in ("pt", "en", "00", ""):
        for entry in entries:
            if isinstance(entry, dict) and entry.get("url"):
                if not lang or entry.get("lang") == lang:
                    return sync_open_meta.upgrade_https(entry["url"])
    return ""


def query_fanart(media_type: str, external_id: Any, fanart_api_key: str) -> dict[str, str]:
    """Busca poster, backdrop 16:9 e logo transparente no Fanart.tv."""
    empty = {"poster": "", "backdrop": "", "logo": ""}
    if not external_id or not fanart_api_key:
        return empty
    endpoint = "movies" if media_type == "movie" else "tv"
    url = (
        f"https://webservice.fanart.tv/v3/{endpoint}/"
        f"{urllib.parse.quote(str(external_id))}?api_key={urllib.parse.quote(fanart_api_key)}"
    )
    data = common.fetch_json(url)
    time.sleep(EXTERNAL_DELAY_SECONDS)
    if not isinstance(data, dict):
        return empty
    if media_type == "movie":
        poster = pick_fanart_image(data.get("movieposter"))
        backdrop = pick_fanart_image(data.get("moviebackground")) or pick_fanart_image(
            data.get("hdmovieclearart")
        )
        logo = pick_fanart_image(data.get("hdmovielogo")) or pick_fanart_image(
            data.get("movielogo")
        )
    else:
        poster = pick_fanart_image(data.get("tvposter"))
        backdrop = pick_fanart_image(data.get("showbackground"))
        logo = pick_fanart_image(data.get("hdtvlogo")) or pick_fanart_image(
            data.get("clearlogo")
        )
    return {"poster": poster, "backdrop": backdrop, "logo": logo}


def _item_cache_score(item: dict[str, Any]) -> tuple[int, int, int]:
    """Pontua riqueza do item em cache para desempate por titleKey."""
    img = item.get("image") or {}
    return (
        1 if item.get("imdbId") else 0,
        (1 if img.get("backdrop") else 0) + (1 if img.get("logo") else 0) + (1 if item.get("summary") else 0),
        int(item.get("year") or 0),
    )


def load_existing_shards(folder: Path) -> dict[str, dict[str, Any]]:
    """Carrega itens salvos de todos os shards JSON existentes numa pasta."""
    indexed: dict[str, dict[str, Any]] = {}
    fallback_by_title: dict[str, dict[str, Any]] = {}
    if not folder.exists():
        return indexed
    for file_path in sorted(folder.glob("*.json")):
        payload = common.load_json_file(file_path, {})
        for item in payload.get("items") or []:
            if not isinstance(item, dict) or not item.get("key"):
                continue
            full_key = str(item["key"])
            indexed[full_key] = item
            base_key = full_key.split("|", 1)[0]
            if base_key != full_key:
                prev = fallback_by_title.get(base_key)
                if prev is None or _item_cache_score(item) > _item_cache_score(prev):
                    fallback_by_title[base_key] = item
    for base_key, item in fallback_by_title.items():
        indexed.setdefault(base_key, item)
    return indexed


def safe_image_url(url: Any, config: dict[str, str], public_only: bool) -> str:
    """Garante URL HTTPS valida e sem vazamento do servidor Xtream."""
    raw = sync_open_meta.upgrade_https(str(url or "").strip())
    if not raw:
        return ""
    if public_only and not common.is_safe_public_image_url(raw, config):
        return ""
    return raw


def imdb_find(
    lookup: dict[str, dict[str, Any]], kind: str, title_k: str, year: int | None
) -> dict[str, Any] | None:
    """Busca no indice IMDb priorizando correspondencia exata de ano."""
    if year is not None:
        hit = lookup.get(f"{kind}:{title_k}:{year}")
        if hit:
            return hit
    return lookup.get(f"{kind}:{title_k}")


def consolidate_movies(
    raw_movies: list[dict[str, Any]],
    vod_cats: dict[str, str],
    config: dict[str, str],
    public_only: bool,
) -> list[dict[str, Any]]:
    """Agrupa filmes duplicados entre categorias separando generos limpos de categorias."""
    grouped: dict[str, dict[str, Any]] = {}
    fallback_by_title: dict[str, str] = {}

    for raw in raw_movies:
        if not isinstance(raw, dict) or raw.get("stream_id") is None:
            continue

        raw_name = str(raw.get("name") or "").strip()
        clean_title, name_year, tags = clean_media_title(raw_name)
        tkey = common.title_key(clean_title)
        if not tkey:
            continue

        year = common.extract_year(raw.get("year")) or name_year
        key = make_media_key(clean_title, year)
        if year is None and tkey in fallback_by_title:
            key = fallback_by_title[tkey]
        fallback_by_title.setdefault(tkey, key)

        cat_name = clean_category_label(vod_cats.get(str(raw.get("category_id") or ""), ""))
        stream_id = normalize_id(raw.get("stream_id"))
        ext = str(raw.get("container_extension") or "mp4").strip() or "mp4"
        poster = safe_image_url(raw.get("stream_icon"), config, public_only)
        rating = common.to_float(raw.get("rating"))

        entry = grouped.get(key)
        if entry is None:
            entry = {
                "key": key,
                "titleKey": tkey,
                "title": clean_title,
                "year": year,
                "rating": rating,
                "genres": [],
                "categories": [],
                "tags": [],
                "poster": poster,
                "streams": [],
            }
            grouped[key] = entry

        if cat_name and cat_name not in entry["categories"]:
            entry["categories"].append(cat_name)
            for g in normalize_clean_genres([cat_name]):
                if g not in entry["genres"]:
                    entry["genres"].append(g)
        for tag in tags:
            if tag not in entry["tags"]:
                entry["tags"].append(tag)
        if not entry["poster"] and poster:
            entry["poster"] = poster
        if entry["rating"] is None and rating is not None:
            entry["rating"] = rating
        if not public_only:
            entry["streams"].append(
                {
                    "id": stream_id,
                    "label": " · ".join(tags) if tags else "Padrão",
                    "videoUrl": build_stream_url(config, "movie", stream_id, ext),
                    "extension": ext,
                }
            )

    return list(grouped.values())


def enrich_movies(
    consolidated: list[dict[str, Any]],
    cached_movies: dict[str, dict[str, Any]],
    imdb_lookup: dict[str, dict[str, Any]],
    wikidata_by_imdb: dict[str, dict[str, Any]],
    wiki_summaries: dict[str, str],
    wiki_direct_summaries: dict[str, str],
    discovered_imdb: dict[str, str],
    cinemeta_map: dict[tuple[str, str], dict[str, Any]],
    config: dict[str, str],
    trakt_client_id: str,
    fanart_api_key: str,
    public_only: bool,
    max_external_lookups: int,
    platform_indexes: dict[str, dict[str, set[str]]] | None = None,
    tmdb_api_key: str = "",
) -> list[dict[str, Any]]:
    """Enriquece filmes usando cache, IMDb, Wikidata/Wikipedia PT, Cinemeta e APIs."""
    lookups_done = 0
    results: list[dict[str, Any]] = []

    pre_docs: list[dict[str, Any]] = []
    wiki_pending_titles: list[str] = []
    wiki_pending_indices: list[int] = []

    for item in consolidated:
        key = item["key"]
        cached = cached_movies.get(key) or cached_movies.get(item["titleKey"]) or {}
        cached_img = cached.get("image") or {}

        imdb_hit = imdb_find(imdb_lookup, "movie", item["titleKey"], item["year"])
        imdb_id = str(
            cached.get("imdbId")
            or (imdb_hit or {}).get("imdbId")
            or discovered_imdb.get(key)
            or ""
        )
        wd_hit = wikidata_by_imdb.get(imdb_id) or {}
        cm_meta = cinemeta_map.get(("movie", imdb_id)) or {}
        cm_art = sync_cinemeta.extract_cinemeta_artwork(cm_meta)

        year = (
            item["year"]
            or (imdb_hit or {}).get("year")
            or wd_hit.get("year")
            or common.extract_year(cm_meta.get("releaseInfo"))
            or cached.get("year")
        )
        rating = (
            (imdb_hit or {}).get("rating")
            or common.to_float(cm_meta.get("imdbRating"))
            or cached.get("rating")
            or item["rating"]
        )

        raw_genres = (
            (wd_hit.get("genres") or [])
            + ((imdb_hit or {}).get("genres") or [])
            + (cm_meta.get("genres") or [])
            + (cached.get("genres") or [])
            + item["genres"]
        )
        genres = normalize_clean_genres(raw_genres)

        ptwiki = str(cached.get("ptwiki") or wd_hit.get("ptwiki") or "")
        pt_summary = sync_open_meta.truncate_summary(
            (wiki_summaries.get(ptwiki) if ptwiki else "")
            or wiki_direct_summaries.get(key)
            or (cached.get("summary") if ptwiki else "")
        )
        if not pt_summary and cached.get("summary"):
            pt_summary = sync_open_meta.truncate_summary(cached.get("summary"))
        poster = safe_image_url(cached_img.get("poster") or item["poster"] or cm_art["poster"], config, public_only)
        backdrop = safe_image_url(cached_img.get("backdrop") or cm_art["backdrop"], config, public_only)
        logo = safe_image_url(cached_img.get("logo") or wd_hit.get("logo") or cm_art["logo"], config, public_only)

        # Busca Wikidata PT e Cinemeta Search para titulos ainda sem IMDb ID ou ptwiki
        if (not imdb_id or not pt_summary or not year) and (
            max_external_lookups == 0 or lookups_done < max_external_lookups
        ):
            if not imdb_id or not ptwiki:
                wd_search = sync_open_meta.search_wikidata_entity_pt(item["title"], "movie")
                lookups_done += 1
                if wd_search:
                    imdb_id = imdb_id or str(wd_search.get("imdbId") or "")
                    year = year or wd_search.get("year")
                    ptwiki = ptwiki or str(wd_search.get("ptwiki") or "")
                    logo = logo or str(wd_search.get("logo") or "")
                    eng_title = str(wd_search.get("englishTitle") or "")
                    if eng_title and imdb_hit is None:
                        eng_hit = imdb_find(imdb_lookup, "movie", common.title_key(eng_title), year)
                        if eng_hit:
                            rating = rating or eng_hit.get("rating")
                            genres = normalize_clean_genres(genres + (eng_hit.get("genres") or []))

            if not imdb_id and (max_external_lookups == 0 or lookups_done < max_external_lookups):
                cm_hit = sync_cinemeta.search_cinemeta("movie", item["title"])
                lookups_done += 1
                if cm_hit:
                    imdb_id = str(cm_hit.get("imdb_id") or cm_hit.get("id") or "")
                    year = year or common.extract_year(cm_hit.get("releaseInfo"))
                    cm_meta2 = sync_cinemeta.fetch_cinemeta_meta("movie", imdb_id)
                    if cm_meta2:
                        cm_art2 = sync_cinemeta.extract_cinemeta_artwork(cm_meta2)
                        poster = poster or cm_art2["poster"]
                        backdrop = backdrop or cm_art2["backdrop"]
                        logo = logo or cm_art2["logo"]
                        rating = rating or common.to_float(cm_meta2.get("imdbRating"))
                        genres = normalize_clean_genres(genres + (cm_meta2.get("genres") or []))
                        cm_meta = cm_meta2

            if ptwiki and not pt_summary:
                wiki_pending_titles.append(ptwiki)
                wiki_pending_indices.append(len(pre_docs))

        summary = pt_summary or sync_open_meta.truncate_summary(cm_meta.get("description"))

        if trakt_client_id and not pt_summary and (max_external_lookups == 0 or lookups_done < max_external_lookups):
            trakt_data = query_trakt(item["title"], "movie", trakt_client_id)
            lookups_done += 1
            if trakt_data:
                summary = sync_open_meta.truncate_summary(trakt_data.get("overview")) or summary
                year = year or common.to_int(trakt_data.get("year"))
                if rating is None:
                    rating = common.to_float(trakt_data.get("rating"))
                imdb_id = imdb_id or str((trakt_data.get("ids") or {}).get("imdb") or "")

        if fanart_api_key and imdb_id and (not backdrop or not logo or not poster) and (
            max_external_lookups == 0 or lookups_done < max_external_lookups
        ):
            fanart = query_fanart("movie", imdb_id, fanart_api_key)
            lookups_done += 1
            poster = poster or fanart["poster"]
            backdrop = backdrop or fanart["backdrop"]
            logo = logo or fanart["logo"]

        is_movie_anime = any(
            h in common.normalize_ascii(" ".join(item["categories"] + genres))
            for h in ("anime", "crunchyroll", "funimation")
        )
        reviews: list[dict[str, Any]] = list(cached.get("reviews") or [])
        tmdb_id = cached.get("tmdbId")

        if is_movie_anime and (not summary or not backdrop or not reviews) and (
            max_external_lookups == 0 or lookups_done < max_external_lookups
        ):
            anilist = sync_extras.query_anilist_anime(item["title"])
            lookups_done += 1
            if anilist:
                summary = summary or anilist["summary"]
                poster = poster or anilist["poster"]
                backdrop = backdrop or anilist["backdrop"]
                year = year or anilist["year"]
                if rating is None:
                    rating = anilist["rating"]
                if anilist["genres"]:
                    genres = normalize_clean_genres(genres + anilist["genres"])
                if not reviews and anilist.get("reviews"):
                    reviews = anilist["reviews"]

        if tmdb_api_key and imdb_id and (not backdrop or not pt_summary or not year or not reviews) and (
            max_external_lookups == 0 or lookups_done < max_external_lookups
        ):
            if not tmdb_id:
                tmdb_hit = sync_extras.query_tmdb_by_imdb(imdb_id, tmdb_api_key, "movie")
                lookups_done += 1
                if tmdb_hit:
                    tmdb_id = tmdb_hit.get("tmdbId")
                    summary = tmdb_hit["summary"] or summary
                    poster = poster or tmdb_hit["poster"]
                    backdrop = backdrop or tmdb_hit["backdrop"]
                    year = year or tmdb_hit["year"]
                    if rating is None:
                        rating = tmdb_hit["rating"]
            if tmdb_id and not reviews and (max_external_lookups == 0 or lookups_done < max_external_lookups):
                reviews = sync_extras.fetch_tmdb_reviews(tmdb_id, tmdb_api_key, "movie")
                lookups_done += 1

        if trakt_client_id and imdb_id and not reviews and (
            max_external_lookups == 0 or lookups_done < max_external_lookups
        ):
            reviews = sync_extras.fetch_trakt_comments(imdb_id, trakt_client_id, "movie")
            lookups_done += 1

        eng_title = str((imdb_hit or {}).get("primaryTitle") or wd_hit.get("englishTitle") or "")
        platforms = sync_extras.match_item_platforms(
            item["title"],
            item["categories"],
            imdb_id,
            platform_indexes or {},
            extra_title=eng_title,
        )
        for cached_p in cached.get("platforms") or []:
            if cached_p in sync_extras.PLATFORM_TITLES and cached_p not in platforms:
                platforms.append(cached_p)

        final_key = make_media_key(item["title"], year)
        doc: dict[str, Any] = {
            "key": final_key,
            "contentType": "movie",
            "title": item["title"],
            "year": year,
            "rating": rating,
            "imdbId": imdb_id,
            "ptwiki": ptwiki,
            "genres": genres,
            "categories": item["categories"],
            "tags": item["tags"],
            "summary": summary,
            "image": {"poster": poster, "backdrop": backdrop, "logo": logo},
        }
        if tmdb_id:
            doc["tmdbId"] = tmdb_id
        if reviews:
            doc["reviews"] = reviews
        if platforms:
            doc["platforms"] = platforms
        if not public_only:
            doc["streams"] = item["streams"]
        pre_docs.append(doc)

    if wiki_pending_titles:
        extra_wiki = sync_open_meta.fetch_wikipedia_pt_summaries(wiki_pending_titles)
        for doc_idx, title_ref in zip(wiki_pending_indices, wiki_pending_titles):
            if extra_wiki.get(title_ref):
                pre_docs[doc_idx]["summary"] = extra_wiki[title_ref]

    seen_keys: dict[str, dict[str, Any]] = {}
    for doc in pre_docs:
        k = doc["key"]
        if k not in seen_keys:
            seen_keys[k] = doc
        else:
            prev = seen_keys[k]
            if not prev["summary"] and doc["summary"]:
                prev["summary"] = doc["summary"]
            if not prev["image"]["backdrop"] and doc["image"]["backdrop"]:
                prev["image"]["backdrop"] = doc["image"]["backdrop"]
            if not prev["image"]["logo"] and doc["image"]["logo"]:
                prev["image"]["logo"] = doc["image"]["logo"]
            for c in doc["categories"]:
                if c not in prev["categories"]:
                    prev["categories"].append(c)
            for g in doc["genres"]:
                if g not in prev["genres"]:
                    prev["genres"].append(g)
            for plat in doc.get("platforms") or []:
                prev.setdefault("platforms", [])
                if plat not in prev["platforms"]:
                    prev["platforms"].append(plat)
            if not prev.get("reviews") and doc.get("reviews"):
                prev["reviews"] = doc["reviews"]
            if not prev.get("tmdbId") and doc.get("tmdbId"):
                prev["tmdbId"] = doc["tmdbId"]
    results = list(seen_keys.values())

    print(f"[INFO] Filmes processados: {len(results)} (chamadas externas neste ciclo: {lookups_done}).")
    return results


def consolidate_series(
    raw_series_list: list[dict[str, Any]],
    series_cats: dict[str, str],
    config: dict[str, str],
    public_only: bool,
) -> list[dict[str, Any]]:
    """Agrupa series duplicadas preservando categorias e generos limpos."""
    grouped: dict[str, dict[str, Any]] = {}

    for raw in raw_series_list:
        if not isinstance(raw, dict) or raw.get("series_id") is None:
            continue

        raw_name = str(raw.get("name") or "").strip()
        clean_title, year, tags = clean_media_title(raw_name)
        tkey = common.title_key(clean_title)
        if not tkey:
            continue

        sid = normalize_id(raw.get("series_id"))
        cat_name = clean_category_label(series_cats.get(str(raw.get("category_id") or ""), ""))
        genres = normalize_clean_genres([str(raw.get("genre") or "")])
        backdrop_raw = raw.get("backdrop_path")
        backdrop = (
            str(backdrop_raw[0]).strip()
            if isinstance(backdrop_raw, list) and backdrop_raw
            else str(backdrop_raw or "").strip()
        )
        poster = safe_image_url(raw.get("cover"), config, public_only)
        backdrop = safe_image_url(backdrop, config, public_only)
        summary = sync_open_meta.truncate_summary(raw.get("plot"))
        rating = common.to_float(raw.get("rating"))
        last_modified = str(raw.get("last_modified") or "")

        rel_year = common.extract_year(raw.get("releaseDate") or raw.get("release_date"))
        if rel_year and rel_year > 2026:
            rel_year = None
        entry = grouped.get(tkey)
        if entry is None:
            entry = {
                "key": tkey,
                "title": clean_title,
                "year": year or rel_year,
                "rating": rating,
                "genres": genres,
                "categories": [],
                "tags": [],
                "summary": summary,
                "poster": poster,
                "backdrop": backdrop,
                "seriesIds": [],
                "lastModified": last_modified,
            }
            grouped[tkey] = entry

        if sid not in entry["seriesIds"]:
            entry["seriesIds"].append(sid)
        if cat_name and cat_name not in entry["categories"]:
            entry["categories"].append(cat_name)
        for tag in tags:
            if tag not in entry["tags"]:
                entry["tags"].append(tag)
        if not entry["summary"] and summary:
            entry["summary"] = summary
        if not entry["poster"] and poster:
            entry["poster"] = poster
        if not entry["backdrop"] and backdrop:
            entry["backdrop"] = backdrop
        for g in genres:
            if g not in entry["genres"]:
                entry["genres"].append(g)
        if last_modified > entry["lastModified"]:
            entry["lastModified"] = last_modified

    return list(grouped.values())


def extract_xtream_episodes(series_info: dict[str, Any]) -> list[dict[str, Any]]:
    """Extrai episodios tanto de dict por temporada quanto de list."""
    episodes_node = series_info.get("episodes")
    flat: list[dict[str, Any]] = []
    if isinstance(episodes_node, dict):
        for season_key, ep_list in episodes_node.items():
            if not isinstance(ep_list, list):
                continue
            for ep in ep_list:
                if isinstance(ep, dict):
                    ep_copy = dict(ep)
                    ep_copy.setdefault("season", season_key)
                    flat.append(ep_copy)
    elif isinstance(episodes_node, list):
        for ep in episodes_node:
            if isinstance(ep, dict):
                flat.append(ep)
    return flat


def index_tvmaze_episodes(tvmaze_show: dict[str, Any] | None) -> dict[tuple[int, int], dict[str, Any]]:
    """Indexa episodios retornados pelo TVmaze por (temporada, numero)."""
    indexed: dict[tuple[int, int], dict[str, Any]] = {}
    if not isinstance(tvmaze_show, dict):
        return indexed
    for ep in (tvmaze_show.get("_embedded") or {}).get("episodes") or []:
        if not isinstance(ep, dict):
            continue
        season_num = common.to_int(ep.get("season"))
        ep_num = common.to_int(ep.get("number"))
        if season_num and season_num > 0 and ep_num and ep_num > 0:
            indexed[(season_num, ep_num)] = ep
    return indexed


def index_cached_episodes(cached_series: dict[str, Any] | None) -> dict[tuple[int, int], dict[str, Any]]:
    """Indexa episodios em cache por (season, episodeNumber)."""
    indexed: dict[tuple[int, int], dict[str, Any]] = {}
    if not isinstance(cached_series, dict):
        return indexed
    for season in cached_series.get("seasons") or []:
        if not isinstance(season, dict):
            continue
        snum = common.to_int(season.get("seasonNumber"))
        for ep in season.get("episodes") or []:
            if not isinstance(ep, dict):
                continue
            enum = common.to_int(ep.get("episodeNumber"))
            if snum and snum > 0 and enum and enum > 0:
                indexed[(snum, enum)] = ep
    return indexed


def is_episode_complete(ep: dict[str, Any] | None, series_poster: str) -> bool:
    """Verifica se o episodio ja possui nome real ou sinopse + cena propria (nao a capa vertical)."""
    if not isinstance(ep, dict):
        return False
    img = ep.get("image") or {}
    fm = str(img.get("frameMedium") or "").strip()
    fo = str(img.get("frameOriginal") or "").strip()
    has_real_frame = bool((fm and fm != series_poster) or (fo and fo != series_poster))
    has_real_name = bool(str(ep.get("name") or "").strip())
    has_summary = bool(str(ep.get("summary") or "").strip())
    return has_real_frame and (has_real_name or has_summary)


def parse_runtime_minutes(raw_ep: dict[str, Any]) -> int | None:
    """Converte duracao do episodio do Xtream para minutos."""
    info = raw_ep.get("info") if isinstance(raw_ep.get("info"), dict) else {}
    secs = common.to_int(info.get("duration_secs"))
    if secs and secs > 0:
        return max(1, round(secs / 60))
    return common.to_int(info.get("duration"))


def build_clean_episode_doc(
    season_num: int,
    ep_num: int,
    ep_name: str,
    airdate: str,
    runtime: int | None,
    ep_summary: str,
    frame_m: str,
    frame_o: str,
    stream_id: Any = None,
    ext: str = "mp4",
    config: dict[str, str] | None = None,
    public_only: bool = True,
) -> dict[str, Any]:
    """Monta documento enxuto de episodio dentro das regras do app."""
    ep_doc: dict[str, Any] = {
        "season": season_num,
        "episodeNumber": ep_num,
        "name": ep_name,
    }
    if airdate:
        ep_doc["airdate"] = airdate
    if runtime and runtime > 0:
        ep_doc["runtime"] = runtime
    if ep_summary:
        ep_doc["summary"] = ep_summary
    if frame_m or frame_o:
        ep_doc["image"] = {
            "frameMedium": frame_m or frame_o,
            "frameOriginal": frame_o or frame_m,
        }
    if not public_only and stream_id is not None and config:
        ep_doc["id"] = stream_id
        ep_doc["stream"] = {
            "videoUrl": build_stream_url(config, "series", stream_id, ext),
            "extension": ext,
        }
    return ep_doc


def process_series(
    consolidated: list[dict[str, Any]],
    cached_series_map: dict[str, dict[str, Any]],
    imdb_lookup: dict[str, dict[str, Any]],
    wikidata_by_imdb: dict[str, dict[str, Any]],
    wiki_summaries: dict[str, str],
    wiki_direct_summaries: dict[str, str],
    discovered_imdb: dict[str, str],
    cinemeta_map: dict[tuple[str, str], dict[str, Any]],
    config: dict[str, str],
    trakt_client_id: str,
    fanart_api_key: str,
    public_only: bool,
    max_external_lookups: int,
    platform_indexes: dict[str, dict[str, set[str]]] | None = None,
    tmdb_api_key: str = "",
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Processa series e episodios com cache incremental e enriquecimento em fontes abertas."""
    # So consulta get_series_info para series novas ou com lastModified alterado
    to_fetch_info: list[dict[str, Any]] = []
    for item in consolidated:
        cached = cached_series_map.get(item["key"])
        has_cached_seasons = bool(cached and cached.get("seasons"))
        same_modified = bool(
            cached and item["lastModified"] and str(cached.get("lastModified") or "") == item["lastModified"]
        )
        if not (has_cached_seasons and same_modified and public_only):
            to_fetch_info.append(item)

    fetched_info: dict[str, tuple[list[dict[str, Any]], dict[str, Any]]] = {}

    def fetch_one_series(item: dict[str, Any]) -> tuple[str, list[dict[str, Any]], dict[str, Any]]:
        all_eps: list[dict[str, Any]] = []
        extra_info: dict[str, Any] = {}
        for sid in item["seriesIds"]:
            info = common.fetch_json(
                build_xtream_api_url(config, "get_series_info", series_id=sid),
                headers={"User-Agent": common.XTREAM_USER_AGENT},
                timeout=15,
            )
            if isinstance(info, dict):
                s_info = info.get("info")
                if isinstance(s_info, dict) and not extra_info:
                    extra_info = s_info
                all_eps.extend(extract_xtream_episodes(info))
        return item["key"], all_eps, extra_info

    if to_fetch_info:
        print(f"[INFO] Consultando get_series_info para {len(to_fetch_info)} series...")
        with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
            for s_key, eps, s_info in pool.map(fetch_one_series, to_fetch_info):
                fetched_info[s_key] = (eps, s_info)

    lookups_done = 0
    series_full: list[dict[str, Any]] = []
    series_index: list[dict[str, Any]] = []
    wiki_pending_titles: list[str] = []
    wiki_pending_indices: list[int] = []

    for item in consolidated:
        key = item["key"]
        cached = cached_series_map.get(key) or {}
        cached_eps = index_cached_episodes(cached)
        cached_img = cached.get("image") or {}

        imdb_hit = imdb_find(imdb_lookup, "series", key, item["year"])
        imdb_id = str(
            cached.get("imdbId")
            or (imdb_hit or {}).get("imdbId")
            or discovered_imdb.get(key)
            or ""
        )
        wd_hit = wikidata_by_imdb.get(imdb_id) or {}
        cm_meta = cinemeta_map.get(("series", imdb_id)) or {}
        cm_art = sync_cinemeta.extract_cinemeta_artwork(cm_meta)
        cm_eps = sync_cinemeta.parse_cinemeta_episodes(cm_meta)

        cached_yr = cached.get("year")
        if cached_yr and cached_yr > 2026 and not item["year"]:
            cached_yr = None
        year = (
            (imdb_hit or {}).get("year")
            or wd_hit.get("year")
            or common.extract_year(cm_meta.get("releaseInfo"))
            or item["year"]
            or cached_yr
        )
        rating = (
            (imdb_hit or {}).get("rating")
            or common.to_float(cm_meta.get("imdbRating"))
            or cached.get("rating")
            or item["rating"]
        )

        raw_genres = (
            (wd_hit.get("genres") or [])
            + ((imdb_hit or {}).get("genres") or [])
            + (cm_meta.get("genres") or [])
            + (cached.get("genres") or [])
            + item["genres"]
        )
        genres = normalize_clean_genres(raw_genres)

        ptwiki = str(cached.get("ptwiki") or wd_hit.get("ptwiki") or "")
        tvmaze_id = str(cached.get("tvmazeId") or wd_hit.get("tvmazeId") or "")
        tvdb_id = str(cached.get("tvdbId") or wd_hit.get("tvdbId") or "")

        fetched_pair = fetched_info.get(key)
        raw_episodes = fetched_pair[0] if fetched_pair else None
        xtream_extra = fetched_pair[1] if fetched_pair else {}

        pt_summary = sync_open_meta.truncate_summary(
            (wiki_summaries.get(ptwiki) if ptwiki else "")
            or wiki_direct_summaries.get(key)
            or (cached.get("summary") if ptwiki else "")
            or item["summary"]
            or xtream_extra.get("plot")
        )
        if not pt_summary and cached.get("summary"):
            pt_summary = sync_open_meta.truncate_summary(cached.get("summary"))
        summary = pt_summary or sync_open_meta.truncate_summary(cm_meta.get("description"))
        poster = safe_image_url(cached_img.get("poster") or item["poster"] or cm_art["poster"], config, public_only)
        backdrop = safe_image_url(
            cached_img.get("backdrop")
            or item["backdrop"]
            or cm_art["backdrop"]
            or (
                xtream_extra.get("backdrop_path")[0]
                if isinstance(xtream_extra.get("backdrop_path"), list) and xtream_extra.get("backdrop_path")
                else xtream_extra.get("backdrop_path")
            ),
            config,
            public_only,
        )
        logo = safe_image_url(cached_img.get("logo") or wd_hit.get("logo") or cm_art["logo"], config, public_only)

        # Constroi slots de episodios a partir da API Xtream OU do cache ja salvo
        ep_slots: dict[tuple[int, int], dict[str, Any]] = {}
        from_cache_only = raw_episodes is None
        if raw_episodes is not None:
            for raw_ep in raw_episodes:
                if raw_ep.get("id") is None:
                    continue
                snum = common.to_int(raw_ep.get("season"), 1) or 1
                enum = common.to_int(raw_ep.get("episode_num"), 0) or 0
                if snum > 0 and enum > 0 and (snum, enum) not in ep_slots:
                    ep_slots[(snum, enum)] = raw_ep
        else:
            for pair, c_ep in cached_eps.items():
                ep_slots[pair] = c_ep

        # Verifica se episodios ainda precisam de nome/sinopse/cena real (NAO pula mais o cache!)
        all_eps_complete = bool(ep_slots) and all(
            is_episode_complete(cached_eps.get(pair), poster) or ((pair in cm_eps) and bool(cm_eps[pair].get("thumbnail")))
            for pair in ep_slots
        )

        need_wd_search = (not imdb_id or not ptwiki or not tvmaze_id) and (
            max_external_lookups == 0 or lookups_done < max_external_lookups
        )
        eng_title = str((imdb_hit or {}).get("primaryTitle") or (imdb_hit or {}).get("originalTitle") or "")
        if need_wd_search and (not pt_summary or not all_eps_complete or not backdrop):
            wd_search = sync_open_meta.search_wikidata_entity_pt(item["title"], "series")
            lookups_done += 1
            if wd_search:
                imdb_id = imdb_id or str(wd_search.get("imdbId") or "")
                tvdb_id = tvdb_id or str(wd_search.get("tvdbId") or "")
                tvmaze_id = tvmaze_id or str(wd_search.get("tvmazeId") or "")
                year = year or wd_search.get("year")
                ptwiki = ptwiki or str(wd_search.get("ptwiki") or "")
                logo = logo or str(wd_search.get("logo") or "")
                eng_title = eng_title or str(wd_search.get("englishTitle") or "")
                if ptwiki and not pt_summary:
                    wiki_pending_titles.append(ptwiki)
                    wiki_pending_indices.append(len(series_full))
            if not imdb_id and (max_external_lookups == 0 or lookups_done < max_external_lookups):
                cm_hit = sync_cinemeta.search_cinemeta("series", item["title"])
                lookups_done += 1
                if cm_hit:
                    imdb_id = str(cm_hit.get("imdb_id") or cm_hit.get("id") or "")
                    cm_meta2 = sync_cinemeta.fetch_cinemeta_meta("series", imdb_id)
                    if cm_meta2:
                        cm_art2 = sync_cinemeta.extract_cinemeta_artwork(cm_meta2)
                        cm_eps = sync_cinemeta.parse_cinemeta_episodes(cm_meta2)
                        poster = poster or cm_art2["poster"]
                        backdrop = backdrop or cm_art2["backdrop"]
                        logo = logo or cm_art2["logo"]
                        rating = rating or common.to_float(cm_meta2.get("imdbRating"))
                        genres = normalize_clean_genres(genres + (cm_meta2.get("genres") or []))
                        summary = summary or sync_open_meta.truncate_summary(cm_meta2.get("description"))
                        year = year or common.extract_year(cm_meta2.get("releaseInfo"))

        need_tvmaze = (not all_eps_complete or not backdrop or not summary) and (
            max_external_lookups == 0 or lookups_done < max_external_lookups
        )
        tvmaze_show: dict[str, Any] | None = None
        tvmaze_eps: dict[tuple[int, int], dict[str, Any]] = {}

        if need_tvmaze:
            tvmaze_show = sync_open_meta.fetch_tvmaze_show_full(
                item["title"],
                imdb_id=imdb_id,
                tvmaze_id=tvmaze_id,
                tvdb_id=tvdb_id,
                alt_title=eng_title,
            )
            lookups_done += 1
            if tvmaze_show:
                tvmaze_id = tvmaze_id or str(tvmaze_show.get("id") or "")
                externals = tvmaze_show.get("externals") or {}
                tvdb_id = tvdb_id or str(externals.get("thetvdb") or "")
                imdb_id = imdb_id or str(externals.get("imdb") or "")
                tvmaze_eps = index_tvmaze_episodes(tvmaze_show)
                tvmaze_bg = sync_open_meta.extract_tvmaze_backdrop(tvmaze_show)
                backdrop = backdrop or tvmaze_bg
                tvmaze_img = tvmaze_show.get("image") or {}
                poster = poster or sync_open_meta.upgrade_https(
                    tvmaze_img.get("original") or tvmaze_img.get("medium")
                )
                if rating is None:
                    rating = common.to_float((tvmaze_show.get("rating") or {}).get("average"))
                if not genres and isinstance(tvmaze_show.get("genres"), list):
                    genres = normalize_clean_genres(tvmaze_show["genres"])
                if not summary:
                    summary = sync_open_meta.truncate_summary(tvmaze_show.get("summary"))

        is_anime = any(
            hint in common.normalize_ascii(" ".join(item["categories"]))
            for hint in ANIME_CATEGORY_HINTS
        )
        if (not tvmaze_show and not summary) and is_anime and (
            max_external_lookups == 0 or lookups_done < max_external_lookups
        ):
            jikan = query_jikan_anime(eng_title or item["title"])
            lookups_done += 1
            if jikan:
                summary = summary or sync_open_meta.truncate_summary(jikan.get("synopsis"))
                j_img = (jikan.get("images") or {}).get("jpg") or {}
                poster = poster or sync_open_meta.upgrade_https(
                    j_img.get("large_image_url") or j_img.get("image_url")
                )
                if rating is None:
                    rating = common.to_float(jikan.get("score"))

        reviews: list[dict[str, Any]] = list(cached.get("reviews") or [])
        tmdb_id = cached.get("tmdbId")

        if is_anime and (not summary or not backdrop or not poster or not reviews) and (
            max_external_lookups == 0 or lookups_done < max_external_lookups
        ):
            anilist = sync_extras.query_anilist_anime(eng_title or item["title"])
            lookups_done += 1
            if anilist:
                summary = summary or anilist["summary"]
                poster = poster or anilist["poster"]
                backdrop = backdrop or anilist["backdrop"]
                year = year or anilist["year"]
                if rating is None:
                    rating = anilist["rating"]
                if anilist["genres"]:
                    genres = normalize_clean_genres(genres + anilist["genres"])
                if not reviews and anilist.get("reviews"):
                    reviews = anilist["reviews"]

        if trakt_client_id and (not summary or not tvdb_id) and (
            max_external_lookups == 0 or lookups_done < max_external_lookups
        ):
            trakt_show = query_trakt(eng_title or item["title"], "show", trakt_client_id)
            lookups_done += 1
            if trakt_show:
                summary = summary or sync_open_meta.truncate_summary(trakt_show.get("overview"))
                tvdb_id = tvdb_id or str((trakt_show.get("ids") or {}).get("tvdb") or "")
                imdb_id = imdb_id or str((trakt_show.get("ids") or {}).get("imdb") or "")

        if fanart_api_key and tvdb_id and (not backdrop or not logo or not poster) and (
            max_external_lookups == 0 or lookups_done < max_external_lookups
        ):
            fanart = query_fanart("tv", tvdb_id, fanart_api_key)
            lookups_done += 1
            poster = poster or fanart["poster"]
            backdrop = backdrop or fanart["backdrop"]
            logo = logo or fanart["logo"]

        if tmdb_api_key and imdb_id and (not backdrop or not pt_summary or not year or not reviews) and (
            max_external_lookups == 0 or lookups_done < max_external_lookups
        ):
            if not tmdb_id:
                tmdb_hit = sync_extras.query_tmdb_by_imdb(imdb_id, tmdb_api_key, "series")
                lookups_done += 1
                if tmdb_hit:
                    tmdb_id = tmdb_hit.get("tmdbId")
                    summary = tmdb_hit["summary"] or summary
                    poster = poster or tmdb_hit["poster"]
                    backdrop = backdrop or tmdb_hit["backdrop"]
                    year = year or tmdb_hit["year"]
                    if rating is None:
                        rating = tmdb_hit["rating"]
            if tmdb_id and not reviews and (max_external_lookups == 0 or lookups_done < max_external_lookups):
                reviews = sync_extras.fetch_tmdb_reviews(tmdb_id, tmdb_api_key, "series")
                lookups_done += 1

        if trakt_client_id and imdb_id and not reviews and (
            max_external_lookups == 0 or lookups_done < max_external_lookups
        ):
            reviews = sync_extras.fetch_trakt_comments(imdb_id, trakt_client_id, "series")
            lookups_done += 1

        seasons_map: dict[int, list[dict[str, Any]]] = {}
        for (snum, enum), slot in ep_slots.items():
            cached_ep = cached_eps.get((snum, enum))
            tvmaze_ep = tvmaze_eps.get((snum, enum)) or {}
            tvmaze_ep_img = tvmaze_ep.get("image") or {}
            cm_ep = cm_eps.get((snum, enum)) or {}
            cm_thumb = sync_open_meta.upgrade_https(cm_ep.get("thumbnail"))

            if from_cache_only:
                c_img = slot.get("image") or {}
                c_fm = sync_open_meta.upgrade_https(c_img.get("frameMedium"))
                c_fo = sync_open_meta.upgrade_https(c_img.get("frameOriginal"))
                if c_fm == poster:
                    c_fm = ""
                if c_fo == poster:
                    c_fo = ""

                ep_name = clean_episode_name(
                    str(tvmaze_ep.get("name") or slot.get("name") or cm_ep.get("name") or cm_ep.get("title") or ""),
                    item["title"],
                )
                ep_summary = sync_open_meta.truncate_summary(
                    slot.get("summary") or tvmaze_ep.get("summary") or cm_ep.get("overview")
                )
                if ep_summary == summary:
                    ep_summary = ""
                frame_m = sync_open_meta.upgrade_https(tvmaze_ep_img.get("medium")) or c_fm or cm_thumb
                frame_o = sync_open_meta.upgrade_https(tvmaze_ep_img.get("original")) or c_fo or frame_m or cm_thumb
                airdate = str(tvmaze_ep.get("airdate") or slot.get("airdate") or cm_ep.get("released") or "")[:10].strip()
                runtime = common.to_int(tvmaze_ep.get("runtime")) or common.to_int(slot.get("runtime"))
                ep_doc = build_clean_episode_doc(
                    snum, enum, ep_name, airdate, runtime, ep_summary, frame_m, frame_o,
                    stream_id=slot.get("id"), public_only=public_only, config=config,
                )
            else:
                ep_id = normalize_id(slot.get("id"))
                ext = str(slot.get("container_extension") or "mp4").strip() or "mp4"
                ep_info = slot.get("info") if isinstance(slot.get("info"), dict) else {}

                c_img = (cached_ep or {}).get("image") or {}
                c_fm = sync_open_meta.upgrade_https(c_img.get("frameMedium"))
                c_fo = sync_open_meta.upgrade_https(c_img.get("frameOriginal"))
                if c_fm == poster:
                    c_fm = ""
                if c_fo == poster:
                    c_fo = ""

                xtream_frame = safe_image_url(ep_info.get("movie_image"), config, public_only)
                if xtream_frame == poster:
                    xtream_frame = ""

                ep_name = clean_episode_name(
                    str(
                        tvmaze_ep.get("name")
                        or (cached_ep or {}).get("name")
                        or cm_ep.get("name")
                        or cm_ep.get("title")
                        or slot.get("title")
                        or ""
                    ),
                    item["title"],
                )
                raw_plot = sync_open_meta.truncate_summary(ep_info.get("plot"))
                ep_summary = sync_open_meta.truncate_summary(
                    tvmaze_ep.get("summary")
                    or (cached_ep or {}).get("summary")
                    or cm_ep.get("overview")
                    or ("" if raw_plot == summary else raw_plot)
                )
                if ep_summary == summary:
                    ep_summary = ""

                frame_m = (
                    sync_open_meta.upgrade_https(tvmaze_ep_img.get("medium"))
                    or c_fm
                    or cm_thumb
                    or xtream_frame
                )
                frame_o = (
                    sync_open_meta.upgrade_https(tvmaze_ep_img.get("original"))
                    or c_fo
                    or frame_m
                    or cm_thumb
                    or xtream_frame
                )
                airdate = str(
                    tvmaze_ep.get("airdate")
                    or (cached_ep or {}).get("airdate")
                    or ep_info.get("release_date")
                    or cm_ep.get("released")
                    or ""
                )[:10].strip()
                runtime = (
                    common.to_int(tvmaze_ep.get("runtime"))
                    or common.to_int((cached_ep or {}).get("runtime"))
                    or parse_runtime_minutes(slot)
                )
                ep_doc = build_clean_episode_doc(
                    snum, enum, ep_name, airdate, runtime, ep_summary, frame_m, frame_o,
                    stream_id=ep_id, ext=ext, config=config, public_only=public_only,
                )

            seasons_map.setdefault(snum, []).append(ep_doc)

        seasons_list = [
            {
                "seasonNumber": snum,
                "episodes": sorted(ep_items, key=lambda e: e["episodeNumber"]),
            }
            for snum, ep_items in sorted(seasons_map.items(), key=lambda pair: pair[0])
        ]

        platforms = sync_extras.match_item_platforms(
            item["title"],
            item["categories"],
            imdb_id,
            platform_indexes or {},
            extra_title=eng_title,
        )
        for cached_p in cached.get("platforms") or []:
            if cached_p in sync_extras.PLATFORM_TITLES and cached_p not in platforms:
                platforms.append(cached_p)

        bucket = common.shard_bucket(key)
        series_doc: dict[str, Any] = {
            "key": key,
            "contentType": "series",
            "title": item["title"],
            "year": year,
            "rating": rating,
            "imdbId": imdb_id,
            "tvmazeId": tvmaze_id,
            "tvdbId": tvdb_id,
            "ptwiki": ptwiki,
            "genres": genres,
            "categories": item["categories"],
            "tags": item["tags"],
            "summary": summary,
            "image": {"poster": poster, "backdrop": backdrop, "logo": logo},
            "lastModified": item["lastModified"],
            "seasons": seasons_list,
        }
        series_idx_item: dict[str, Any] = {
            "key": key,
            "title": item["title"],
            "year": year,
            "rating": rating,
            "imdbId": imdb_id,
            "genres": genres,
            "categories": item["categories"],
            "summary": summary,
            "image": {"poster": poster, "backdrop": backdrop, "logo": logo},
            "seasonCount": len(seasons_list),
            "shard": f"data/series/{bucket}.json",
        }
        if tmdb_id:
            series_doc["tmdbId"] = tmdb_id
        if reviews:
            series_doc["reviews"] = reviews
        if platforms:
            series_doc["platforms"] = platforms
            series_idx_item["platforms"] = platforms
        series_full.append(series_doc)
        series_index.append(series_idx_item)

    # Atualiza sinopses em portugues em lote na Wikipedia PT para series novas descobertas
    if wiki_pending_titles:
        extra_wiki = sync_open_meta.fetch_wikipedia_pt_summaries(wiki_pending_titles)
        for doc_idx, title_ref in zip(wiki_pending_indices, wiki_pending_titles):
            if extra_wiki.get(title_ref):
                series_full[doc_idx]["summary"] = extra_wiki[title_ref]
                series_index[doc_idx]["summary"] = extra_wiki[title_ref]

    print(f"[INFO] Series processadas: {len(series_full)} (chamadas externas neste ciclo: {lookups_done}).")
    return series_full, series_index


def write_shards(
    base_dir: Path,
    items: list[dict[str, Any]],
    updated_at: int,
    prefix: str,
) -> list[dict[str, Any]]:
    """Agrupa itens por bucket alfanumerico e grava shards JSON atomicos."""
    buckets: dict[str, list[dict[str, Any]]] = {}
    for item in items:
        b = common.shard_bucket(str(item.get("key") or ""))
        buckets.setdefault(b, []).append(item)

    shard_meta: list[dict[str, Any]] = []
    for b, bucket_items in sorted(buckets.items()):
        bucket_items.sort(key=lambda x: str(x.get("title") or "").lower())
        rel_path = f"data/{prefix}/{b}.json"
        out_path = base_dir / f"{b}.json"
        common.atomic_write_json(
            out_path,
            {"updatedAt": updated_at, "bucket": b, "count": len(bucket_items), "items": bucket_items},
            compact=True,
        )
        shard_meta.append({"bucket": b, "path": rel_path, "count": len(bucket_items)})
    return shard_meta


def attach_open_reviews(
    movies: list[dict[str, Any]],
    series_list: list[dict[str, Any]],
    max_lookups: int = 120,
) -> int:
    """Completa reviews em PT-BR sem chave via Filmow + Wikipedia PT (Recepcao/Critica)."""
    candidates: list[dict[str, Any]] = []
    for doc in movies + series_list:
        if doc.get("reviews"):
            continue
        cats = common.normalize_ascii(" ".join(doc.get("categories") or []))
        if "doramas curtos" in cats or "reels shorts" in cats:
            continue
        candidates.append(doc)

    if not candidates:
        return 0

    # Prioriza lancamentos, bem avaliados e titulos com ptwiki/ano conhecido
    def prio(doc: dict[str, Any]) -> tuple[int, int, float, int]:
        cats = " ".join(doc.get("categories") or []).upper()
        lanc = 0 if "LANÇAMENTO" in cats else 1
        yr = int(doc.get("year") or 0)
        rt = float(doc.get("rating") or 0.0)
        has_wiki = 0 if doc.get("ptwiki") else 1
        return (lanc, -yr, -rt, has_wiki)

    candidates.sort(key=prio)
    if max_lookups > 0:
        selected = candidates[:max_lookups]
    else:
        selected = candidates

    filmow_targets = [
        (
            f"{doc.get('contentType')}:{doc.get('key')}",
            str(doc.get("contentType") or "movie"),
            str(doc.get("title") or ""),
            common.to_int(doc.get("year")),
        )
        for doc in selected
    ]
    print(f"[INFO] Buscando avaliacoes em PT-BR no Filmow para {len(filmow_targets)} titulos...")
    filmow_map = sync_extras.batch_fetch_filmow_reviews(filmow_targets)

    added_filmow = 0
    wiki_need_titles: list[str] = []
    wiki_need_docs: list[dict[str, Any]] = []
    for doc in selected:
        tkey = f"{doc.get('contentType')}:{doc.get('key')}"
        revs = filmow_map.get(tkey)
        if revs:
            doc["reviews"] = revs
            added_filmow += 1
        elif doc.get("ptwiki"):
            wiki_need_titles.append(str(doc["ptwiki"]))
            wiki_need_docs.append(doc)

    added_wiki = 0
    if wiki_need_titles:
        wiki_revs = sync_extras.fetch_wikipediapt_critique_batch(wiki_need_titles)
        for doc in wiki_need_docs:
            revs = wiki_revs.get(str(doc.get("ptwiki") or ""))
            if revs:
                doc["reviews"] = revs
                added_wiki += 1

    print(
        f"[OK] Reviews em PT-BR sem chave adicionados: Filmow={added_filmow}, Wikipedia PT={added_wiki}."
    )
    return added_filmow + added_wiki


def main() -> int:
    """Executa sincronizacao sharded da Biblioteca de Informacoes LumenTV."""
    config = common.get_xtream_config()
    if not common.has_xtream_config(config):
        print(
            "[ERROR] XTREAM_URL, XTREAM_USER e XTREAM_PASS sao obrigatorios para alimentar o catalogo. "
            "Arquivos existentes preservados."
        )
        return 1

    public_only = common.is_public_metadata_only()
    use_imdb = os.environ.get("USE_IMDB_DATASET", "true").strip().lower() not in {"0", "false", "no"}
    use_wikidata_batch = os.environ.get("USE_WIKIDATA_BATCH", "true").strip().lower() not in {
        "0",
        "false",
        "no",
    }
    max_lookups = common.to_int(os.environ.get("MAX_EXTERNAL_LOOKUPS"), 600)
    if max_lookups is None:
        max_lookups = 600
    max_cinemeta = common.to_int(os.environ.get("MAX_CINEMETA_CALLS"), 2500)
    if max_cinemeta is None:
        max_cinemeta = 2500
    max_cinemeta_search = common.to_int(os.environ.get("MAX_CINEMETA_SEARCH"), 800)
    if max_cinemeta_search is None:
        max_cinemeta_search = 800
    max_wiki_search = common.to_int(os.environ.get("MAX_WIKI_SEARCH"), 400)
    if max_wiki_search is None:
        max_wiki_search = 400
    max_review_lookups = common.to_int(os.environ.get("MAX_REVIEW_LOOKUPS"), 120)
    if max_review_lookups is None:
        max_review_lookups = 120
    use_cinemeta = os.environ.get("USE_CINEMETA", "true").strip().lower() not in {"0", "false", "no"}
    use_extras = os.environ.get("USE_EXTRAS", "true").strip().lower() not in {"0", "false", "no"}

    trakt_client_id = os.environ.get("TRAKT_CLIENT_ID", "").strip()
    fanart_api_key = os.environ.get("FANART_API_KEY", "").strip()
    tmdb_api_key = os.environ.get("TMDB_API_KEY", "").strip()

    platform_indexes: dict[str, dict[str, set[str]]] = {}
    if use_extras:
        print("[INFO] Carregando indices de plataformas originais (Wikidata/Wikipedia PT/GitHub)...")
        platform_indexes = sync_extras.fetch_platform_indexes()

    root = common.get_project_root()
    data_dir = root / "data"
    movies_dir = data_dir / "filmes"
    series_dir = data_dir / "series"

    cached_movies = load_existing_shards(movies_dir)
    cached_series = load_existing_shards(series_dir)

    xtream_headers = {"User-Agent": common.XTREAM_USER_AGENT}
    raw_vod_cats = common.fetch_json(build_xtream_api_url(config, "get_vod_categories"), headers=xtream_headers)
    raw_series_cats = common.fetch_json(build_xtream_api_url(config, "get_series_categories"), headers=xtream_headers)
    raw_movies = common.fetch_json(build_xtream_api_url(config, "get_vod_streams"), headers=xtream_headers, timeout=45)
    raw_series = common.fetch_json(build_xtream_api_url(config, "get_series"), headers=xtream_headers, timeout=45)

    movies_ok = isinstance(raw_movies, list)
    series_ok = isinstance(raw_series, list)
    if not movies_ok and not series_ok:
        print("[ERROR] Falha ao consultar Xtream Codes. Biblioteca existente preservada.")
        return 1

    vod_cats = (
        {str(c["category_id"]): str(c["category_name"]) for c in raw_vod_cats if isinstance(c, dict)}
        if isinstance(raw_vod_cats, list)
        else {}
    )
    series_cats = (
        {str(c["category_id"]): str(c["category_name"]) for c in raw_series_cats if isinstance(c, dict)}
        if isinstance(raw_series_cats, list)
        else {}
    )

    consolidated_movies = (
        consolidate_movies(raw_movies, vod_cats, config, public_only) if movies_ok else []
    )
    consolidated_series = (
        consolidate_series(raw_series, series_cats, config, public_only) if series_ok else []
    )

    imdb_lookup: dict[str, dict[str, Any]] = {}
    if use_imdb:
        needed_m = {m["titleKey"] for m in consolidated_movies if m["titleKey"]}
        needed_s = {s["key"] for s in consolidated_series if s["key"]}
        imdb_lookup = sync_imdb.build_imdb_lookup(needed_m, needed_s)

    # Busca em lote no Cinemeta para titulos ainda sem IMDb ID (ignorando micro-shorts)
    discovered_imdb: dict[str, str] = {}
    if use_cinemeta:
        search_targets: list[tuple[str, str, str]] = []
        for s in consolidated_series:
            c = cached_series.get(s["key"]) or {}
            hit = imdb_find(imdb_lookup, "series", s["key"], s["year"])
            if not (c.get("imdbId") or (hit or {}).get("imdbId")):
                search_targets.append((s["key"], "series", s["title"]))
        for m in consolidated_movies:
            cats_low = common.normalize_ascii(" ".join(m["categories"]))
            if "doramas curtos" in cats_low or "reels shorts" in cats_low:
                continue
            c = cached_movies.get(m["key"]) or cached_movies.get(m["titleKey"]) or {}
            hit = imdb_find(imdb_lookup, "movie", m["titleKey"], m["year"])
            if not (c.get("imdbId") or (hit or {}).get("imdbId")):
                search_targets.append((m["key"], "movie", m["title"]))
        if max_cinemeta_search > 0:
            search_targets = search_targets[:max_cinemeta_search]
        if search_targets:
            print(f"[INFO] Buscando IMDb ID no Cinemeta Search para {len(search_targets)} titulos...")
            cm_found = sync_cinemeta.batch_search_cinemeta(search_targets)
            for k, hit in cm_found.items():
                iid = str(hit.get("imdb_id") or hit.get("id") or "")
                if iid.startswith("tt"):
                    discovered_imdb[k] = iid
            print(f"[OK] Cinemeta Search descobriu {len(discovered_imdb)} novos IMDb IDs.")

    # Coleta IMDb IDs conhecidos para consulta em lote na Wikidata (CC0) + Wikipedia PT (CC BY-SA)
    wikidata_by_imdb: dict[str, dict[str, Any]] = {}
    wiki_summaries: dict[str, str] = {}
    if use_wikidata_batch:
        batch_imdb_ids: list[str] = []
        for m in consolidated_movies:
            c = cached_movies.get(m["key"]) or cached_movies.get(m["titleKey"]) or {}
            hit = imdb_find(imdb_lookup, "movie", m["titleKey"], m["year"])
            iid = str(c.get("imdbId") or (hit or {}).get("imdbId") or discovered_imdb.get(m["key"]) or "")
            if iid and not (c.get("summary") and c.get("ptwiki")):
                batch_imdb_ids.append(iid)
        for s in consolidated_series:
            c = cached_series.get(s["key"]) or {}
            hit = imdb_find(imdb_lookup, "series", s["key"], s["year"])
            iid = str(c.get("imdbId") or (hit or {}).get("imdbId") or discovered_imdb.get(s["key"]) or "")
            if iid and not (c.get("summary") and c.get("tvmazeId")):
                batch_imdb_ids.append(iid)

        if batch_imdb_ids:
            print(f"[INFO] Consultando Wikidata SPARQL em lote para {len(set(batch_imdb_ids))} IMDb IDs...")
            wikidata_by_imdb = sync_open_meta.query_wikidata_sparql_by_imdb(batch_imdb_ids)
            ptwiki_titles = [
                v["ptwiki"] for v in wikidata_by_imdb.values() if v.get("ptwiki")
            ]
            if ptwiki_titles:
                print(f"[INFO] Buscando {len(set(ptwiki_titles))} sinopses em portugues na Wikipedia PT...")
                wiki_summaries = sync_open_meta.fetch_wikipedia_pt_summaries(ptwiki_titles)

    # Busca direta na Wikipedia PT para titulos ainda sem sinopse em portugues
    wiki_direct_summaries: dict[str, str] = {}
    if use_wikidata_batch and max_wiki_search != 0:
        wiki_search_items: list[tuple[str, str]] = []
        for s in consolidated_series:
            c = cached_series.get(s["key"]) or {}
            hit = imdb_find(imdb_lookup, "series", s["key"], s["year"])
            iid = str(c.get("imdbId") or (hit or {}).get("imdbId") or discovered_imdb.get(s["key"]) or "")
            has_ptwiki = bool(c.get("ptwiki") or (wikidata_by_imdb.get(iid) or {}).get("ptwiki"))
            if not has_ptwiki and not c.get("ptwiki"):
                wiki_search_items.append((s["key"], f"{sync_cinemeta.normalize_search_query(s['title'])} série"))
        for m in consolidated_movies:
            cats_low = common.normalize_ascii(" ".join(m["categories"]))
            if "doramas curtos" in cats_low or "reels shorts" in cats_low:
                continue
            c = cached_movies.get(m["key"]) or cached_movies.get(m["titleKey"]) or {}
            hit = imdb_find(imdb_lookup, "movie", m["titleKey"], m["year"])
            iid = str(c.get("imdbId") or (hit or {}).get("imdbId") or discovered_imdb.get(m["key"]) or "")
            has_ptwiki = bool(c.get("ptwiki") or (wikidata_by_imdb.get(iid) or {}).get("ptwiki"))
            if not has_ptwiki:
                wiki_search_items.append((m["key"], f"{sync_cinemeta.normalize_search_query(m['title'])} filme"))
        if max_wiki_search > 0:
            wiki_search_items = wiki_search_items[:max_wiki_search]
        if wiki_search_items:
            print(f"[INFO] Buscando artigos diretos na Wikipedia PT para {len(wiki_search_items)} titulos...")
            wiki_direct_summaries = sync_open_meta.search_wikipedia_pt_summaries_by_title(wiki_search_items)
            print(f"[OK] Wikipedia PT direta trouxe {len(wiki_direct_summaries)} sinopses em portugues.")

    cinemeta_map: dict[tuple[str, str], dict[str, Any]] = {}
    if use_cinemeta:
        cm_targets: list[tuple[str, str]] = []
        for s in consolidated_series:
            c = cached_series.get(s["key"]) or {}
            c_img = c.get("image") or {}
            hit = imdb_find(imdb_lookup, "series", s["key"], s["year"])
            iid = str(c.get("imdbId") or (hit or {}).get("imdbId") or discovered_imdb.get(s["key"]) or "")
            if iid and (not c_img.get("backdrop") or not c_img.get("logo") or not c.get("summary")):
                cm_targets.append(("series", iid))
        for m in consolidated_movies:
            c = cached_movies.get(m["key"]) or cached_movies.get(m["titleKey"]) or {}
            c_img = c.get("image") or {}
            hit = imdb_find(imdb_lookup, "movie", m["titleKey"], m["year"])
            iid = str(c.get("imdbId") or (hit or {}).get("imdbId") or discovered_imdb.get(m["key"]) or "")
            if iid and (not c_img.get("backdrop") or not c_img.get("logo") or not c.get("summary")):
                cm_targets.append(("movie", iid))
        if max_cinemeta > 0:
            cm_targets = cm_targets[:max_cinemeta]
        if cm_targets:
            print(f"[INFO] Consultando Cinemeta em paralelo para {len(cm_targets)} titulos...")
            cinemeta_map = sync_cinemeta.batch_fetch_cinemeta(cm_targets)
            print(f"[OK] Cinemeta retornou {len(cinemeta_map)} metadados.")

    updated_at = int(time.time())
    movie_shards: list[dict[str, Any]] = []
    series_shards: list[dict[str, Any]] = []
    final_movies: list[dict[str, Any]] = list({id(v): v for v in cached_movies.values()}.values())
    final_series: list[dict[str, Any]] = list({id(v): v for v in cached_series.values()}.values())
    total_movies = len(final_movies)
    total_series = len(final_series)

    if movies_ok:
        enriched_movies = enrich_movies(
            consolidated_movies,
            cached_movies,
            imdb_lookup,
            wikidata_by_imdb,
            wiki_summaries,
            wiki_direct_summaries,
            discovered_imdb,
            cinemeta_map,
            config,
            trakt_client_id,
            fanart_api_key,
            public_only,
            max_lookups,
            platform_indexes=platform_indexes,
            tmdb_api_key=tmdb_api_key,
        )
        final_movies = enriched_movies
        total_movies = len(enriched_movies)
    else:
        print("[WARN] Falha em get_vod_streams; shards de filmes anteriores preservados.")

    series_idx: list[dict[str, Any]] = []
    if series_ok:
        enriched_series, series_idx = process_series(
            consolidated_series,
            cached_series,
            imdb_lookup,
            wikidata_by_imdb,
            wiki_summaries,
            wiki_direct_summaries,
            discovered_imdb,
            cinemeta_map,
            config,
            trakt_client_id,
            fanart_api_key,
            public_only,
            max_lookups,
            platform_indexes=platform_indexes,
            tmdb_api_key=tmdb_api_key,
        )
        final_series = enriched_series
        total_series = len(enriched_series)
    else:
        print("[WARN] Falha em get_series; shards de series anteriores preservados.")

    if use_extras and max_review_lookups != 0 and (movies_ok or series_ok):
        attach_open_reviews(
            final_movies if movies_ok else [],
            final_series if series_ok else [],
            max_review_lookups,
        )

    if movies_ok:
        movie_shards = write_shards(movies_dir, final_movies, updated_at, "filmes")
    if series_ok:
        series_shards = write_shards(series_dir, final_series, updated_at, "series")
        common.atomic_write_json(
            data_dir / "series_index.json",
            {"updatedAt": updated_at, "count": len(series_idx), "items": series_idx},
            compact=True,
        )

    if use_extras:
        orig_path = data_dir / "originais.json"
        existing_orig = common.load_json_file(orig_path, {})
        has_v2_originals = isinstance(existing_orig, dict) and common.to_int(existing_orig.get("version"), 1) >= 2
        if not has_v2_originals:
            originals_payload = sync_extras.build_originals_payload(final_movies, final_series, updated_at)
            common.atomic_write_json(orig_path, originals_payload, compact=True)
            sec_summary = ", ".join(f"{s['title']}={s['total']}" for s in originals_payload["sections"])
        else:
            sec_summary = "v2 preservado para sync_originais.py"
        trending_payload = sync_extras.build_trending_payload(final_movies, final_series, updated_at)
        common.atomic_write_json(data_dir / "em_alta.json", trending_payload, compact=True)
        print(
            f"[OK] Secoes originais ({sec_summary}) e Em Alta ({trending_payload['count']} itens) atualizados."
        )

    manifest = {
        "name": "Biblioteca de Informações LumenTV",
        "updatedAt": updated_at,
        "publicMetadataOnly": public_only,
        "totals": {"movies": total_movies, "series": total_series},
        "files": {
            "seriesIndex": "data/series_index.json",
            "sportsLive": "data/esportes_aovivo.json",
            "tvGuide": "data/programacao_tv.json",
            "tvNow": "data/programacao_agora.json",
            "freeListComplete": "data/lista_gratuita_br.m3u",
            "freeListOpen": "data/lista_gratuita_abertos.m3u",
            "freeListPluto": "data/lista_gratuita_pluto.m3u",
            "freeListIndex": "data/lista_gratuita_br.json",
            "classificationRules": "data/classificacao_regras.json",
            "originals": "data/originais.json",
            "trending": "data/em_alta.json",
        },
        "movieShards": movie_shards,
        "seriesShards": series_shards,
    }
    common.atomic_write_json(data_dir / "manifest.json", manifest)
    print(
        f"[OK] Biblioteca atualizada: {total_movies} filmes ({len(movie_shards)} shards), "
        f"{total_series} series ({len(series_shards)} shards), publicMetadataOnly={public_only}."
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
