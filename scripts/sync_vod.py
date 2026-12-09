"""Gera e atualiza a Biblioteca de Informacoes LumenTV (Filmes, Series e Episodios).

Extrai titulos via Xtream Codes (sem expor URLs/credenciais quando
PUBLIC_METADATA_ONLY=true), enriquece em lote via IMDb Datasets e de forma
incremental via TVmaze, Jikan (animes), Trakt e Fanart.tv, salvando em shards
leves em `data/filmes/` e `data/series/`.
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
    from . import common, sync_imdb
except ImportError:
    import common
    import sync_imdb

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

EXTERNAL_DELAY_SECONDS = 0.25
ANIME_CATEGORY_HINTS = ("crunchyroll", "funimation", "anime", "animacao", "animação")
NON_GENRE_VOD_CATEGORIES = {
    "lancamentos",
    "legendados",
    "4k",
    "oscar",
    "oscar 2024",
    "oscar 2025",
    "cinema",
}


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


def query_tvmaze(title: str) -> dict[str, Any] | None:
    """Busca serie e episodios no TVmaze."""
    if not title:
        return None
    query = urllib.parse.urlencode({"q": title, "embed": "episodes"})
    data = common.fetch_json(f"https://api.tvmaze.com/singlesearch/shows?{query}")
    time.sleep(EXTERNAL_DELAY_SECONDS)
    return data if isinstance(data, dict) else None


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
    """Seleciona a melhor URL de imagem nas listas do Fanart.tv."""
    if not isinstance(entries, list):
        return ""
    for lang in ("pt", "en", "00", ""):
        for entry in entries:
            if isinstance(entry, dict) and entry.get("url"):
                if not lang or entry.get("lang") == lang:
                    return str(entry["url"])
    return ""


def query_fanart(media_type: str, external_id: Any, fanart_api_key: str) -> dict[str, str]:
    """Busca poster e backdrop HD no Fanart.tv."""
    if not external_id or not fanart_api_key:
        return {"poster": "", "backdrop": ""}
    endpoint = "movies" if media_type == "movie" else "tv"
    url = (
        f"https://webservice.fanart.tv/v3/{endpoint}/"
        f"{urllib.parse.quote(str(external_id))}?api_key={urllib.parse.quote(fanart_api_key)}"
    )
    data = common.fetch_json(url)
    time.sleep(EXTERNAL_DELAY_SECONDS)
    if not isinstance(data, dict):
        return {"poster": "", "backdrop": ""}
    if media_type == "movie":
        poster = pick_fanart_image(data.get("movieposter"))
        backdrop = pick_fanart_image(data.get("moviebackground")) or pick_fanart_image(
            data.get("hdmovieclearart")
        )
    else:
        poster = pick_fanart_image(data.get("tvposter"))
        backdrop = pick_fanart_image(data.get("showbackground"))
    return {"poster": poster, "backdrop": backdrop}


def load_existing_shards(folder: Path) -> dict[str, dict[str, Any]]:
    """Carrega itens salvos de todos os shards JSON existentes numa pasta."""
    indexed: dict[str, dict[str, Any]] = {}
    if not folder.exists():
        return indexed
    for file_path in sorted(folder.glob("*.json")):
        payload = common.load_json_file(file_path, {})
        for item in payload.get("items") or []:
            if isinstance(item, dict) and item.get("key"):
                indexed[str(item["key"])] = item
    return indexed


def safe_image_url(url: Any, config: dict[str, str], public_only: bool) -> str:
    """Retorna URL de imagem publica validando contra vazamento de servidor Xtream."""
    raw = str(url or "").strip()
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
    """Agrupa filmes duplicados entre categorias preservando todos os generos/tags."""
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
        cat_norm = common.normalize_ascii(cat_name)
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
            if cat_norm not in NON_GENRE_VOD_CATEGORIES and cat_name not in entry["genres"]:
                entry["genres"].append(cat_name)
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
    trakt_client_id: str,
    fanart_api_key: str,
    public_only: bool,
    max_external_lookups: int,
) -> list[dict[str, Any]]:
    """Enriquece filmes usando cache, IMDb Dataset e APIs incrementais."""
    lookups_done = 0
    results: list[dict[str, Any]] = []

    for item in consolidated:
        key = item["key"]
        cached = cached_movies.get(key) or {}
        cached_img = cached.get("image") or {}

        imdb_hit = imdb_find(imdb_lookup, "movie", item["titleKey"], item["year"])
        imdb_id = str(cached.get("imdbId") or (imdb_hit or {}).get("imdbId") or "")
        year = item["year"] or cached.get("year") or (imdb_hit or {}).get("year")
        rating = (imdb_hit or {}).get("rating") or cached.get("rating") or item["rating"]

        genres: list[str] = []
        for g in ((imdb_hit or {}).get("genres") or []) + (cached.get("genres") or []) + item["genres"]:
            if g and g not in genres:
                genres.append(g)

        summary = str(cached.get("summary") or "")
        poster = str(cached_img.get("poster") or item["poster"] or "")
        backdrop = str(cached_img.get("backdrop") or "")

        needs_trakt = bool(trakt_client_id and not summary)
        needs_fanart = bool(fanart_api_key and imdb_id and (not poster or not backdrop))

        if (needs_trakt or needs_fanart) and (max_external_lookups == 0 or lookups_done < max_external_lookups):
            if needs_trakt:
                trakt_data = query_trakt(item["title"], "movie", trakt_client_id)
                lookups_done += 1
                if trakt_data:
                    summary = summary or common.strip_html(trakt_data.get("overview"))
                    year = year or common.to_int(trakt_data.get("year"))
                    if rating is None:
                        rating = common.to_float(trakt_data.get("rating"))
                    imdb_id = imdb_id or str((trakt_data.get("ids") or {}).get("imdb") or "")
                    needs_fanart = bool(fanart_api_key and imdb_id and (not poster or not backdrop))
            if needs_fanart and (max_external_lookups == 0 or lookups_done < max_external_lookups):
                fanart = query_fanart("movie", imdb_id, fanart_api_key)
                lookups_done += 1
                poster = poster or fanart["poster"]
                backdrop = backdrop or fanart["backdrop"]

        doc: dict[str, Any] = {
            "key": key,
            "contentType": "movie",
            "title": item["title"],
            "year": year,
            "rating": rating,
            "imdbId": imdb_id,
            "genres": genres,
            "categories": item["categories"],
            "tags": item["tags"],
            "summary": summary,
            "image": {"poster": poster, "backdrop": backdrop},
        }
        if not public_only:
            doc["streams"] = item["streams"]
        results.append(doc)

    print(f"[INFO] Filmes processados: {len(results)} (chamadas externas neste ciclo: {lookups_done}).")
    return results


def consolidate_series(
    raw_series_list: list[dict[str, Any]],
    series_cats: dict[str, str],
    config: dict[str, str],
    public_only: bool,
) -> list[dict[str, Any]]:
    """Agrupa series duplicadas (ex.: variacoes com '_' ou '!') preservando todas as categorias."""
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
        genres = [g.strip() for g in str(raw.get("genre") or "").split(",") if g.strip()]
        backdrop_raw = raw.get("backdrop_path")
        backdrop = (
            str(backdrop_raw[0]).strip()
            if isinstance(backdrop_raw, list) and backdrop_raw
            else str(backdrop_raw or "").strip()
        )
        poster = safe_image_url(raw.get("cover"), config, public_only)
        backdrop = safe_image_url(backdrop, config, public_only)
        summary = common.strip_html(raw.get("plot"))
        rating = common.to_float(raw.get("rating"))
        last_modified = str(raw.get("last_modified") or "")

        entry = grouped.get(tkey)
        if entry is None:
            entry = {
                "key": tkey,
                "title": clean_title,
                "year": year or common.extract_year(raw.get("releaseDate") or raw.get("release_date")),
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
        if not entry["genres"] and genres:
            entry["genres"] = genres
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
        if season_num is not None and ep_num is not None:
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
            if snum is not None and enum is not None:
                indexed[(snum, enum)] = ep
    return indexed


def is_episode_complete(ep: dict[str, Any] | None) -> bool:
    """Verifica se o episodio ja possui sinopse e frame preenchidos."""
    if not isinstance(ep, dict):
        return False
    img = ep.get("image") or {}
    has_frame = bool(str(img.get("frameMedium") or "").strip() or str(img.get("frameOriginal") or "").strip())
    return bool(str(ep.get("summary") or "").strip() and has_frame)


def parse_runtime_minutes(raw_ep: dict[str, Any]) -> int | None:
    """Converte duracao do episodio do Xtream para minutos."""
    info = raw_ep.get("info") if isinstance(raw_ep.get("info"), dict) else {}
    secs = common.to_int(info.get("duration_secs"))
    if secs and secs > 0:
        return max(1, round(secs / 60))
    return common.to_int(info.get("duration"))


def process_series(
    consolidated: list[dict[str, Any]],
    cached_series_map: dict[str, dict[str, Any]],
    imdb_lookup: dict[str, dict[str, Any]],
    config: dict[str, str],
    trakt_client_id: str,
    fanart_api_key: str,
    public_only: bool,
    max_external_lookups: int,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Processa series e episodios com cache incremental e enriquecimento externo."""
    # Baixa get_series_info apenas para series novas ou modificadas
    to_fetch_info: list[dict[str, Any]] = []
    for item in consolidated:
        cached = cached_series_map.get(item["key"])
        has_cached_seasons = bool(cached and cached.get("seasons"))
        same_modified = bool(
            cached and item["lastModified"] and str(cached.get("lastModified") or "") == item["lastModified"]
        )
        if not (has_cached_seasons and same_modified and public_only):
            to_fetch_info.append(item)

    fetched_info: dict[str, list[dict[str, Any]]] = {}

    def fetch_one_series(item: dict[str, Any]) -> tuple[str, list[dict[str, Any]]]:
        all_eps: list[dict[str, Any]] = []
        for sid in item["seriesIds"]:
            info = common.fetch_json(build_xtream_api_url(config, "get_series_info", series_id=sid), timeout=15)
            if isinstance(info, dict):
                all_eps.extend(extract_xtream_episodes(info))
        return item["key"], all_eps

    if to_fetch_info:
        print(f"[INFO] Consultando get_series_info para {len(to_fetch_info)} series...")
        with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
            for s_key, eps in pool.map(fetch_one_series, to_fetch_info):
                fetched_info[s_key] = eps

    lookups_done = 0
    series_full: list[dict[str, Any]] = []
    series_index: list[dict[str, Any]] = []

    for item in consolidated:
        key = item["key"]
        cached = cached_series_map.get(key) or {}
        cached_eps = index_cached_episodes(cached)
        cached_img = cached.get("image") or {}

        imdb_hit = imdb_find(imdb_lookup, "series", key, item["year"])
        imdb_id = str(cached.get("imdbId") or (imdb_hit or {}).get("imdbId") or "")
        year = item["year"] or cached.get("year") or (imdb_hit or {}).get("year")
        rating = (imdb_hit or {}).get("rating") or cached.get("rating") or item["rating"]

        genres: list[str] = []
        for g in ((imdb_hit or {}).get("genres") or []) + (cached.get("genres") or []) + item["genres"]:
            if g and g not in genres:
                genres.append(g)

        summary = str(cached.get("summary") or item["summary"] or "")
        poster = str(cached_img.get("poster") or item["poster"] or "")
        backdrop = str(cached_img.get("backdrop") or item["backdrop"] or "")

        raw_episodes = fetched_info.get(key)
        seasons_list: list[dict[str, Any]] = []

        if raw_episodes is None:
            # Reaproveita temporadas ja salvas quando nao precisou reconsultar get_series_info
            seasons_list = list(cached.get("seasons") or [])
        else:
            # Mescla episodios deduplicados por (season, episodeNumber)
            ep_slots: dict[tuple[int, int], dict[str, Any]] = {}
            for raw_ep in raw_episodes:
                if raw_ep.get("id") is None:
                    continue
                snum = common.to_int(raw_ep.get("season"), 1) or 1
                enum = common.to_int(raw_ep.get("episode_num"), 0) or 0
                if (snum, enum) not in ep_slots:
                    ep_slots[(snum, enum)] = raw_ep

            all_eps_complete = bool(ep_slots) and all(
                is_episode_complete(cached_eps.get(pair)) for pair in ep_slots
            )
            need_external = (not summary or not poster or not all_eps_complete) and (
                max_external_lookups == 0 or lookups_done < max_external_lookups
            )

            tvmaze_show: dict[str, Any] | None = None
            tvmaze_eps: dict[tuple[int, int], dict[str, Any]] = {}
            tvdb_id: Any = cached.get("tvdbId")

            if need_external:
                tvmaze_show = query_tvmaze(item["title"])
                lookups_done += 1
                tvmaze_eps = index_tvmaze_episodes(tvmaze_show)
                if tvmaze_show:
                    tvdb_id = tvdb_id or (tvmaze_show.get("externals") or {}).get("thetvdb")
                    imdb_id = imdb_id or str((tvmaze_show.get("externals") or {}).get("imdb") or "")
                    summary = summary or common.strip_html(tvmaze_show.get("summary"))
                    tvmaze_img = tvmaze_show.get("image") or {}
                    poster = poster or str(tvmaze_img.get("original") or tvmaze_img.get("medium") or "")
                    if rating is None:
                        rating = common.to_float((tvmaze_show.get("rating") or {}).get("average"))

                is_anime = any(
                    hint in common.normalize_ascii(" ".join(item["categories"]))
                    for hint in ANIME_CATEGORY_HINTS
                )
                if not tvmaze_show and is_anime and (max_external_lookups == 0 or lookups_done < max_external_lookups):
                    jikan = query_jikan_anime(item["title"])
                    lookups_done += 1
                    if jikan:
                        summary = summary or common.strip_html(jikan.get("synopsis"))
                        j_img = ((jikan.get("images") or {}).get("jpg") or {})
                        poster = poster or str(j_img.get("large_image_url") or j_img.get("image_url") or "")
                        if rating is None:
                            rating = common.to_float(jikan.get("score"))

                if trakt_client_id and (not summary or not tvdb_id) and (
                    max_external_lookups == 0 or lookups_done < max_external_lookups
                ):
                    trakt_show = query_trakt(item["title"], "show", trakt_client_id)
                    lookups_done += 1
                    if trakt_show:
                        summary = summary or common.strip_html(trakt_show.get("overview"))
                        tvdb_id = tvdb_id or (trakt_show.get("ids") or {}).get("tvdb")
                        imdb_id = imdb_id or str((trakt_show.get("ids") or {}).get("imdb") or "")

                if fanart_api_key and tvdb_id and (not poster or not backdrop) and (
                    max_external_lookups == 0 or lookups_done < max_external_lookups
                ):
                    fanart = query_fanart("tv", tvdb_id, fanart_api_key)
                    lookups_done += 1
                    poster = poster or fanart["poster"]
                    backdrop = backdrop or fanart["backdrop"]

            seasons_map: dict[int, list[dict[str, Any]]] = {}
            for (snum, enum), raw_ep in ep_slots.items():
                ep_id = normalize_id(raw_ep.get("id"))
                ext = str(raw_ep.get("container_extension") or "mp4").strip() or "mp4"
                cached_ep = cached_eps.get((snum, enum))

                if is_episode_complete(cached_ep) and cached_ep:
                    ep_img = cached_ep.get("image") or {}
                    ep_doc: dict[str, Any] = {
                        "season": snum,
                        "episodeNumber": enum,
                        "name": str(cached_ep.get("name") or raw_ep.get("title") or f"Episódio {enum}"),
                        "airdate": str(cached_ep.get("airdate") or ""),
                        "runtime": cached_ep.get("runtime"),
                        "summary": str(cached_ep.get("summary") or ""),
                        "image": {
                            "frameMedium": str(ep_img.get("frameMedium") or ""),
                            "frameOriginal": str(ep_img.get("frameOriginal") or ""),
                        },
                    }
                else:
                    ep_info = raw_ep.get("info") if isinstance(raw_ep.get("info"), dict) else {}
                    tvmaze_ep = tvmaze_eps.get((snum, enum)) or {}
                    tvmaze_ep_img = tvmaze_ep.get("image") or {}
                    xtream_frame = safe_image_url(ep_info.get("movie_image"), config, public_only)

                    ep_summary = common.strip_html(tvmaze_ep.get("summary"))
                    if not ep_summary:
                        raw_plot = common.strip_html(ep_info.get("plot"))
                        # Evita repetir a sinopse da serie inteira quando nao ha sinopse do episodio
                        ep_summary = "" if raw_plot == summary else raw_plot

                    frame_m = str(tvmaze_ep_img.get("medium") or xtream_frame or "").strip()
                    frame_o = str(tvmaze_ep_img.get("original") or frame_m or xtream_frame or "").strip()

                    ep_doc = {
                        "season": snum,
                        "episodeNumber": enum,
                        "name": str(tvmaze_ep.get("name") or raw_ep.get("title") or f"Episódio {enum}").strip(),
                        "airdate": str(tvmaze_ep.get("airdate") or ep_info.get("release_date") or "").strip(),
                        "runtime": common.to_int(tvmaze_ep.get("runtime")) or parse_runtime_minutes(raw_ep),
                        "summary": ep_summary,
                        "image": {
                            "frameMedium": frame_m,
                            "frameOriginal": frame_o,
                        },
                    }

                if not public_only:
                    ep_doc["id"] = ep_id
                    ep_doc["stream"] = {
                        "videoUrl": build_stream_url(config, "series", ep_id, ext),
                        "extension": ext,
                    }

                seasons_map.setdefault(snum, []).append(ep_doc)

            seasons_list = [
                {
                    "seasonNumber": snum,
                    "episodes": sorted(ep_items, key=lambda e: e["episodeNumber"]),
                }
                for snum, ep_items in sorted(seasons_map.items(), key=lambda pair: pair[0])
            ]

        bucket = common.shard_bucket(key)
        series_doc: dict[str, Any] = {
            "key": key,
            "contentType": "series",
            "title": item["title"],
            "year": year,
            "rating": rating,
            "imdbId": imdb_id,
            "genres": genres,
            "categories": item["categories"],
            "tags": item["tags"],
            "summary": summary,
            "image": {"poster": poster, "backdrop": backdrop},
            "lastModified": item["lastModified"],
            "seasons": seasons_list,
        }
        series_full.append(series_doc)
        series_index.append(
            {
                "key": key,
                "title": item["title"],
                "year": year,
                "rating": rating,
                "imdbId": imdb_id,
                "genres": genres,
                "categories": item["categories"],
                "summary": summary,
                "image": {"poster": poster, "backdrop": backdrop},
                "seasonCount": len(seasons_list),
                "shard": f"data/series/{bucket}.json",
            }
        )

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
    max_lookups = common.to_int(os.environ.get("MAX_EXTERNAL_LOOKUPS"), 350)
    if max_lookups is None:
        max_lookups = 350

    trakt_client_id = os.environ.get("TRAKT_CLIENT_ID", "").strip()
    fanart_api_key = os.environ.get("FANART_API_KEY", "").strip()

    root = common.get_project_root()
    data_dir = root / "data"
    movies_dir = data_dir / "filmes"
    series_dir = data_dir / "series"

    cached_movies = load_existing_shards(movies_dir)
    cached_series = load_existing_shards(series_dir)

    raw_vod_cats = common.fetch_json(build_xtream_api_url(config, "get_vod_categories"))
    raw_series_cats = common.fetch_json(build_xtream_api_url(config, "get_series_categories"))
    raw_movies = common.fetch_json(build_xtream_api_url(config, "get_vod_streams"), timeout=45)
    raw_series = common.fetch_json(build_xtream_api_url(config, "get_series"), timeout=45)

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

    updated_at = int(time.time())
    movie_shards: list[dict[str, Any]] = []
    series_shards: list[dict[str, Any]] = []
    total_movies = len(cached_movies)
    total_series = len(cached_series)

    if movies_ok:
        enriched_movies = enrich_movies(
            consolidated_movies,
            cached_movies,
            imdb_lookup,
            trakt_client_id,
            fanart_api_key,
            public_only,
            max_lookups,
        )
        movie_shards = write_shards(movies_dir, enriched_movies, updated_at, "filmes")
        total_movies = len(enriched_movies)
    else:
        print("[WARN] Falha em get_vod_streams; shards de filmes anteriores preservados.")

    if series_ok:
        enriched_series, series_idx = process_series(
            consolidated_series,
            cached_series,
            imdb_lookup,
            config,
            trakt_client_id,
            fanart_api_key,
            public_only,
            max_lookups,
        )
        series_shards = write_shards(series_dir, enriched_series, updated_at, "series")
        total_series = len(enriched_series)
        common.atomic_write_json(
            data_dir / "series_index.json",
            {"updatedAt": updated_at, "count": len(series_idx), "items": series_idx},
            compact=True,
        )
    else:
        print("[WARN] Falha em get_series; shards de series anteriores preservados.")

    manifest = {
        "name": "Biblioteca de Informações LumenTV",
        "updatedAt": updated_at,
        "publicMetadataOnly": public_only,
        "totals": {"movies": total_movies, "series": total_series},
        "files": {
            "seriesIndex": "data/series_index.json",
            "sportsLive": "data/esportes_aovivo.json",
            "classificationRules": "data/classificacao_regras.json",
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
