"""Integracao com Stremio Cinemeta (v3-cinemeta.strem.io) sem necessidade de chave.

Fornece backdrops 16:9, clearlogos, posters, notas IMDb, anos, generos,
sinopses e lista completa de episodios/thumbnails para filmes e series com IMDb ID.
"""

from __future__ import annotations

import concurrent.futures
import re
import urllib.parse
from typing import Any

try:
    from . import common, sync_open_meta
except ImportError:
    import common
    import sync_open_meta

CINEMETA_BASE = "https://v3-cinemeta.strem.io"


def fetch_cinemeta_meta(media_type: str, imdb_id: str) -> dict[str, Any] | None:
    """Consulta metadados completos de filme ou serie no Cinemeta pelo IMDb ID."""
    if not imdb_id or not imdb_id.startswith("tt"):
        return None
    kind = "movie" if media_type == "movie" else "series"
    url = f"{CINEMETA_BASE}/meta/{kind}/{urllib.parse.quote(imdb_id)}.json"
    data = common.fetch_json(url, timeout=12, retries=1)
    if isinstance(data, dict) and isinstance(data.get("meta"), dict):
        return data["meta"]
    return None


SAGA_PREFIX_RE = re.compile(r"^\d{1,2}\s*[-–]\s+")
TRAILING_INDEX_RE = re.compile(r"\.\d+$")


def normalize_search_query(title: str) -> str:
    """Remove prefixos de saga ('1 - ') e sufixos numericos ('.1') para melhorar a busca."""
    cleaned = SAGA_PREFIX_RE.sub("", (title or "").strip())
    cleaned = TRAILING_INDEX_RE.sub("", cleaned).strip()
    return cleaned or (title or "").strip()


def search_cinemeta(media_type: str, title: str) -> dict[str, Any] | None:
    """Busca IMDb ID e ano no catalogo publico do Cinemeta pelo titulo (aceita PT/EN)."""
    clean = normalize_search_query(title)
    if not clean:
        return None
    kind = "movie" if media_type == "movie" else "series"
    url = f"{CINEMETA_BASE}/catalog/{kind}/top/search={urllib.parse.quote(clean)}.json"
    data = common.fetch_json(url, timeout=12, retries=1)
    metas = (data or {}).get("metas") if isinstance(data, dict) else None
    if not isinstance(metas, list) or not metas:
        return None

    target_key = common.title_key(clean)
    best: dict[str, Any] | None = None
    for item in metas[:5]:
        if not isinstance(item, dict):
            continue
        iid = str(item.get("imdb_id") or item.get("id") or "")
        if not iid.startswith("tt"):
            continue
        if common.title_key(item.get("name")) == target_key:
            return item
        if best is None:
            best = item
    return best


def batch_search_cinemeta(
    queries: list[tuple[str, str, str]],
    max_workers: int = 10,
) -> dict[str, dict[str, Any]]:
    """Busca em paralelo no Cinemeta para lista de (key, media_type, title)."""
    if not queries:
        return {}
    results: dict[str, dict[str, Any]] = {}

    def worker(item: tuple[str, str, str]) -> tuple[str, dict[str, Any] | None]:
        k, mtype, title = item
        return k, search_cinemeta(mtype, title)

    with concurrent.futures.ThreadPoolExecutor(max_workers=max_workers) as pool:
        for k, hit in pool.map(worker, queries):
            if hit:
                results[k] = hit
    return results


def batch_fetch_cinemeta(
    items: list[tuple[str, str]],
    max_workers: int = 12,
) -> dict[tuple[str, str], dict[str, Any]]:
    """Busca metadados no Cinemeta em paralelo para lista de (media_type, imdb_id)."""
    unique_pairs = list(
        dict.fromkeys(
            (mtype, iid)
            for mtype, iid in items
            if iid and iid.startswith("tt")
        )
    )
    if not unique_pairs:
        return {}

    results: dict[tuple[str, str], dict[str, Any]] = {}

    def worker(pair: tuple[str, str]) -> tuple[tuple[str, str], dict[str, Any] | None]:
        return pair, fetch_cinemeta_meta(pair[0], pair[1])

    with concurrent.futures.ThreadPoolExecutor(max_workers=max_workers) as pool:
        for pair, meta in pool.map(worker, unique_pairs):
            if meta:
                results[pair] = meta
    return results


def parse_cinemeta_episodes(meta: dict[str, Any] | None) -> dict[tuple[int, int], dict[str, Any]]:
    """Indexa episodios retornados em meta['videos'] por (season, episode)."""
    indexed: dict[tuple[int, int], dict[str, Any]] = {}
    if not isinstance(meta, dict):
        return indexed
    for vid in meta.get("videos") or []:
        if not isinstance(vid, dict):
            continue
        snum = common.to_int(vid.get("season"))
        enum = common.to_int(vid.get("episode") or vid.get("number"))
        if snum and snum > 0 and enum and enum > 0:
            indexed[(snum, enum)] = vid
    return indexed


def extract_cinemeta_artwork(meta: dict[str, Any] | None) -> dict[str, str]:
    """Extrai poster, backdrop 16:9 e logo HTTPS de um objeto meta do Cinemeta."""
    if not isinstance(meta, dict):
        return {"poster": "", "backdrop": "", "logo": ""}
    return {
        "poster": sync_open_meta.upgrade_https(meta.get("poster")),
        "backdrop": sync_open_meta.upgrade_https(meta.get("background")),
        "logo": sync_open_meta.upgrade_https(meta.get("logo")),
    }
