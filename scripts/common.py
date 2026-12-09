"""Utilitarios compartilhados para a Biblioteca de Informacoes LumenTV."""

from __future__ import annotations

import html
import json
import os
import re
import tempfile
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

USER_AGENT = "BibliotecaLumenTV/2.0 (https://github.com/krnsubmundoclan-web/biblioteca-lumentv)"
XTREAM_USER_AGENT = "VLC/3.0.20 LibVLC/3.0.20"
HTML_TAG_RE = re.compile(r"<[^>]+>")
WHITESPACE_RE = re.compile(r"\s+")
NON_ALNUM_RE = re.compile(r"[^a-z0-9]+")


def get_project_root() -> Path:
    """Retorna o diretorio raiz do projeto."""
    return Path(__file__).resolve().parent.parent


def is_public_metadata_only() -> bool:
    """Define se a saida omite URLs/credenciais IPTV (padrao: True)."""
    raw = os.environ.get("PUBLIC_METADATA_ONLY", "true").strip().lower()
    return raw not in {"0", "false", "no", "nao"}


def get_xtream_config() -> dict[str, str]:
    """Le credenciais Xtream Codes exclusivamente de variaveis de ambiente."""
    return {
        "url": os.environ.get("XTREAM_URL", "").strip().rstrip("/"),
        "user": os.environ.get("XTREAM_USER", "").strip(),
        "password": os.environ.get("XTREAM_PASS", "").strip(),
    }


def has_xtream_config(config: dict[str, str]) -> bool:
    """Verifica se todas as credenciais Xtream obrigatorias estao preenchidas."""
    return bool(config.get("url") and config.get("user") and config.get("password"))


def is_safe_public_image_url(url: str, config: dict[str, str] | None = None) -> bool:
    """Garante que URLs de imagem nao exponham o servidor ou credenciais Xtream."""
    if not url:
        return False
    low = url.strip().lower()
    if not (low.startswith("http://") or low.startswith("https://")):
        return False
    if config:
        xtream_url = (config.get("url") or "").lower()
        xtream_user = (config.get("user") or "").lower()
        xtream_pass = (config.get("password") or "").lower()
        if xtream_url and xtream_url in low:
            return False
        if xtream_user and len(xtream_user) >= 3 and xtream_user in low:
            return False
        if xtream_pass and len(xtream_pass) >= 3 and xtream_pass in low:
            return False
    return True


def sanitize_url(url: str) -> str:
    """Oculta credenciais sensiveis ao registrar URLs em logs."""
    parsed = urllib.parse.urlsplit(url)
    if not parsed.query:
        return f"{parsed.scheme}://{parsed.netloc}{parsed.path}"
    query_pairs = urllib.parse.parse_qsl(parsed.query, keep_blank_values=True)
    redacted = [
        (k, "***" if k.lower() in {"username", "password", "api_key"} else v)
        for k, v in query_pairs
    ]
    return urllib.parse.urlunsplit(
        (parsed.scheme, parsed.netloc, parsed.path, urllib.parse.urlencode(redacted), "")
    )


def fetch_json(
    url: str,
    headers: dict[str, str] | None = None,
    timeout: int = 20,
    retries: int = 2,
    backoff_seconds: float = 1.5,
) -> Any | None:
    """Executa HTTP GET com retries simples e retorna JSON decodificado ou None."""
    req_headers = {"User-Agent": USER_AGENT, "Accept": "application/json"}
    if headers:
        req_headers.update(headers)

    for attempt in range(retries + 1):
        request = urllib.request.Request(url, headers=req_headers, method="GET")
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                raw = response.read().decode("utf-8", errors="replace")
                if not raw.strip():
                    return None
                return json.loads(raw)
        except urllib.error.HTTPError as exc:
            if exc.code in {429, 500, 502, 503, 504} and attempt < retries:
                time.sleep(backoff_seconds * (attempt + 1))
                continue
            if exc.code not in {400, 404}:
                print(f"[WARN] HTTP {exc.code} ao consultar {sanitize_url(url)}")
            return None
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, OSError) as exc:
            if attempt < retries:
                time.sleep(backoff_seconds * (attempt + 1))
                continue
            print(f"[WARN] Falha ao consultar {sanitize_url(url)}: {exc}")
            return None
    return None


def load_json_file(path: Path, default: Any) -> Any:
    """Carrega um arquivo JSON existente ou retorna o valor padrao em caso de erro."""
    if not path.exists():
        return default
    try:
        with path.open("r", encoding="utf-8") as fp:
            data = json.load(fp)
        return data if isinstance(data, type(default)) else default
    except (OSError, json.JSONDecodeError) as exc:
        print(f"[WARN] Nao foi possivel ler cache em {path}: {exc}")
        return default


def atomic_write_json(path: Path, payload: Any, compact: bool = False) -> None:
    """Grava JSON de forma atomica para evitar corrupcao do arquivo em falhas."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        prefix=f".{path.stem}_", suffix=".tmp", dir=str(path.parent)
    )
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fp:
            if compact:
                json.dump(payload, fp, ensure_ascii=False, separators=(",", ":"))
            else:
                json.dump(payload, fp, ensure_ascii=False, indent=2)
                fp.write("\n")
        os.replace(tmp_path, path)
    except Exception:
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)
        raise


def strip_html(text: str | None) -> str:
    """Remove marcacoes HTML e normaliza espacos."""
    if not text:
        return ""
    cleaned = HTML_TAG_RE.sub(" ", html.unescape(str(text)))
    return WHITESPACE_RE.sub(" ", cleaned).strip()


def normalize_ascii(text: str | None) -> str:
    """Remove acentos e converte para minusculas."""
    decomposed = unicodedata.normalize("NFKD", text or "")
    return "".join(ch for ch in decomposed if not unicodedata.combining(ch)).lower()


def title_key(text: str | None) -> str:
    """Gera chave alfanumerica compativel com Organizador.chave() do Lumen TV."""
    return NON_ALNUM_RE.sub("", normalize_ascii(text))


def shard_bucket(key: str) -> str:
    """Determina o shard (a..z ou 0_9) a partir da chave normalizada do titulo."""
    if not key:
        return "0_9"
    first = key[0]
    return first if ("a" <= first <= "z") else "0_9"


def to_int(value: Any, default: int | None = None) -> int | None:
    """Converte valor para inteiro com fallback seguro."""
    if value is None or value == "":
        return default
    try:
        return int(float(str(value).strip()))
    except (ValueError, TypeError):
        return default


def to_float(value: Any, default: float | None = None) -> float | None:
    """Converte valor para float com fallback seguro."""
    if value is None or value == "":
        return default
    try:
        return round(float(str(value).strip()), 2)
    except (ValueError, TypeError):
        return default


def extract_year(value: Any) -> int | None:
    """Extrai um ano de 4 digitos de strings de data ou titulo."""
    if not value:
        return None
    match = re.search(r"(19\d{2}|20\d{2})", str(value))
    return int(match.group(1)) if match else None
