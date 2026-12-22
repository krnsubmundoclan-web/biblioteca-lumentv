"""Gera e valida listas IPTV gratuitas brasileiras (Canais Abertos + Pluto TV BR).

Combina multiplas fontes abertas (iptv-org BR, SamuelSantos-R/cattv-playlist,
Free-TV/IPTV e API publica da Pluto TV BR), testa ao vivo se cada stream
responde com playlist HLS/video valida, remove canais geo-bloqueados ou
instaveis e preserva ate 2 links funcionais por canal (qualidade/backup)
casando logos e EPG de `data/programacao_tv.json`.
"""

from __future__ import annotations

import concurrent.futures
import json
import re
import time
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

try:
    from . import common, sync_epg
except ImportError:
    import common
    import sync_epg

MOZ_UA = sync_epg.MOZ_UA
VLC_UA = "VLC/3.0.20 LibVLC/3.0.20"

OPEN_SOURCES: tuple[tuple[str, str], ...] = (
    ("cattv", "https://raw.githubusercontent.com/SamuelSantos-R/cattv-playlist/main/playlist/br.m3u"),
    ("free-tv", "https://raw.githubusercontent.com/Free-TV/IPTV/master/playlists/playlist_brazil.m3u8"),
    ("iptv-org", "https://iptv-org.github.io/iptv/countries/br.m3u"),
)

PLUTO_API_URL = (
    "https://api.pluto.tv/v2/channels?start=2026-01-01T00:00:00Z&stop=2026-01-01T04:00:00Z"
)

EXTINF_ATTR_RE = re.compile(r'([a-zA-Z0-9_-]+)="([^"]*)"')
RAW_IP_RE = re.compile(r"^https?://\d+\.\d+\.\d+\.\d+(?::\d+)?(?:/|$)")
BAD_TAG_RE = re.compile(r"(?i)\[(?:geo-blocked|not 24/7)\]")
QUALITY_TAG_RE = re.compile(r"(?i)\s*\(\d{3,4}p\)|\s*\[[^\]]+\]")
SPACE_RE = re.compile(r"\s+")

# Ordem de prioridade para destacar principais canais abertos e noticias no topo
PRIORITY_HINTS: tuple[str, ...] = (
    "globo",
    "sbt",
    "record",
    "band",
    "cultura",
    "redetv",
    "tv brasil",
    "gazeta",
    "cnn brasil",
    "jovem pan",
    "times brasil",
    "canal uol",
    "canal rural",
    "bandsports",
)

GROUP_PT_MAP: dict[str, str] = {
    "general": "Canais Abertos",
    "geral": "Canais Abertos",
    "news": "Notícias",
    "noticias": "Notícias",
    "sports": "Esportes",
    "esportes": "Esportes",
    "movies": "Filmes",
    "filmes": "Filmes",
    "series": "Séries",
    "kids": "Infantil",
    "infantil": "Infantil",
    "family": "Família",
    "familia": "Família",
    "animation": "Animes e Desenhos",
    "animes": "Animes e Desenhos",
    "music": "Música",
    "musica": "Música",
    "documentary": "Documentários",
    "documentarios": "Documentários",
    "education": "Educação",
    "educacao": "Educação",
    "entertainment": "Entretenimento",
    "entretenimento": "Entretenimento",
    "comedy": "Comédia",
    "comedia": "Comédia",
    "classic": "Clássicos",
    "classicos": "Clássicos",
    "religious": "Religiosos",
    "religioso": "Religiosos",
    "religiosos": "Religiosos",
    "legislative": "Públicos e Legislativos",
    "legislativo": "Públicos e Legislativos",
    "publico": "Públicos e Legislativos",
    "culture": "Cultura",
    "cultura": "Cultura",
    "lifestyle": "Variedades",
    "cooking": "Variedades",
    "compras": "Variedades",
    "outdoor": "Natureza e Campo",
    "business": "Negócios",
    "auto": "Auto e Motor",
    "shop": "Variedades",
    "undefined": "Outros Canais",
}


def clean_channel_name(raw_name: str) -> str:
    """Remove marcadores de resolucao e tags entre colchetes mantendo o nome limpo."""
    name = QUALITY_TAG_RE.sub("", str(raw_name or "")).strip()
    return SPACE_RE.sub(" ", name).strip(" -|")


def extract_resolution_label(raw_name: str) -> str:
    """Extrai tag de qualidade (ex.: 1080p -> FHD, 720p -> HD) quando informada."""
    m = re.search(r"(?i)\((\d{3,4})p\)", str(raw_name or ""))
    if not m:
        return ""
    height = int(m.group(1))
    if height >= 2160:
        return "4K"
    if height >= 1080:
        return "FHD"
    if height >= 720:
        return "HD"
    return "SD"


def map_group_pt(raw_group: str, channel_name: str, is_pluto: bool = False) -> str:
    """Mapeia group-title para categorias limpas em portugues compativeis com o app."""
    low_name = common.normalize_ascii(channel_name)
    if any(k in low_name for k in ("globo", "sbt", "record", "band", "cultura", "redetv", "tv brasil", "gazeta")):
        if "news" in low_name or "bandnews" in low_name:
            return "Notícias"
        if "sport" in low_name:
            return "Esportes"
        if "novela" in low_name:
            return "Entretenimento"
        return "Canais Abertos"
    if any(k in low_name for k in ("cnn", "jovem pan", "bandnews", "times brasil", "canal uol", "news")):
        return "Notícias"
    if any(k in low_name for k in ("sport", "esporte", "caze", "fish tv")):
        return "Esportes"

    if raw_group:
        first_part = re.split(r"[;|,/]+", raw_group)[0].strip()
        norm = common.normalize_ascii(first_part)
        if norm in GROUP_PT_MAP:
            return GROUP_PT_MAP[norm]
        if len(first_part) >= 3:
            return first_part
    return "Pluto TV" if is_pluto else "Canais Abertos"


def parse_m3u_entries(raw_text: str, source_name: str) -> list[dict[str, str]]:
    """Extrai entradas de canais de uma playlist M3U/M3U8."""
    entries: list[dict[str, str]] = []
    lines = raw_text.splitlines()
    for idx, line in enumerate(lines):
        if not line.startswith("#EXTINF:"):
            continue
        url = ""
        j = idx + 1
        while j < len(lines):
            cand = lines[j].strip()
            if cand and not cand.startswith("#"):
                url = cand
                break
            if cand.startswith("#EXTINF:"):
                break
            j += 1
        if not url or not (url.startswith("https://") or url.startswith("http://")):
            continue

        attrs = {k.lower(): v.strip() for k, v in EXTINF_ATTR_RE.findall(line)}
        raw_name = line.split(",", 1)[1].strip() if "," in line else ""
        if not raw_name or BAD_TAG_RE.search(raw_name):
            continue
        if RAW_IP_RE.match(url):
            continue

        entries.append(
            {
                "source": source_name,
                "rawName": raw_name,
                "name": clean_channel_name(raw_name),
                "quality": extract_resolution_label(raw_name),
                "tvgId": attrs.get("tvg-id", ""),
                "logo": attrs.get("tvg-logo", ""),
                "group": attrs.get("group-title", ""),
                "url": url,
                "isPluto": "pluto" in raw_name.lower() or "pluto.tv" in url or "jmp2.uk/plu-" in url,
            }
        )
    return entries


def _fetch_text(url: str, headers: dict[str, str] | None = None, timeout: int = 20) -> str | None:
    hdrs = {"User-Agent": MOZ_UA}
    if headers:
        hdrs.update(headers)
    req = urllib.request.Request(url, headers=hdrs)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.read().decode("utf-8", errors="replace")
    except Exception:
        return None


def fetch_pluto_br_entries() -> list[dict[str, str]]:
    """Coleta canais oficiais da Pluto TV Brasil via API publica com IP BR."""
    raw = _fetch_text(PLUTO_API_URL, headers={"X-Forwarded-For": "200.147.0.1"}, timeout=20)
    if not raw:
        return []
    try:
        channels = json.loads(raw)
    except json.JSONDecodeError:
        return []
    if not isinstance(channels, list):
        return []

    out: list[dict[str, str]] = []
    for ch in channels:
        if not isinstance(ch, dict):
            continue
        name = clean_channel_name(str(ch.get("name") or ""))
        if not name:
            continue
        urls = ((ch.get("stitched") or {}).get("urls") or [])
        hls_url = ""
        for item in urls:
            if isinstance(item, dict) and str(item.get("type") or "").lower() == "hls":
                hls_url = str(item.get("url") or "").strip()
                if hls_url:
                    break
        if not hls_url:
            continue
        logo_obj = ch.get("colorLogoPNG") or ch.get("logo") or {}
        logo = str(logo_obj.get("path") or "").strip() if isinstance(logo_obj, dict) else ""
        cat = str(ch.get("category") or "Pluto TV").strip()
        out.append(
            {
                "source": "pluto-api",
                "rawName": name,
                "name": name,
                "quality": "HD",
                "tvgId": f"{ch.get('slug') or sync_epg.normalize_channel_key(name)}.pluto.br",
                "logo": logo,
                "group": cat,
                "url": hls_url,
                "isPluto": True,
            }
        )
    return out


def verify_stream_live(candidate: dict[str, str], timeout: int = 7) -> dict[str, Any]:
    """Valida se o stream responde 200/3xx com playlist HLS ou fluxo de video valido."""
    url = candidate["url"]
    req = urllib.request.Request(
        url,
        headers={"User-Agent": VLC_UA, "Accept": "*/*"},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            code = int(resp.getcode() or 0)
            ct = str(resp.headers.get("Content-Type") or "").lower()
            chunk = resp.read(768).decode("utf-8", errors="replace")
            valid_hls = "#EXTM3U" in chunk or "#EXT-X-" in chunk
            valid_media = any(tok in ct for tok in ("mpegurl", "video/", "octet-stream", "mp2t"))
            ok = (200 <= code < 400) and (valid_hls or valid_media)
            return {**candidate, "ok": ok, "status": code}
    except Exception:
        return {**candidate, "ok": False, "status": 0}


def load_epg_channel_meta(data_dir: Path) -> dict[str, dict[str, str]]:
    """Carrega logos e epgId ja normalizados de `data/programacao_tv.json`."""
    guide = common.load_json_file(data_dir / "programacao_tv.json", {})
    meta: dict[str, dict[str, str]] = {}
    for ch in guide.get("channels") or []:
        if not isinstance(ch, dict):
            continue
        ckey = str(ch.get("key") or "")
        if ckey and ckey not in meta:
            meta[ckey] = {
                "epgId": str(ch.get("epgId") or ""),
                "icon": str(ch.get("icon") or ""),
                "name": str(ch.get("name") or ""),
            }
    return meta


def format_m3u(channels: list[dict[str, Any]], playlist_title: str, epg_url: str) -> str:
    """Serializa canais validados em M3U8 padrao compativel com LumeoTV/VLC/TiviMate."""
    lines = [f'#EXTM3U x-tvg-url="{epg_url}" playlist-name="{playlist_title}"']
    for ch in channels:
        streams = ch["streams"]
        for idx, st in enumerate(streams):
            q_label = st.get("quality") or ("HD" if idx == 0 else "Backup")
            display_name = ch["name"] if len(streams) == 1 else f"{ch['name']} {q_label}".strip()
            tvg_id = ch["tvgId"].replace('"', "")
            logo = ch["logo"].replace('"', "")
            grp = ch["group"].replace('"', "")
            lines.append(
                f'#EXTINF:-1 tvg-id="{tvg_id}" tvg-name="{display_name}" '
                f'tvg-logo="{logo}" group-title="{grp}",{display_name}'
            )
            lines.append(st["url"])
    return "\n".join(lines) + "\n"


def build_curated_channels(
    verified: list[dict[str, Any]],
    epg_meta: dict[str, dict[str, str]],
    max_backups_per_channel: int = 2,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Agrupa por canal normalizado separando Abertos/Gerais e Pluto TV BR (com backup)."""
    grouped: dict[str, dict[str, Any]] = {}

    for item in verified:
        if not item.get("ok"):
            continue
        ckey = sync_epg.normalize_channel_key(item["name"])
        if not ckey:
            continue
        epg_hit = epg_meta.get(ckey) or {}

        logo = item["logo"]
        if logo.startswith("http://"):
            logo = "https://" + logo[7:]
        if not logo.startswith("https://"):
            logo = epg_hit.get("icon") or ""

        tvg_id = epg_hit.get("epgId") or item["tvgId"] or ckey
        group_pt = map_group_pt(item["group"], item["name"], bool(item["isPluto"]))

        rec = grouped.get(ckey)
        if rec is None:
            rec = {
                "key": ckey,
                "name": item["name"],
                "tvgId": tvg_id,
                "logo": logo,
                "group": group_pt,
                "isPluto": bool(item["isPluto"]),
                "streams": [],
                "_seen_urls": set(),
            }
            grouped[ckey] = rec
        else:
            if not rec["logo"] and logo:
                rec["logo"] = logo

        url = item["url"]
        if url not in rec["_seen_urls"] and len(rec["streams"]) < max_backups_per_channel:
            # Prefere HTTPS na frente quando houver escolha
            rec["_seen_urls"].add(url)
            rec["streams"].append(
                {
                    "url": url,
                    "source": item["source"],
                    "quality": item["quality"],
                    "https": url.startswith("https://"),
                }
            )

    def sort_key(ch: dict[str, Any]) -> tuple[int, int, str]:
        low = common.normalize_ascii(ch["name"])
        prio = 999
        for i, h in enumerate(PRIORITY_HINTS):
            if h in low:
                prio = i
                break
        return (0 if ch["group"] == "Canais Abertos" else 1, prio, low)

    open_list: list[dict[str, Any]] = []
    pluto_list: list[dict[str, Any]] = []
    for rec in grouped.values():
        rec.pop("_seen_urls", None)
        rec["streams"].sort(key=lambda s: (0 if s["https"] else 1, 0 if s["quality"] == "FHD" else 1))
        if rec["isPluto"]:
            pluto_list.append(rec)
        else:
            open_list.append(rec)

    open_list.sort(key=sort_key)
    pluto_list.sort(key=lambda c: (c["group"], c["name"].lower()))
    return open_list, pluto_list


def main() -> int:
    data_dir = common.get_project_root() / "data"
    epg_meta = load_epg_channel_meta(data_dir)

    candidates: list[dict[str, Any]] = []
    seen_urls: set[str] = set()

    for src_name, src_url in OPEN_SOURCES:
        raw = _fetch_text(src_url, timeout=25)
        if not raw:
            print(f"[WARN] Falha ao baixar fonte {src_name}.")
            continue
        parsed = parse_m3u_entries(raw, src_name)
        for p in parsed:
            if p["url"] not in seen_urls:
                seen_urls.add(p["url"])
                candidates.append(p)

    for p in fetch_pluto_br_entries():
        if p["url"] not in seen_urls:
            seen_urls.add(p["url"])
            candidates.append(p)

    print(f"[INFO] Validando {len(candidates)} streams gratuitos brasileiros em paralelo...")
    with concurrent.futures.ThreadPoolExecutor(max_workers=24) as pool:
        verified = list(pool.map(verify_stream_live, candidates))

    ok_count = sum(1 for v in verified if v.get("ok"))
    print(f"[INFO] Streams responsivos: {ok_count}/{len(verified)}.")
    if ok_count == 0:
        print("[ERROR] Nenhum stream respondeu na validacao. Listas anteriores preservadas.")
        return 1

    open_channels, pluto_channels = build_curated_channels(verified, epg_meta, max_backups_per_channel=2)
    epg_url = "https://vinnyoliveira.github.io/epg-br/epg-main-24h.xml.gz"

    open_m3u = format_m3u(open_channels, "LumenTV Gratis - Canais Abertos BR", epg_url)
    pluto_m3u = format_m3u(pluto_channels, "LumenTV Gratis - Pluto TV BR", epg_url)
    combined_m3u = format_m3u(
        open_channels + pluto_channels, "LumenTV Gratis - Completa BR", epg_url
    )

    (data_dir / "lista_gratuita_abertos.m3u").write_text(open_m3u, encoding="utf-8")
    (data_dir / "lista_gratuita_pluto.m3u").write_text(pluto_m3u, encoding="utf-8")
    (data_dir / "lista_gratuita_br.m3u").write_text(combined_m3u, encoding="utf-8")

    now_ts = int(time.time())
    summary_json = {
        "updatedAt": now_ts,
        "lists": {
            "abertos": {
                "file": "data/lista_gratuita_abertos.m3u",
                "channels": len(open_channels),
                "streams": sum(len(c["streams"]) for c in open_channels),
            },
            "pluto": {
                "file": "data/lista_gratuita_pluto.m3u",
                "channels": len(pluto_channels),
                "streams": sum(len(c["streams"]) for c in pluto_channels),
            },
            "completa": {
                "file": "data/lista_gratuita_br.m3u",
                "channels": len(open_channels) + len(pluto_channels),
                "streams": sum(len(c["streams"]) for c in (open_channels + pluto_channels)),
            },
        },
        "channels": [
            {
                "key": c["key"],
                "name": c["name"],
                "group": c["group"],
                "logo": c["logo"],
                "tvgId": c["tvgId"],
                "streamsCount": len(c["streams"]),
            }
            for c in (open_channels + pluto_channels)
        ],
    }
    common.atomic_write_json(data_dir / "lista_gratuita_br.json", summary_json, compact=True)

    manifest_path = data_dir / "manifest.json"
    if manifest_path.exists():
        manifest = common.load_json_file(manifest_path, {})
        if isinstance(manifest, dict) and manifest:
            files_node = manifest.setdefault("files", {})
            files_node["freeListComplete"] = "data/lista_gratuita_br.m3u"
            files_node["freeListOpen"] = "data/lista_gratuita_abertos.m3u"
            files_node["freeListPluto"] = "data/lista_gratuita_pluto.m3u"
            files_node["freeListIndex"] = "data/lista_gratuita_br.json"
            manifest["freeListUpdatedAt"] = now_ts
            common.atomic_write_json(manifest_path, manifest)

    print(
        f"[OK] Listas gratuitas geradas: Abertos={len(open_channels)} canais, "
        f"Pluto={len(pluto_channels)} canais, Completa={len(open_channels) + len(pluto_channels)} canais."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
