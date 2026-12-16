"""Coleta e unifica grade EPG (programacao em tempo real e 24h+) de canais ao vivo BR."""

from __future__ import annotations

import concurrent.futures
import gzip
import re
import time
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from typing import Any

try:
    from . import common
except ImportError:
    import common

MOZ_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)

# Fontes XMLTV comunitarias inspiradas nos grandes agregadores (epg-br, BrazilTVEPG, epgshare01, iptv-org)
EPG_SOURCES: tuple[dict[str, Any], ...] = (
    {
        "name": "epg-br",
        "url": "https://vinnyoliveira.github.io/epg-br/epg-main-24h.xml.gz",
        "priority": 1,
    },
    {
        "name": "BrazilTVEPG-globo",
        "url": "https://raw.githubusercontent.com/limaalef/BrazilTVEPG/main/globo.xml",
        "priority": 2,
    },
    {
        "name": "BrazilTVEPG-main",
        "url": "https://raw.githubusercontent.com/limaalef/BrazilTVEPG/main/epg.xml",
        "priority": 3,
    },
    {
        "name": "BrazilTVEPG-maissbt",
        "url": "https://raw.githubusercontent.com/limaalef/BrazilTVEPG/main/maissbt.xml",
        "priority": 4,
    },
    {
        "name": "BrazilTVEPG-xsports",
        "url": "https://raw.githubusercontent.com/limaalef/BrazilTVEPG/main/xsports.xml",
        "priority": 5,
    },
    {
        "name": "BrazilTVEPG-plutotv",
        "url": "https://raw.githubusercontent.com/limaalef/BrazilTVEPG/main/plutotv.xml",
        "priority": 6,
    },
    {
        "name": "epgshare01-BR1",
        "url": "https://epgshare01.online/epgshare01/epg_ripper_BR1.xml.gz",
        "priority": 7,
    },
    {
        "name": "EPG-Plex-Brazil",
        "url": "https://raw.githubusercontent.com/JulioCesarXY/EPG-Plex-Brazil/main/plex_epg_brasil.xml",
        "priority": 8,
    },
)

IPTV_ORG_CHANNELS_URL = "https://iptv-org.github.io/api/channels.json"
IPTV_ORG_LOGOS_URL = "https://iptv-org.github.io/api/logos.json"

FAMOUS_CHANNEL_HINTS: tuple[str, ...] = (
    "globo",
    "sbt",
    "record",
    "band",
    "redetv",
    "cultura",
    "sportv",
    "premiere",
    "espn",
    "cazetv",
    "caze tv",
    "bandsports",
    "combate",
    "xsports",
    "tnt",
    "space",
    "warner",
    "hbo",
    "cinemax",
    "telecine",
    "megapix",
    "axn",
    "sony",
    "universal",
    "studio universal",
    "paramount",
    "amc",
    "discovery",
    "national geographic",
    "natgeo",
    "history",
    "animal planet",
    "cartoon network",
    "cartoonito",
    "discovery kids",
    "nickelodeon",
    "nick jr",
    "gloob",
    "globonews",
    "cnn brasil",
    "bandnews",
    "jovem pan",
    "viva",
    "multishow",
    "gnt",
    "bis",
    "mtv",
    "comedy central",
    "canal brasil",
    "ge tv",
    "pluto tv",
    "+sbt",
)

SPORTS_CHANNEL_HINTS: tuple[str, ...] = (
    "sportv",
    "premiere",
    "espn",
    "cazetv",
    "caze tv",
    "bandsports",
    "band sports",
    "combate",
    "xsports",
    "ge tv",
    "tnt",
    "space",
    "nba",
    "ufc",
    "nosso futebol",
)

CITY_PREFIX_RE = re.compile(r"^[A-Za-zÀ-ÿ\s]+/[A-Z]{2}\s+")
QUALITY_NOISE_RE = re.compile(
    r"(?i)\b(?:4k|uhd|fhd|hd|sd|h265|hevc|60fps|br|pt|alter|backup|1080p|720p)\b|\([^)]*\)|\[[^\]]*\]|[³²¹]"
)
SPACE_RE = re.compile(r"\s+")
XMLTV_DT_RE = re.compile(r"^(\d{14})\s*([+-]\d{4})?")


def normalize_channel_key(name: str) -> str:
    """Normaliza nome de canal ao vivo para cruzamento robusto com listas M3U/Xtream."""
    cleaned = CITY_PREFIX_RE.sub("", str(name or "").strip())
    cleaned = QUALITY_NOISE_RE.sub(" ", cleaned)
    norm = common.normalize_ascii(cleaned)
    norm = SPACE_RE.sub(" ", norm).strip()
    return re.sub(r"[^a-z0-9]+", "", norm)


def clean_channel_display_name(name: str) -> str:
    """Remove prefixos de cidade/sufixos ruidosos preservando o nome bonito do canal."""
    cleaned = CITY_PREFIX_RE.sub("", str(name or "").strip())
    cleaned = re.sub(r"[³²¹]+", "", cleaned)
    return SPACE_RE.sub(" ", cleaned).strip()


def parse_xmltv_time(raw: str) -> int | None:
    """Converte timestamp XMLTV (`YYYYmmddHHMMSS +ZZZZ`) em Unix epoch UTC."""
    match = XMLTV_DT_RE.match(str(raw or "").strip())
    if not match:
        return None
    dt_part, tz_part = match.group(1), match.group(2)
    try:
        base_dt = datetime.strptime(dt_part, "%Y%m%d%H%M%S")
    except ValueError:
        return None
    if tz_part:
        sign = 1 if tz_part[0] == "+" else -1
        hours = int(tz_part[1:3])
        mins = int(tz_part[3:5])
        tz = timezone(timedelta(hours=sign * hours, minutes=sign * mins))
    else:
        tz = timezone.utc
    return int(base_dt.replace(tzinfo=tz).timestamp())


def clean_epg_desc(raw: str, max_len: int = 180) -> str:
    """Limpa descricao do programa removendo tags HTML e espacos extras."""
    txt = re.sub(r"<[^>]+>", " ", str(raw or ""))
    txt = SPACE_RE.sub(" ", txt).strip()
    if len(txt) <= max_len:
        return txt
    return txt[: max_len - 3].rstrip() + "..."


def _fetch_xmltv(url: str, timeout: int = 30) -> bytes | None:
    req = urllib.request.Request(url, headers={"User-Agent": MOZ_UA, "Accept": "*/*"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = resp.read()
        if url.endswith(".gz") or (len(data) >= 2 and data[:2] == b"\x1f\x8b"):
            data = gzip.decompress(data)
        return data
    except Exception:
        return None


def _fetch_iptv_org_br_logos() -> dict[str, str]:
    """Carrega logos oficiais brasileiros do projeto iptv-org/database via API estatica."""
    logos_by_key: dict[str, str] = {}
    channels = common.fetch_json(IPTV_ORG_CHANNELS_URL, headers={"User-Agent": MOZ_UA}, timeout=20)
    logos = common.fetch_json(IPTV_ORG_LOGOS_URL, headers={"User-Agent": MOZ_UA}, timeout=20)
    if not isinstance(channels, list):
        return logos_by_key

    logo_by_id: dict[str, str] = {}
    if isinstance(logos, list):
        for lg in logos:
            if not isinstance(lg, dict):
                continue
            cid = str(lg.get("channel") or "").strip()
            url = str(lg.get("url") or "").strip()
            if cid and url.startswith("https://") and cid not in logo_by_id:
                logo_by_id[cid] = url

    for ch in channels:
        if not isinstance(ch, dict) or ch.get("country") != "BR":
            continue
        cid = str(ch.get("id") or "").strip()
        icon = logo_by_id.get(cid, "")
        if not icon:
            continue
        names = [str(ch.get("name") or "")] + [str(a) for a in (ch.get("alt_names") or [])]
        for nm in names:
            ckey = normalize_channel_key(nm)
            if ckey and ckey not in logos_by_key:
                logos_by_key[ckey] = icon
    return logos_by_key


def _parse_single_xmltv(
    source: dict[str, Any],
    window_start: int,
    window_end: int,
) -> tuple[dict[str, dict[str, Any]], int]:
    """Faz download e parsing de uma fonte XMLTV dentro da janela horaria."""
    raw = _fetch_xmltv(source["url"])
    if not raw:
        return {}, 0
    try:
        root = ET.fromstring(raw)
    except ET.ParseError:
        return {}, 0

    by_xml_id: dict[str, dict[str, Any]] = {}
    for ch in root.findall("channel"):
        cid = str(ch.get("id") or "").strip()
        if not cid:
            continue
        display_names = [
            clean_channel_display_name(dn.text or "")
            for dn in ch.findall("display-name")
            if (dn.text or "").strip()
        ]
        name = display_names[0] if display_names else clean_channel_display_name(cid)
        if not name:
            continue
        icon_el = ch.find("icon")
        icon = str(icon_el.get("src") or "").strip() if icon_el is not None else ""
        if icon.startswith("http://"):
            icon = "https://" + icon[7:]
        by_xml_id[cid] = {
            "xmlId": cid,
            "name": name,
            "key": normalize_channel_key(name),
            "icon": icon if icon.startswith("https://") else "",
            "programmes": [],
        }

    prog_count = 0
    for pr in root.findall("programme"):
        cid = str(pr.get("channel") or "").strip()
        ch_entry = by_xml_id.get(cid)
        if ch_entry is None:
            continue
        start_ts = parse_xmltv_time(pr.get("start") or "")
        stop_ts = parse_xmltv_time(pr.get("stop") or "")
        if start_ts is None or stop_ts is None or stop_ts <= start_ts:
            continue
        if stop_ts < window_start or start_ts > window_end:
            continue
        title = SPACE_RE.sub(" ", str(pr.findtext("title") or "")).strip()
        if not title:
            continue
        category = SPACE_RE.sub(" ", str(pr.findtext("category") or "")).strip()
        desc = clean_epg_desc(pr.findtext("desc") or "")
        item: dict[str, Any] = {"s": start_ts, "e": stop_ts, "t": title}
        if category:
            item["c"] = category
        if desc:
            item["d"] = desc
        ch_entry["programmes"].append(item)
        prog_count += 1

    return by_xml_id, prog_count


def is_famous_channel(name: str) -> bool:
    norm = common.normalize_ascii(name)
    return any(h in norm for h in FAMOUS_CHANNEL_HINTS)


def is_sports_channel(name: str) -> bool:
    norm = common.normalize_ascii(name)
    return any(h in norm for h in SPORTS_CHANNEL_HINTS)


def collect_epg_guides(now_ts: int | None = None) -> dict[str, Any]:
    """Agrega todas as fontes de EPG BR e monta programacao_tv, programacao_agora e agenda esportiva na TV."""
    ref_ts = now_ts if now_ts is not None else int(time.time())
    window_start = ref_ts - 2 * 3600
    window_end = ref_ts + 36 * 3600

    with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
        futures = {
            pool.submit(_parse_single_xmltv, src, window_start, window_end): src
            for src in EPG_SOURCES
        }
        logo_future = pool.submit(_fetch_iptv_org_br_logos)

        source_results: list[tuple[int, str, dict[str, dict[str, Any]], int]] = []
        for fut, src in futures.items():
            try:
                parsed, cnt = fut.result()
                source_results.append((src["priority"], src["name"], parsed, cnt))
            except Exception:
                source_results.append((src["priority"], src["name"], {}, 0))
        iptv_org_logos = logo_future.result() if logo_future else {}

    source_results.sort(key=lambda x: x[0])

    merged_by_key: dict[str, dict[str, Any]] = {}
    sources_used: list[dict[str, Any]] = []
    for _, sname, ch_map, cnt in source_results:
        if cnt > 0:
            sources_used.append({"name": sname, "channels": len(ch_map), "programmes": cnt})
        for ch in ch_map.values():
            ckey = ch["key"]
            progs = ch["programmes"]
            if not ckey or not progs:
                continue
            existing = merged_by_key.get(ckey)
            if existing is None:
                merged_by_key[ckey] = {
                    "key": ckey,
                    "epgId": ch["xmlId"],
                    "name": ch["name"],
                    "famous": is_famous_channel(ch["name"]),
                    "sports": is_sports_channel(ch["name"]),
                    "icon": ch["icon"] or iptv_org_logos.get(ckey, ""),
                    "source": sname,
                    "programmes": progs,
                }
            else:
                if not existing["icon"]:
                    existing["icon"] = ch["icon"] or iptv_org_logos.get(ckey, "")
                # Completa grade apenas se o canal atual tiver cobertura mais ampla
                if len(progs) > len(existing["programmes"]) + 3:
                    existing["programmes"] = progs
                    existing["source"] = sname

    # Ordena e deduplica programas de cada canal; calcula Agora e A Seguir
    channels_full: list[dict[str, Any]] = []
    channels_now: list[dict[str, Any]] = []
    sports_tv_live: list[dict[str, Any]] = []
    total_progs = 0

    for ch in merged_by_key.values():
        progs_sorted = sorted(ch["programmes"], key=lambda p: (p["s"], p["e"]))
        deduped: list[dict[str, Any]] = []
        for p in progs_sorted:
            if deduped and deduped[-1]["s"] == p["s"] and deduped[-1]["t"] == p["t"]:
                continue
            deduped.append(p)
        if not deduped:
            continue

        total_progs += len(deduped)
        on_now = None
        up_next: list[dict[str, Any]] = []
        for p in deduped:
            if p["s"] <= ref_ts < p["e"]:
                on_now = p
            elif p["s"] > ref_ts and len(up_next) < 2:
                up_next.append(p)

        full_doc: dict[str, Any] = {
            "key": ch["key"],
            "epgId": ch["epgId"],
            "name": ch["name"],
            "famous": ch["famous"],
            "icon": ch["icon"],
            "programmes": deduped,
        }
        channels_full.append(full_doc)

        now_doc: dict[str, Any] = {
            "key": ch["key"],
            "name": ch["name"],
            "famous": ch["famous"],
            "icon": ch["icon"],
        }
        if on_now:
            now_doc["now"] = on_now
        if up_next:
            now_doc["next"] = up_next
        channels_now.append(now_doc)

        if ch["sports"] and (on_now or up_next):
            sports_tv_live.append(
                {
                    "channel": ch["name"],
                    "key": ch["key"],
                    "icon": ch["icon"],
                    "now": on_now,
                    "next": up_next[:2],
                }
            )

    # Famosos primeiro, depois ordem alfabetica
    sort_fn = lambda c: (0 if c.get("famous") else 1, str(c.get("name") or c.get("channel") or "").lower())
    channels_full.sort(key=sort_fn)
    channels_now.sort(key=sort_fn)
    sports_tv_live.sort(key=lambda c: str(c.get("channel") or "").lower())

    tv_guide = {
        "updatedAt": ref_ts,
        "windowHours": 38,
        "channelCount": len(channels_full),
        "famousCount": sum(1 for c in channels_full if c["famous"]),
        "programmeCount": total_progs,
        "sources": sources_used,
        "channels": channels_full,
    }
    tv_now = {
        "updatedAt": ref_ts,
        "channelCount": len(channels_now),
        "channels": channels_now,
    }
    return {
        "tvGuide": tv_guide,
        "tvNow": tv_now,
        "liveSportsOnTv": sports_tv_live,
    }


def main() -> int:
    data_dir = common.get_project_root() / "data"
    res = collect_epg_guides()
    tv_guide = res["tvGuide"]
    tv_now = res["tvNow"]
    if tv_guide["channelCount"] == 0:
        print("[ERROR] Nenhuma fonte EPG retornou canais. Arquivos anteriores preservados.")
        return 1

    common.atomic_write_json(data_dir / "programacao_tv.json", tv_guide, compact=True)
    common.atomic_write_json(data_dir / "programacao_agora.json", tv_now, compact=True)
    print(
        f"[OK] Grade EPG atualizada: {tv_guide['channelCount']} canais "
        f"({tv_guide['famousCount']} famosos), {tv_guide['programmeCount']} programas, "
        f"{len(res['liveSportsOnTv'])} canais esportivos com grade ativa."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
