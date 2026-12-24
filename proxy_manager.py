#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Proxy rotation & validation manager for NKON Monitor.

Reads proxies from a plain-text file (default: proxies.txt), validates syntax on startup,
selects a random healthy proxy excluding the one used on the previous run, retries up to
PROXY_MAX_RETRIES times, and falls back gracefully to a direct connection if none respond.
"""

import ipaddress
import logging
import os
import random
import re
from dataclasses import dataclass
from typing import Callable, List, Optional, Tuple
from urllib.parse import quote, unquote, urlsplit

import settings

logger = logging.getLogger(__name__)

ALLOWED_SCHEMES = ("http", "https", "socks5", "socks5h")
_HOSTNAME_RE = re.compile(r"^[A-Za-z0-9.-]+$")
_URL_CREDS_RE = re.compile(r"(https?|socks5h?)://[^:@/\s]+:[^@/\s]*@")


class ProxyConfigError(ValueError):
    """Raised when one or more active lines in the proxy list file are invalid."""

    def __init__(self, file_path: str, errors: List[str]):
        self.file_path = file_path
        self.errors = list(errors)
        joined = "; ".join(self.errors[:10])
        super().__init__(f"Invalid proxy config '{file_path}': {joined}")


@dataclass(frozen=True)
class ProxyEntry:
    scheme: str
    host: str
    port: int
    username: str = ""
    password: str = ""
    line_no: int = 0

    @property
    def display(self) -> str:
        """Credential-free representation safe for logs and last_proxy.txt."""
        host = f"[{self.host}]" if ":" in self.host else self.host
        return f"{self.scheme}://{host}:{self.port}"

    @property
    def url(self) -> str:
        """Full proxy URL with URL-encoded credentials (when present)."""
        host = f"[{self.host}]" if ":" in self.host else self.host
        if self.username or self.password:
            u = quote(self.username, safe="")
            p = quote(self.password, safe="")
            return f"{self.scheme}://{u}:{p}@{host}:{self.port}"
        return f"{self.scheme}://{host}:{self.port}"


def scrub_credentials(text: str, entries: Optional[List[ProxyEntry]] = None) -> str:
    """Removes proxy credentials from arbitrary text/error messages."""
    if not text:
        return ""
    out = _URL_CREDS_RE.sub(r"\1://***@", str(text))
    secrets = set()
    env_pass = getattr(settings, "PROXY_PASS", "")
    if env_pass:
        secrets.add(env_pass)
        secrets.add(quote(env_pass, safe=""))
    if entries:
        for entry in entries:
            if entry.password:
                secrets.add(entry.password)
                secrets.add(quote(entry.password, safe=""))
    for secret in sorted(secrets, key=len, reverse=True):
        if secret and secret in out:
            out = out.replace(secret, "***")
    return out


def _validate_host(host: str) -> str:
    if not host:
        raise ValueError("порожній host")
    cleaned = host.strip("[]")
    if not cleaned:
        raise ValueError("порожній host")
    try:
        ipaddress.ip_address(cleaned)
        return cleaned
    except ValueError:
        pass
    if not _HOSTNAME_RE.match(cleaned) or cleaned[0] in ".-" or cleaned[-1] in ".-" or ".." in cleaned:
        raise ValueError(f"некоректний host '{host}'")
    return cleaned


def _validate_port(port_raw) -> int:
    if port_raw is None:
        raise ValueError("відсутній port")
    s = str(port_raw).strip()
    if not s.isdigit():
        raise ValueError(f"некоректний port '{port_raw}' (очікується число 1..65535)")
    port = int(s)
    if not (1 <= port <= 65535):
        raise ValueError(f"port {port} поза межами 1..65535")
    return port


def _parse_url_style(line: str, default_user: str, default_pass: str, line_no: int) -> ProxyEntry:
    parts = urlsplit(line)
    scheme = (parts.scheme or "").lower()
    if scheme not in ALLOWED_SCHEMES:
        raise ValueError(
            f"непідтримувана схема '{scheme}' (дозволено: {', '.join(ALLOWED_SCHEMES)})"
        )
    if parts.path not in ("", "/") or parts.query or parts.fragment:
        raise ValueError(f"зайвий шлях або параметри у '{line}'")
    if not parts.netloc:
        raise ValueError(f"відсутня адреса у '{line}'")

    try:
        raw_port = parts.port
    except ValueError as exc:
        raise ValueError(f"некоректний port у '{line}'") from exc

    host = _validate_host(parts.hostname or "")
    port = _validate_port(raw_port)

    if parts.username is not None or parts.password is not None:
        username = unquote(parts.username or "")
        password = unquote(parts.password or "")
        if not username:
            raise ValueError("порожній логін перед ':' або '@'")
    else:
        username = default_user
        password = default_pass

    return ProxyEntry(
        scheme=scheme,
        host=host,
        port=port,
        username=username,
        password=password,
        line_no=line_no,
    )


def parse_proxy_line(
    raw_line: str,
    line_no: int,
    default_user: str = "",
    default_pass: str = "",
) -> Optional[ProxyEntry]:
    """
    Parses a single line from proxies.txt. Returns None for empty or comment-only lines.

    Supported formats:
      - host:port
      - scheme://host:port
      - host:port:user:pass
      - user:pass@host:port
      - scheme://user:pass@host:port
    """
    line = raw_line.split("#", 1)[0].strip()
    if not line:
        return None
    if any(ch.isspace() for ch in line):
        raise ValueError("неприпустимі пробіли всередині рядка проксі")

    if "://" in line:
        return _parse_url_style(line, default_user, default_pass, line_no)

    if "@" in line:
        return _parse_url_style(f"http://{line}", default_user, default_pass, line_no)

    colon_parts = line.split(":")
    if len(colon_parts) == 2:
        host = _validate_host(colon_parts[0])
        port = _validate_port(colon_parts[1])
        return ProxyEntry(
            scheme="http",
            host=host,
            port=port,
            username=default_user,
            password=default_pass,
            line_no=line_no,
        )
    if len(colon_parts) == 4:
        host = _validate_host(colon_parts[0])
        port = _validate_port(colon_parts[1])
        username = colon_parts[2]
        password = colon_parts[3]
        if not username:
            raise ValueError("порожній логін у форматі host:port:user:pass")
        return ProxyEntry(
            scheme="http",
            host=host,
            port=port,
            username=username,
            password=password,
            line_no=line_no,
        )

    raise ValueError(
        "невірний формат (очікується host:port, scheme://host:port, "
        "host:port:user:pass, user:pass@host:port або scheme://user:pass@host:port)"
    )


def load_proxy_file(
    file_path: str,
    default_user: Optional[str] = None,
    default_pass: Optional[str] = None,
) -> List[ProxyEntry]:
    """Reads, validates every active line, and deduplicates proxies from file_path."""
    if default_user is None:
        default_user = getattr(settings, "PROXY_USER", "")
    if default_pass is None:
        default_pass = getattr(settings, "PROXY_PASS", "")

    entries: List[ProxyEntry] = []
    errors: List[str] = []
    seen = set()

    with open(file_path, "r", encoding="utf-8-sig") as f:
        for line_no, raw_line in enumerate(f, start=1):
            try:
                entry = parse_proxy_line(
                    raw_line,
                    line_no=line_no,
                    default_user=default_user,
                    default_pass=default_pass,
                )
            except ValueError as exc:
                errors.append(f"{file_path}:{line_no}: {exc}")
                continue

            if entry is None:
                continue
            if entry.display in seen:
                logger.warning(f"⚠️ Дублікат проксі у {file_path}:{line_no}: {entry.display} (пропущено)")
                continue
            seen.add(entry.display)
            entries.append(entry)

    if errors:
        raise ProxyConfigError(file_path, errors)

    return entries


def check_proxy(
    entry: ProxyEntry,
    check_url: Optional[str] = None,
    timeout: Optional[float] = None,
) -> Tuple[bool, str]:
    """Performs a lightweight health-check against check_url through entry."""
    url = check_url or getattr(settings, "PROXY_CHECK_URL", "https://www.nkon.nl/robots.txt")
    t = float(timeout if timeout is not None else getattr(settings, "PROXY_CHECK_TIMEOUT", 8.0))
    proxies = {"http": entry.url, "https": entry.url}

    try:
        try:
            from curl_cffi import requests as cffi_requests

            resp = cffi_requests.get(
                url,
                impersonate="chrome",
                proxies=proxies,
                timeout=t,
                allow_redirects=False,
            )
        except ImportError:
            import requests

            resp = requests.get(
                url,
                proxies=proxies,
                timeout=t,
                allow_redirects=False,
            )
    except Exception as exc:
        msg = (str(exc).splitlines() or [type(exc).__name__])[0]
        return False, scrub_credentials(msg, [entry])[:160]

    status = int(resp.status_code)
    if status < 400 or status == 404:
        return True, f"HTTP {status}"
    return False, f"HTTP {status}"


def read_last_proxy(last_proxy_file: str) -> Optional[str]:
    if not last_proxy_file or not os.path.exists(last_proxy_file):
        return None
    try:
        with open(last_proxy_file, "r", encoding="utf-8") as f:
            val = f.read().strip()
            return val or None
    except Exception as exc:
        logger.warning(f"⚠️ Не вдалося прочитати {last_proxy_file}: {exc}")
        return None


def write_last_proxy(last_proxy_file: str, display: str) -> None:
    if not last_proxy_file:
        return
    try:
        parent = os.path.dirname(last_proxy_file)
        if parent:
            os.makedirs(parent, exist_ok=True)
        with open(last_proxy_file, "w", encoding="utf-8") as f:
            f.write(display.strip() + "\n")
    except Exception as exc:
        logger.warning(f"⚠️ Не вдалося записати {last_proxy_file}: {exc}")


def select_working_proxy(
    entries: List[ProxyEntry],
    last_proxy_file: Optional[str] = None,
    max_retries: Optional[int] = None,
    check_url: Optional[str] = None,
    timeout: Optional[float] = None,
    persist_last: bool = True,
    check_fn: Optional[Callable[[ProxyEntry, Optional[str], Optional[float]], Tuple[bool, str]]] = None,
    rng: Optional[random.Random] = None,
) -> Tuple[Optional[ProxyEntry], List[str]]:
    """
    Randomly selects a working proxy excluding the last used one (when >= 2 active).
    Tries up to 1 + max_retries distinct proxies.
    """
    if not entries:
        return None, []

    if last_proxy_file is None:
        last_proxy_file = getattr(settings, "PROXY_LAST_FILE", "last_proxy.txt")
    if max_retries is None:
        max_retries = getattr(settings, "PROXY_MAX_RETRIES", 3)

    last_used = read_last_proxy(last_proxy_file)
    if len(entries) >= 2 and last_used:
        candidates = [e for e in entries if e.display != last_used]
        if not candidates:
            candidates = list(entries)
    else:
        candidates = list(entries)

    (rng or random).shuffle(candidates)
    max_attempts = min(len(candidates), 1 + max(0, int(max_retries)))
    checker = check_fn or check_proxy

    failures: List[str] = []
    for idx, candidate in enumerate(candidates[:max_attempts], start=1):
        ok, detail = checker(candidate, check_url, timeout)
        if ok:
            logger.info(
                f"🌐 Обрано проксі [{idx}/{max_attempts}]: {candidate.display} "
                f"({detail}, із {len(entries)} активних)"
            )
            if persist_last:
                write_last_proxy(last_proxy_file, candidate.display)
            return candidate, failures
        safe_detail = scrub_credentials(detail, [candidate])
        logger.warning(f"⚠️ Проксі [{idx}/{max_attempts}] {candidate.display} не працює ({safe_detail})")
        failures.append(f"{candidate.display}: {safe_detail}")

    return None, failures


def _legacy_env_proxy() -> Tuple[Optional[str], Optional[str], List[str]]:
    host = getattr(settings, "PROXY_HOST", "")
    port = getattr(settings, "PROXY_PORT", "")
    if not (host and port):
        return None, None, []
    user = getattr(settings, "PROXY_USER", "")
    password = getattr(settings, "PROXY_PASS", "")
    display = f"http://{host}:{port}"
    if user or password:
        url = f"http://{quote(user, safe='')}:{quote(password, safe='')}@{host}:{port}"
    else:
        url = display
    return url, display, []


def resolve_run_proxy(
    persist_last: bool = True,
    check_fn: Optional[Callable[[ProxyEntry, Optional[str], Optional[float]], Tuple[bool, str]]] = None,
) -> Tuple[Optional[str], Optional[str], List[str]]:
    """
    Resolves the proxy URL for the current monitor run.

    - If PROXY_LIST_FILE exists: validates strictly (raises ProxyConfigError on syntax errors).
      - 0 active proxies -> falls back to legacy PROXY_HOST/PROXY_PORT (or direct).
      - >=1 active proxies -> rotates randomly with health-check; if all fail -> direct (None, None, failures).
    - Otherwise -> falls back to legacy PROXY_HOST/PROXY_PORT (or direct).
    """
    proxy_file = getattr(settings, "PROXY_LIST_FILE", "proxies.txt")
    if proxy_file and os.path.exists(proxy_file):
        entries = load_proxy_file(
            proxy_file,
            default_user=getattr(settings, "PROXY_USER", ""),
            default_pass=getattr(settings, "PROXY_PASS", ""),
        )
        if not entries:
            logger.info(f"ℹ️ У {proxy_file} немає активних проксі (усі закоментовані або файл порожній).")
            return _legacy_env_proxy()

        chosen, failures = select_working_proxy(
            entries,
            last_proxy_file=getattr(settings, "PROXY_LAST_FILE", "last_proxy.txt"),
            max_retries=getattr(settings, "PROXY_MAX_RETRIES", 3),
            check_url=getattr(settings, "PROXY_CHECK_URL", "https://www.nkon.nl/robots.txt"),
            timeout=getattr(settings, "PROXY_CHECK_TIMEOUT", 8.0),
            persist_last=persist_last,
            check_fn=check_fn,
        )
        if chosen is not None:
            return chosen.url, chosen.display, failures
        return None, None, failures

    return _legacy_env_proxy()
