"""Leitor em streaming dos datasets nao-comerciais do IMDb (datasets.imdbws.com).

Filtra apenas titulos presentes no catalogo para classificar em lote
(ano, generos, tipo real, nota IMDb e imdbId) com baixo uso de memoria.
"""

from __future__ import annotations

import gzip
import io
import urllib.error
import urllib.request
from typing import Any

try:
    from . import common
except ImportError:
    import common

IMDB_BASICS_URL = "https://datasets.imdbws.com/title.basics.tsv.gz"
IMDB_RATINGS_URL = "https://datasets.imdbws.com/title.ratings.tsv.gz"

GENRE_PT_MAP: dict[str, str] = {
    "Action": "Ação",
    "Adventure": "Aventura",
    "Animation": "Animação",
    "Biography": "Biografia",
    "Comedy": "Comédia",
    "Crime": "Crime",
    "Documentary": "Documentário",
    "Drama": "Drama",
    "Family": "Família",
    "Fantasy": "Fantasia",
    "History": "História",
    "Horror": "Terror",
    "Music": "Música",
    "Musical": "Musical",
    "Mystery": "Mistério",
    "Romance": "Romance",
    "Sci-Fi": "Ficção Científica",
    "Sport": "Esporte",
    "Thriller": "Suspense",
    "War": "Guerra",
    "Western": "Faroeste",
}

MOVIE_TYPES = {"movie", "tvMovie", "short", "video"}
SERIES_TYPES = {"tvSeries", "tvMiniSeries"}


def translate_genres(raw_genres: str) -> list[str]:
    """Traduz lista de generos separados por virgula do IMDb para portugues."""
    if not raw_genres or raw_genres == r"\N":
        return []
    result: list[str] = []
    for g in raw_genres.split(","):
        g = g.strip()
        if not g:
            continue
        mapped = GENRE_PT_MAP.get(g, g)
        if mapped not in result:
            result.append(mapped)
    return result


def build_imdb_lookup(
    needed_movie_keys: set[str],
    needed_series_keys: set[str],
    timeout: int = 60,
) -> dict[str, dict[str, Any]]:
    """Baixa title.basics e title.ratings em streaming e retorna matches indexados.

    Chaves de retorno:
    - "movie:{key}:{year}" e "movie:{key}"
    - "series:{key}:{year}" e "series:{key}"
    """
    if not needed_movie_keys and not needed_series_keys:
        return {}

    candidates_by_tconst: dict[str, dict[str, Any]] = {}
    keys_by_tconst: dict[str, list[tuple[str, str, int | None]]] = {}

    req = urllib.request.Request(
        IMDB_BASICS_URL, headers={"User-Agent": common.USER_AGENT}
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            with gzip.GzipFile(fileobj=resp) as gz:
                text_stream = io.TextIOWrapper(gz, encoding="utf-8", errors="replace")
                header = text_stream.readline()
                if not header:
                    return {}
                for line in text_stream:
                    parts = line.rstrip("\n").split("\t")
                    if len(parts) < 9:
                        continue
                    tconst, title_type, primary_title, original_title, is_adult, start_year, _, _, genres = parts[:9]

                    if title_type in MOVIE_TYPES:
                        kind = "movie"
                        target_keys = needed_movie_keys
                    elif title_type in SERIES_TYPES:
                        kind = "series"
                        target_keys = needed_series_keys
                    else:
                        continue

                    if not target_keys:
                        continue

                    k1 = common.title_key(primary_title)
                    k2 = common.title_key(original_title)
                    matched_keys: list[str] = []
                    if k1 and k1 in target_keys:
                        matched_keys.append(k1)
                    if k2 and k2 != k1 and k2 in target_keys:
                        matched_keys.append(k2)
                    if not matched_keys:
                        continue

                    year_val = common.to_int(start_year) if start_year != r"\N" else None
                    entry = {
                        "imdbId": tconst,
                        "kind": kind,
                        "year": year_val,
                        "genres": translate_genres(genres),
                        "isAdult": is_adult == "1",
                        "rating": None,
                        "votes": 0,
                    }
                    candidates_by_tconst[tconst] = entry
                    keys_by_tconst[tconst] = [
                        (kind, mk, year_val) for mk in matched_keys
                    ]
    except (urllib.error.URLError, TimeoutError, OSError, EOFError) as exc:
        print(f"[WARN] Falha ao baixar dataset title.basics do IMDb: {exc}")
        return {}

    if not candidates_by_tconst:
        return {}

    # Enriquece os candidatos encontrados com nota e numero de votos do title.ratings
    req_ratings = urllib.request.Request(
        IMDB_RATINGS_URL, headers={"User-Agent": common.USER_AGENT}
    )
    try:
        with urllib.request.urlopen(req_ratings, timeout=timeout) as resp:
            with gzip.GzipFile(fileobj=resp) as gz:
                text_stream = io.TextIOWrapper(gz, encoding="utf-8", errors="replace")
                text_stream.readline()
                for line in text_stream:
                    parts = line.rstrip("\n").split("\t")
                    if len(parts) < 3:
                        continue
                    tconst, avg_rating, num_votes = parts[:3]
                    cand = candidates_by_tconst.get(tconst)
                    if cand is not None:
                        cand["rating"] = common.to_float(avg_rating)
                        cand["votes"] = common.to_int(num_votes, 0) or 0
    except (urllib.error.URLError, TimeoutError, OSError, EOFError) as exc:
        print(f"[WARN] Falha ao baixar dataset title.ratings do IMDb: {exc}")

    # Consolida escolhendo o titulo mais votado em caso de colisao de chave
    lookup: dict[str, dict[str, Any]] = {}
    for tconst, cand in candidates_by_tconst.items():
        for kind, mk, year_val in keys_by_tconst[tconst]:
            base_key = f"{kind}:{mk}"
            prev_base = lookup.get(base_key)
            if prev_base is None or cand["votes"] > prev_base["votes"]:
                lookup[base_key] = cand
            if year_val is not None:
                year_key = f"{kind}:{mk}:{year_val}"
                prev_year = lookup.get(year_key)
                if prev_year is None or cand["votes"] > prev_year["votes"]:
                    lookup[year_key] = cand

    print(
        f"[OK] IMDb Dataset indexado: {len(candidates_by_tconst)} titulos casados "
        f"({len(lookup)} chaves)."
    )
    return lookup
