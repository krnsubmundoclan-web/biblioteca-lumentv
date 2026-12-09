"""Coleta jogos ao vivo e do dia via ESPN Public Scoreboard API.

Suporta modo publico sem credenciais (`PUBLIC_METADATA_ONLY=true`, gerando
`suggestedChannels` para cruzamento local no app) ou modo privado completo
(`PUBLIC_METADATA_ONLY=false`, cruzando com `get_live_streams` do Xtream Codes).
"""

from __future__ import annotations

import re
import sys
import time
import urllib.parse
from datetime import datetime, timedelta, timezone
from typing import Any

try:
    from . import common
except ImportError:
    import common

BRT_TZ = timezone(timedelta(hours=-3))

ESPN_ENDPOINTS: list[dict[str, str]] = [
    {
        "sport": "Futebol",
        "league": "Brasileirão Série A",
        "url": "https://site.api.espn.com/apis/site/v2/sports/soccer/bra.1/scoreboard",
    },
    {
        "sport": "Futebol",
        "league": "Copa do Brasil",
        "url": "https://site.api.espn.com/apis/site/v2/sports/soccer/bra.copa_do_brasil/scoreboard",
    },
    {
        "sport": "Futebol",
        "league": "Libertadores",
        "url": "https://site.api.espn.com/apis/site/v2/sports/soccer/conmebol.libertadores/scoreboard",
    },
    {
        "sport": "Futebol",
        "league": "Champions League",
        "url": "https://site.api.espn.com/apis/site/v2/sports/soccer/uefa.champions/scoreboard",
    },
    {
        "sport": "Futebol",
        "league": "Premier League",
        "url": "https://site.api.espn.com/apis/site/v2/sports/soccer/eng.1/scoreboard",
    },
    {
        "sport": "Futebol",
        "league": "La Liga",
        "url": "https://site.api.espn.com/apis/site/v2/sports/soccer/esp.1/scoreboard",
    },
    {
        "sport": "Basquete",
        "league": "NBA",
        "url": "https://site.api.espn.com/apis/site/v2/sports/basketball/nba/scoreboard",
    },
    {
        "sport": "MMA",
        "league": "UFC",
        "url": "https://site.api.espn.com/apis/site/v2/sports/mma/ufc/scoreboard",
    },
    {
        "sport": "Futebol",
        "league": "Futebol Geral",
        "url": "https://site.api.espn.com/apis/site/v2/sports/soccer/all/scoreboard",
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
    "Copa do Brasil": ("premiere", "sportv", "globo", "amazon prime", "caze tv"),
    "Libertadores": ("espn", "globo", "paramount", "disney"),
    "Champions League": ("tnt", "space", "max", "sbt"),
    "Premier League": ("espn", "disney"),
    "La Liga": ("espn", "disney"),
    "NBA": ("espn", "amazon prime", "band", "nba", "disney"),
    "UFC": ("combate", "ufc fight pass", "band"),
    "Futebol Geral": ("caze tv", "canal goat", "sportv", "espn", "band sports", "onefootball"),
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
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Classifica eventos de uma liga em liveNow e upcomingToday."""
    live_now: list[dict[str, Any]] = []
    upcoming_today: list[dict[str, Any]] = []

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
            if state == "post":
                continue

            start_raw = str(comp.get("date") or event.get("date") or "")
            event_dt = parse_espn_datetime(start_raw)
            if state != "in" and not is_scheduled_today(event_dt, now_utc):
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

            entry: dict[str, Any] = {
                "eventId": final_event_id,
                "sport": sport,
                "league": league_name,
                "status": "IN_PROGRESS" if state == "in" else "SCHEDULED",
                "clock": clock if state == "in" else "",
                "startTime": format_start_time(event_dt, start_raw),
                "homeTeam": extract_competitor(home_comp),
                "awayTeam": extract_competitor(away_comp),
                "broadcastInfo": broadcast_info,
                "suggestedChannels": build_suggested_channels(broadcast_info, league),
            }
            if not public_only:
                entry["matchedIptvStreams"] = match_iptv_channels(
                    broadcast_info, league, sports_channels
                )

            if state == "in":
                live_now.append(entry)
            else:
                upcoming_today.append(entry)

    return live_now, upcoming_today


def main() -> int:
    """Coleta scoreboards da ESPN e salva data/esportes_aovivo.json."""
    public_only = common.is_public_metadata_only()
    sports_channels = (
        [] if public_only else fetch_sports_iptv_channels(common.get_xtream_config())
    )
    now_utc = datetime.now(timezone.utc)

    live_by_id: dict[str, dict[str, Any]] = {}
    upcoming_by_id: dict[str, dict[str, Any]] = {}
    successful_sources = 0

    for source in ESPN_ENDPOINTS:
        data = common.fetch_json(source["url"])
        if not isinstance(data, dict):
            print(f"[WARN] Falha ao consultar scoreboard de {source['league']}.")
            continue
        successful_sources += 1
        live_items, upcoming_items = parse_league_events(
            data, source["sport"], source["league"], sports_channels, now_utc, public_only
        )
        for item in live_items:
            live_by_id.setdefault(item["eventId"], item)
        for item in upcoming_items:
            upcoming_by_id.setdefault(item["eventId"], item)

    output_path = common.get_project_root() / "data" / "esportes_aovivo.json"
    if successful_sources == 0:
        print(
            "[ERROR] Todos os endpoints da ESPN falharam. "
            "Arquivo esportes_aovivo.json existente preservado."
        )
        return 1

    live_now = list(live_by_id.values())
    upcoming_today = sorted(upcoming_by_id.values(), key=lambda item: item.get("startTime") or "")
    payload = {
        "updatedAt": int(time.time()),
        "publicMetadataOnly": public_only,
        "liveNow": live_now,
        "upcomingToday": upcoming_today,
    }
    common.atomic_write_json(output_path, payload)
    print(
        f"[OK] Esportes salvo em {output_path}: "
        f"{len(live_now)} ao vivo, {len(upcoming_today)} hoje, publicMetadataOnly={public_only}."
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
