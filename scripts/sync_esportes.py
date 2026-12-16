"""Coleta jogos ao vivo, agenda multi-dia, resultados e grade EPG de TV ao vivo BR."""

from __future__ import annotations

import concurrent.futures
import os
import re
import sys
import time
import urllib.parse
from datetime import datetime, timedelta, timezone
from typing import Any

try:
    from . import common, sync_epg
except ImportError:
    import common
    import sync_epg

BRT_TZ = timezone(timedelta(hours=-3))
MOZ_UA = sync_epg.MOZ_UA

ESPN_ENDPOINTS: list[dict[str, Any]] = [
    {
        "sport": "Futebol",
        "league": "Brasileirão Série A",
        "url": "https://site.api.espn.com/apis/site/v2/sports/soccer/bra.1/scoreboard",
        "multiday": True,
    },
    {
        "sport": "Futebol",
        "league": "Brasileirão Série B",
        "url": "https://site.api.espn.com/apis/site/v2/sports/soccer/bra.2/scoreboard",
        "multiday": True,
    },
    {
        "sport": "Futebol",
        "league": "Copa do Brasil",
        "url": "https://site.api.espn.com/apis/site/v2/sports/soccer/bra.copa_do_brasil/scoreboard",
        "multiday": False,
    },
    {
        "sport": "Futebol",
        "league": "Libertadores",
        "url": "https://site.api.espn.com/apis/site/v2/sports/soccer/conmebol.libertadores/scoreboard",
        "multiday": True,
    },
    {
        "sport": "Futebol",
        "league": "Sul-Americana",
        "url": "https://site.api.espn.com/apis/site/v2/sports/soccer/conmebol.sudamericana/scoreboard",
        "multiday": True,
    },
    {
        "sport": "Futebol",
        "league": "Champions League",
        "url": "https://site.api.espn.com/apis/site/v2/sports/soccer/uefa.champions/scoreboard",
        "multiday": True,
    },
    {
        "sport": "Futebol",
        "league": "Europa League",
        "url": "https://site.api.espn.com/apis/site/v2/sports/soccer/uefa.europa/scoreboard",
        "multiday": True,
    },
    {
        "sport": "Futebol",
        "league": "Conference League",
        "url": "https://site.api.espn.com/apis/site/v2/sports/soccer/uefa.europa.conf/scoreboard",
        "multiday": False,
    },
    {
        "sport": "Futebol",
        "league": "Premier League",
        "url": "https://site.api.espn.com/apis/site/v2/sports/soccer/eng.1/scoreboard",
        "multiday": True,
    },
    {
        "sport": "Futebol",
        "league": "La Liga",
        "url": "https://site.api.espn.com/apis/site/v2/sports/soccer/esp.1/scoreboard",
        "multiday": True,
    },
    {
        "sport": "Futebol",
        "league": "Serie A Itália",
        "url": "https://site.api.espn.com/apis/site/v2/sports/soccer/ita.1/scoreboard",
        "multiday": True,
    },
    {
        "sport": "Futebol",
        "league": "Bundesliga",
        "url": "https://site.api.espn.com/apis/site/v2/sports/soccer/ger.1/scoreboard",
        "multiday": True,
    },
    {
        "sport": "Futebol",
        "league": "Ligue 1",
        "url": "https://site.api.espn.com/apis/site/v2/sports/soccer/fra.1/scoreboard",
        "multiday": True,
    },
    {
        "sport": "Futebol",
        "league": "Liga Portugal",
        "url": "https://site.api.espn.com/apis/site/v2/sports/soccer/por.1/scoreboard",
        "multiday": False,
    },
    {
        "sport": "Futebol",
        "league": "Liga Argentina",
        "url": "https://site.api.espn.com/apis/site/v2/sports/soccer/arg.1/scoreboard",
        "multiday": False,
    },
    {
        "sport": "Futebol",
        "league": "MLS",
        "url": "https://site.api.espn.com/apis/site/v2/sports/soccer/usa.1/scoreboard",
        "multiday": False,
    },
    {
        "sport": "Automobilismo",
        "league": "Fórmula 1",
        "url": "https://site.api.espn.com/apis/site/v2/sports/racing/f1/scoreboard",
        "multiday": False,
    },
    {
        "sport": "Basquete",
        "league": "NBA",
        "url": "https://site.api.espn.com/apis/site/v2/sports/basketball/nba/scoreboard",
        "multiday": True,
    },
    {
        "sport": "Futebol americano",
        "league": "NFL",
        "url": "https://site.api.espn.com/apis/site/v2/sports/football/nfl/scoreboard",
        "multiday": False,
    },
    {
        "sport": "Hóquei",
        "league": "NHL",
        "url": "https://site.api.espn.com/apis/site/v2/sports/hockey/nhl/scoreboard",
        "multiday": False,
    },
    {
        "sport": "MMA",
        "league": "UFC",
        "url": "https://site.api.espn.com/apis/site/v2/sports/mma/ufc/scoreboard",
        "multiday": False,
    },
    {
        "sport": "Tênis",
        "league": "ATP Tour",
        "url": "https://site.api.espn.com/apis/site/v2/sports/tennis/atp/scoreboard",
        "multiday": False,
    },
    {
        "sport": "Futebol",
        "league": "Futebol Geral",
        "url": "https://site.api.espn.com/apis/site/v2/sports/soccer/all/scoreboard",
        "multiday": False,
    },
]

SPORTS_CHANNEL_KEYWORDS: tuple[str, ...] = (
    "premiere",
    "premier clubes",
    "sportv",
    "espn",
    "cazetv",
    "caze tv",
    "canal goat",
    "paramount",
    "max 0",
    "tnt",
    "space",
    "amazon prime",
    "disney 0",
    "combate",
    "ufc fight pass",
    "bandsports",
    "band sports",
    "fox sports",
    "nosso futebol",
    "sportynet",
    "nsports",
    "zapping sports",
    "onefootball",
    "dazn",
    "nba",
    "ufc",
    "ge tv",
    "globo",
    "sbt",
    "record",
    "band",
    "copinha",
    "copa do brasil",
    "copa do nordeste",
    "campeonato",
    "paulistao",
    "catarinense",
    "paranaense",
    "futebol",
    "esporte",
    "sport",
)

LEAGUE_CHANNEL_HINTS: dict[str, tuple[str, ...]] = {
    "Brasileirão Série A": ("premiere", "sportv", "globo", "caze tv", "amazon prime", "record"),
    "Brasileirão Série B": ("sportv", "premiere", "band", "canal goat", "disney"),
    "Copa do Brasil": ("premiere", "sportv", "globo", "amazon prime", "caze tv"),
    "Libertadores": ("espn", "globo", "paramount", "disney"),
    "Sul-Americana": ("espn", "paramount", "sbt", "disney"),
    "Champions League": ("tnt", "space", "max", "sbt"),
    "Europa League": ("caze tv", "band", "espn"),
    "Conference League": ("caze tv", "espn"),
    "Premier League": ("espn", "disney"),
    "La Liga": ("espn", "disney"),
    "Serie A Itália": ("espn", "disney", "caze tv"),
    "Bundesliga": ("caze tv", "sportv", "band", "canal goat"),
    "Ligue 1": ("caze tv", "espn"),
    "Liga Portugal": ("espn", "disney"),
    "Liga Argentina": ("espn", "disney"),
    "MLS": ("apple tv",),
    "Fórmula 1": ("band", "band sports"),
    "NBA": ("espn", "amazon prime", "band", "nba", "disney"),
    "NFL": ("espn", "disney", "caze tv", "band"),
    "NHL": ("espn", "disney"),
    "UFC": ("combate", "ufc fight pass", "band"),
    "ATP Tour": ("espn", "disney"),
    "Futebol Geral": ("caze tv", "canal goat", "sportv", "espn", "band sports", "xsports", "onefootball"),
}

CHANNEL_DISPLAY_NAMES: dict[str, str] = {
    "premiere": "Premiere",
    "sportv": "SporTV",
    "globo": "Globo",
    "caze tv": "CazéTV",
    "canal goat": "Canal Goat",
    "amazon prime": "Amazon Prime",
    "record": "Record",
    "espn": "ESPN",
    "paramount": "Paramount+",
    "disney": "Disney+",
    "tnt": "TNT",
    "space": "Space",
    "max": "Max",
    "sbt": "SBT",
    "band": "Band",
    "band sports": "BandSports",
    "nba": "NBA",
    "combate": "Combate",
    "ufc fight pass": "UFC Fight Pass",
    "onefootball": "OneFootball",
    "xsports": "Xsports",
    "apple tv": "Apple TV+",
}

MAX_MATCHED_STREAMS = 8
ALTER_RE = re.compile(r"\(\s*alter\s*\)", re.IGNORECASE)


def normalize_text(value: str) -> str:
    """Remove acentos e normaliza espacos para comparacao tolerante."""
    ascii_low = common.normalize_ascii(value)
    return re.sub(r"\s+", " ", ascii_low).strip()


def build_live_stream_url(config: dict[str, str], stream_id: Any, extension: str = "m3u8") -> str:
    """Monta URL de transmissao ao vivo HLS do Xtream Codes."""
    ext = (extension or "m3u8").lstrip(".")
    return f"{config['url']}/live/{config['user']}/{config['password']}/{stream_id}.{ext}"


def fetch_sports_iptv_channels(config: dict[str, str]) -> list[dict[str, Any]]:
    """Consulta canais ao vivo do Xtream Codes e filtra os canais esportivos."""
    if not common.has_xtream_config(config):
        return []

    params = urllib.parse.urlencode(
        {
            "username": config["user"],
            "password": config["password"],
            "action": "get_live_streams",
        }
    )
    url = f"{config['url']}/player_api.php?{params}"
    raw_streams = common.fetch_json(url, headers={"User-Agent": common.XTREAM_USER_AGENT})
    if not isinstance(raw_streams, list):
        print("[WARN] Falha ao consultar get_live_streams; matchedIptvStreams ficara vazio.")
        return []

    channels: list[dict[str, Any]] = []
    for item in raw_streams:
        if not isinstance(item, dict) or item.get("stream_id") is None:
            continue
        channel_name = str(item.get("name") or "").strip()
        norm_name = normalize_text(channel_name)
        if not any(kw in norm_name for kw in SPORTS_CHANNEL_KEYWORDS):
            continue
        stream_id = common.to_int(item.get("stream_id"))
        final_id: int | str = stream_id if stream_id is not None else str(item.get("stream_id"))
        channels.append(
            {
                "streamId": final_id,
                "channelName": channel_name,
                "normName": norm_name,
                "isAlter": bool(ALTER_RE.search(channel_name)),
                "streamUrl": build_live_stream_url(config, final_id),
            }
        )
    return channels


def extract_broadcast_info(competition: dict[str, Any]) -> str:
    """Extrai nomes de emissoras de broadcasts/geoBroadcasts da ESPN."""
    names: list[str] = []
    for broadcast in competition.get("broadcasts") or []:
        if isinstance(broadcast, dict):
            for name in broadcast.get("names") or []:
                if name and str(name) not in names:
                    names.append(str(name))
    for geo in competition.get("geoBroadcasts") or []:
        if isinstance(geo, dict):
            media = geo.get("media") or {}
            short_name = media.get("shortName") or media.get("name")
            if short_name and str(short_name) not in names:
                names.append(str(short_name))
    return " / ".join(names)


def build_suggested_channels(broadcast_info: str, league: str) -> list[str]:
    """Gera lista publica de canais sugeridos (sem expor streams privados)."""
    suggestions: list[str] = []
    for tok in re.split(r"[/,|&]+", broadcast_info or ""):
        clean = tok.strip()
        if clean and clean not in suggestions:
            suggestions.append(clean)
    for hint in LEAGUE_CHANNEL_HINTS.get(league, ()):
        display = CHANNEL_DISPLAY_NAMES.get(hint, hint.title())
        if not any(hint in normalize_text(s) for s in suggestions):
            suggestions.append(display)
    return suggestions[:MAX_MATCHED_STREAMS]


def match_iptv_channels(
    broadcast_info: str,
    league: str,
    sports_channels: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Associa canais esportivos IPTV ao evento priorizando sinais principais (nao Alter)."""
    if not sports_channels:
        return []

    broadcast_tokens = [
        tok.strip()
        for tok in re.split(r"[/,|&]+", normalize_text(broadcast_info))
        if len(tok.strip()) >= 3
    ]
    league_hints = LEAGUE_CHANNEL_HINTS.get(league, ())

    scored: list[tuple[int, int, dict[str, Any]]] = []
    for ch in sports_channels:
        norm = ch["normName"]
        score = 0
        for tok in broadcast_tokens:
            if tok in norm:
                score += 10
        for idx, hint in enumerate(league_hints):
            if hint in norm:
                score += max(2, 6 - idx)
        if score > 0:
            alter_penalty = 1 if ch["isAlter"] else 0
            scored.append((score, -alter_penalty, ch))

    scored.sort(key=lambda pair: (-pair[0], -pair[1], pair[2]["channelName"]))
    return [
        {
            "streamId": ch["streamId"],
            "channelName": ch["channelName"],
            "streamUrl": ch["streamUrl"],
        }
        for _, _, ch in scored[:MAX_MATCHED_STREAMS]
    ]


def extract_competitor(competitor: dict[str, Any] | None) -> dict[str, str]:
    """Extrai nome, placar e logo/foto de time ou atleta na estrutura da ESPN."""
    if not isinstance(competitor, dict):
        return {"name": "", "score": "0", "logo": ""}

    team = competitor.get("team")
    athlete = competitor.get("athlete")
    if isinstance(team, dict):
        name = str(team.get("displayName") or team.get("shortDisplayName") or team.get("name") or "")
        logo = str(team.get("logo") or "")
    elif isinstance(athlete, dict):
        name = str(athlete.get("displayName") or athlete.get("shortName") or "")
        logo = str(
            (athlete.get("headshot") or {}).get("href")
            or (athlete.get("flag") or {}).get("href")
            or ""
        )
    else:
        name = ""
        logo = ""

    raw_score = competitor.get("score")
    if isinstance(raw_score, dict):
        score = str(raw_score.get("displayValue") or raw_score.get("value") or "0")
    elif raw_score is None or raw_score == "":
        score = "0"
    else:
        score = str(raw_score)

    return {"name": name.strip(), "score": score, "logo": logo.strip()}


def parse_espn_datetime(date_str: str) -> datetime | None:
    """Converte timestamp ISO-8601 da ESPN para datetime em UTC."""
    if not date_str:
        return None
    normalized = date_str.strip().replace("Z", "+00:00")
    try:
        dt = datetime.fromisoformat(normalized)
        return dt.astimezone(timezone.utc) if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def is_scheduled_today(event_dt: datetime | None, now_utc: datetime) -> bool:
    """Verifica se o evento agendado ocorre hoje (no horario de Brasilia ou UTC)."""
    if event_dt is None:
        return False
    today_brt = now_utc.astimezone(BRT_TZ).date()
    today_utc = now_utc.date()
    return event_dt.astimezone(BRT_TZ).date() == today_brt or event_dt.date() == today_utc


def format_start_time(event_dt: datetime | None, fallback: str) -> str:
    """Formata data/hora do evento no padrao ISO-8601 UTC com sufixo Z."""
    if event_dt is None:
        return fallback
    return event_dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_league_events(
    scoreboard: dict[str, Any],
    sport: str,
    league: str,
    sports_channels: list[dict[str, Any]],
    now_utc: datetime,
    public_only: bool,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    """Classifica eventos em liveNow, upcomingToday, upcomingNextDays e recentResults."""
    live_now: list[dict[str, Any]] = []
    upcoming_today: list[dict[str, Any]] = []
    upcoming_next: list[dict[str, Any]] = []
    recent_results: list[dict[str, Any]] = []

    cutoff_recent = now_utc - timedelta(hours=30)
    cutoff_future = now_utc + timedelta(hours=72)

    for event in scoreboard.get("events") or []:
        if not isinstance(event, dict):
            continue
        event_id = str(event.get("id") or "")
        competitions = event.get("competitions") or []
        if not competitions:
            continue

        # Em soccer/all a ESPN envia nome da liga no proprio evento (quando disponivel)
        league_name = league
        if league == "Futebol Geral":
            raw_slug = str((event.get("season") or {}).get("slug") or "").strip()
            cleaned_slug = re.sub(r"-+", " ", raw_slug).strip().title()
            league_name = cleaned_slug or str(
                ((scoreboard.get("leagues") or [{}])[0].get("name") or league)
            )

        multi_comp = len(competitions) > 1
        for comp in competitions:
            if not isinstance(comp, dict):
                continue

            status_node = comp.get("status") or event.get("status") or {}
            status_type = status_node.get("type") or {}
            state = str(status_type.get("state") or "").lower()

            start_raw = str(comp.get("date") or event.get("date") or "")
            event_dt = parse_espn_datetime(start_raw)
            is_today = is_scheduled_today(event_dt, now_utc)
            if state == "post":
                if event_dt is None or event_dt < cutoff_recent:
                    continue
            elif state != "in" and not is_today:
                if event_dt is None or event_dt < now_utc or event_dt > cutoff_future:
                    continue

            competitors = comp.get("competitors") or []
            home_comp = next(
                (c for c in competitors if isinstance(c, dict) and c.get("homeAway") == "home"),
                competitors[0] if len(competitors) > 0 else None,
            )
            away_comp = next(
                (c for c in competitors if isinstance(c, dict) and c.get("homeAway") == "away"),
                competitors[1] if len(competitors) > 1 else None,
            )

            broadcast_info = extract_broadcast_info(comp)
            comp_id = str(comp.get("id") or event_id)
            final_event_id = comp_id if (multi_comp and comp_id) else (event_id or comp_id)

            clock = str(
                status_node.get("displayClock")
                or status_type.get("shortDetail")
                or status_type.get("detail")
                or ""
            ).strip()

            venue_name = str(((comp.get("venue") or event.get("venue") or {}).get("fullName")) or "").strip()
            round_name = str(
                ((event.get("season") or {}).get("slug") or "")
                if league != "Futebol Geral"
                else ""
            ).strip()

            status_label = "IN_PROGRESS" if state == "in" else ("FINAL" if state == "post" else "SCHEDULED")
            entry: dict[str, Any] = {
                "eventId": final_event_id,
                "sport": sport,
                "league": league_name,
                "status": status_label,
                "clock": clock if state == "in" else (str(status_type.get("shortDetail") or "F") if state == "post" else ""),
                "startTime": format_start_time(event_dt, start_raw),
                "homeTeam": extract_competitor(home_comp),
                "awayTeam": extract_competitor(away_comp),
                "broadcastInfo": broadcast_info,
                "suggestedChannels": build_suggested_channels(broadcast_info, league),
            }
            if venue_name:
                entry["venue"] = venue_name
            if round_name and "-" not in round_name:
                entry["round"] = round_name
            if not public_only:
                entry["matchedIptvStreams"] = match_iptv_channels(
                    broadcast_info, league, sports_channels
                )

            if state == "in":
                live_now.append(entry)
            elif state == "post":
                recent_results.append(entry)
            elif is_today:
                upcoming_today.append(entry)
            else:
                upcoming_next.append(entry)

    return live_now, upcoming_today, upcoming_next, recent_results


def _fetch_espn_endpoint_urls(base_url: str, multiday: bool, now_brt: datetime) -> list[str]:
    """Gera URLs ESPN em pt-BR (padrao + ontem/amanha/depois para ligas principais)."""
    urls = [f"{base_url}?lang=pt&region=br&limit=100"]
    if multiday:
        for delta in (-1, 1, 2):
            dstr = (now_brt + timedelta(days=delta)).strftime("%Y%m%d")
            urls.append(f"{base_url}?lang=pt&region=br&dates={dstr}&limit=100")
    return urls


def main() -> int:
    """Coleta scoreboards da ESPN + grade EPG brasileira e salva JSONs em data/."""
    public_only = common.is_public_metadata_only()
    use_epg = os.environ.get("USE_EPG", "true").strip().lower() not in {"0", "false", "no"}
    sports_channels = (
        [] if public_only else fetch_sports_iptv_channels(common.get_xtream_config())
    )
    now_utc = datetime.now(timezone.utc)
    now_brt = now_utc.astimezone(BRT_TZ)

    live_by_id: dict[str, dict[str, Any]] = {}
    upcoming_by_id: dict[str, dict[str, Any]] = {}
    next_days_by_id: dict[str, dict[str, Any]] = {}
    recent_by_id: dict[str, dict[str, Any]] = {}
    successful_sources = 0

    fetch_tasks: list[tuple[dict[str, Any], str]] = []
    for source in ESPN_ENDPOINTS:
        for url in _fetch_espn_endpoint_urls(source["url"], bool(source.get("multiday")), now_brt):
            fetch_tasks.append((source, url))

    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
        future_map = {
            pool.submit(common.fetch_json, url, {"User-Agent": MOZ_UA}, 15, 1, 1.0): (source, url)
            for source, url in fetch_tasks
        }
        epg_future = pool.submit(sync_epg.collect_epg_guides, int(now_utc.timestamp())) if use_epg else None

        for fut in concurrent.futures.as_completed(future_map):
            source, _ = future_map[fut]
            data = fut.result()
            if not isinstance(data, dict):
                continue
            successful_sources += 1
            live_items, today_items, next_items, post_items = parse_league_events(
                data, source["sport"], source["league"], sports_channels, now_utc, public_only
            )
            for item in live_items:
                live_by_id.setdefault(item["eventId"], item)
            for item in today_items:
                upcoming_by_id.setdefault(item["eventId"], item)
            for item in next_items:
                next_days_by_id.setdefault(item["eventId"], item)
            for item in post_items:
                recent_by_id.setdefault(item["eventId"], item)

        epg_bundle = epg_future.result() if epg_future is not None else None

    data_dir = common.get_project_root() / "data"
    output_path = data_dir / "esportes_aovivo.json"
    if successful_sources == 0:
        print(
            "[ERROR] Todos os endpoints da ESPN falharam. "
            "Arquivo esportes_aovivo.json existente preservado."
        )
        return 1

    live_now = list(live_by_id.values())
    upcoming_today = sorted(upcoming_by_id.values(), key=lambda item: item.get("startTime") or "")
    upcoming_next_days = sorted(next_days_by_id.values(), key=lambda item: item.get("startTime") or "")
    recent_results = sorted(recent_by_id.values(), key=lambda item: item.get("startTime") or "", reverse=True)[:80]

    payload: dict[str, Any] = {
        "updatedAt": int(time.time()),
        "publicMetadataOnly": public_only,
        "liveNow": live_now,
        "upcomingToday": upcoming_today,
        "upcomingNextDays": upcoming_next_days,
        "recentResults": recent_results,
    }
    if epg_bundle and epg_bundle["tvGuide"]["channelCount"] > 0:
        payload["liveSportsOnTv"] = epg_bundle["liveSportsOnTv"]
        common.atomic_write_json(data_dir / "programacao_tv.json", epg_bundle["tvGuide"], compact=True)
        common.atomic_write_json(data_dir / "programacao_agora.json", epg_bundle["tvNow"], compact=True)
        print(
            f"[OK] Grade EPG salva: {epg_bundle['tvGuide']['channelCount']} canais "
            f"({epg_bundle['tvGuide']['famousCount']} famosos), "
            f"{epg_bundle['tvGuide']['programmeCount']} programas."
        )

    common.atomic_write_json(output_path, payload)

    manifest_path = data_dir / "manifest.json"
    if manifest_path.exists():
        manifest = common.load_json_file(manifest_path, {})
        if isinstance(manifest, dict) and manifest:
            files_node = manifest.setdefault("files", {})
            files_node["sportsLive"] = "data/esportes_aovivo.json"
            if epg_bundle and epg_bundle["tvGuide"]["channelCount"] > 0:
                files_node["tvGuide"] = "data/programacao_tv.json"
                files_node["tvNow"] = "data/programacao_agora.json"
            manifest["sportsUpdatedAt"] = payload["updatedAt"]
            common.atomic_write_json(manifest_path, manifest)

    print(
        f"[OK] Esportes salvo em {output_path}: "
        f"{len(live_now)} ao vivo, {len(upcoming_today)} hoje, "
        f"{len(upcoming_next_days)} proximos dias, {len(recent_results)} resultados, "
        f"publicMetadataOnly={public_only}."
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
