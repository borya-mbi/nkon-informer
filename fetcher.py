#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
HTTP-first transport layer for NKON Monitor.

Chain order is configurable via NKON_TRANSPORT_CHAIN (comma-separated):
default: curl_cffi,curl,selenium
"""

import logging
import os
import random
import shutil
import subprocess
import time
from dataclasses import dataclass
from typing import Callable, List, Optional

import settings

logger = logging.getLogger(__name__)

_UNSET = object()

STRICT_BLOCK_MARKERS = (
    "cf-browser-verification",
    "<title>just a moment",
)

SOFT_BLOCK_MARKERS = (
    "__cf_chl_",
    "challenge-platform",
    "just a moment...",
    "checking your browser",
    "request blocked",
    "access denied",
    "captcha",
    "recaptcha",
    "hcaptcha",
    "turnstile",
)


class FetchError(RuntimeError):
    """Raised when all configured transport routes fail."""


@dataclass
class Page:
    url: str
    status: int
    html: str
    via: str


def _proxy_url() -> Optional[str]:
    host = settings.PROXY_HOST
    port = settings.PROXY_PORT
    if not (host and port):
        return None
    if settings.PROXY_USER and settings.PROXY_PASS:
        return f"http://{settings.PROXY_USER}:{settings.PROXY_PASS}@{host}:{port}"
    return f"http://{host}:{port}"


def looks_blocked(html: str) -> Optional[str]:
    if not html:
        return "empty response"
    lower = html.lower()
    # Real NKON/Magento pages are large (>25KB) and may embed passive Cloudflare scripts (/cdn-cgi/challenge-platform/...)
    if len(html) > 25000 and ("page-wrapper" in lower or "product-item" in lower):
        return None
    for marker in STRICT_BLOCK_MARKERS:
        if marker in lower:
            return marker
    if len(html) > 25000:
        return None
    for marker in SOFT_BLOCK_MARKERS:
        if marker in lower:
            return marker
    return None


class RateLimiter:
    """Enforces a minimum delay with jitter before each request."""

    def __init__(self, base_delay: float = 2.0, jitter: float = 0.5):
        self.base_delay = max(0.0, float(base_delay))
        self.jitter = max(0.0, float(jitter))
        self._last_ts = 0.0

    def wait(self) -> None:
        if self._last_ts == 0.0:
            self._last_ts = time.monotonic()
            return
        target = self.base_delay + random.uniform(-self.jitter * 0.4, self.jitter)
        target = max(0.0, target)
        elapsed = time.monotonic() - self._last_ts
        if elapsed < target:
            time.sleep(target - elapsed)
        self._last_ts = time.monotonic()


class CurlCffiRoute:
    """Primary route: curl_cffi with Chrome TLS/JA3/HTTP2 impersonation."""

    name = "curl_cffi"

    def __init__(self, impersonate: str = "chrome", timeout: float = 30.0, proxy=_UNSET):
        from curl_cffi import requests as cffi_requests

        self.session = cffi_requests.Session(impersonate=impersonate)
        resolved_proxy = _proxy_url() if proxy is _UNSET else proxy
        self.proxy = resolved_proxy
        if resolved_proxy:
            self.session.proxies = {"http": resolved_proxy, "https": resolved_proxy}
        self.timeout = timeout

    def get(self, url: str) -> Page:
        # Do NOT override User-Agent: curl_cffi sets one matching the impersonated TLS profile.
        resp = self.session.get(
            url,
            timeout=self.timeout,
            headers={"Accept-Language": "uk-UA,uk;q=0.9,en;q=0.8"},
        )
        return Page(url=url, status=resp.status_code, html=resp.text, via=self.name)


class SystemCurlRoute:
    """Fallback route: system curl with its native TLS/UA fingerprint."""

    name = "curl"

    def __init__(self, timeout: float = 30.0, proxy=_UNSET):
        self.curl_bin = shutil.which("curl")
        if not self.curl_bin:
            raise RuntimeError("curl binary not found in PATH")
        self.timeout = int(timeout)
        self.proxy = _proxy_url() if proxy is _UNSET else proxy

    def get(self, url: str) -> Page:
        marker = "__NKON_HTTP_CODE__"
        cmd = [
            self.curl_bin,
            "-sS",
            "-L",
            "--compressed",
            "--max-time",
            str(self.timeout),
            "-H",
            "Accept-Language: uk-UA,uk;q=0.9,en;q=0.8",
            "-w",
            f"\n{marker}:%{{http_code}}",
            url,
        ]
        env = None
        proxy = self.proxy
        if proxy:
            # Через змінні середовища, а не -x: так пароль не видно в `ps` і в логах помилок.
            env = dict(os.environ, https_proxy=proxy, http_proxy=proxy)
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=env,
            timeout=self.timeout + 10,
        )
        if proc.returncode != 0:
            err = (proc.stderr or "").strip().splitlines()
            msg = err[0] if err else f"curl exited with {proc.returncode}"
            try:
                from proxy_manager import scrub_credentials
                msg = scrub_credentials(msg)
            except Exception:
                pass
            raise RuntimeError(msg)
        output = proc.stdout or ""
        status = 200
        html = output
        if f"\n{marker}:" in output:
            html, code_str = output.rsplit(f"\n{marker}:", 1)
            try:
                status = int(code_str.strip())
            except ValueError:
                status = 0
        return Page(url=url, status=status, html=html, via=self.name)


class SeleniumRoute:
    """Last-resort route: lazily launches Selenium Chrome."""

    name = "selenium"

    def __init__(self, driver_factory: Callable, wait_class: Optional[str] = None, wait_timeout: int = 15):
        self.driver_factory = driver_factory
        self.wait_class = wait_class
        self.wait_timeout = wait_timeout

    def get(self, url: str, wait_class: Optional[str] = None) -> Page:
        from selenium.webdriver.common.by import By
        from selenium.webdriver.support.ui import WebDriverWait
        from selenium.webdriver.support import expected_conditions as EC

        driver = self.driver_factory()
        driver.get(url)
        time.sleep(random.uniform(2.0, 4.0))
        effective_wait = wait_class if wait_class is not None else self.wait_class
        if effective_wait:
            try:
                WebDriverWait(driver, self.wait_timeout).until(
                    EC.presence_of_element_located((By.CLASS_NAME, effective_wait))
                )
            except Exception:
                pass
        return Page(url=url, status=200, html=driver.page_source or "", via=self.name)


class ChainedFetcher:
    """Tries configured transport routes in order with retries and body validation."""

    def __init__(
        self,
        routes: List,
        limiter: Optional[RateLimiter] = None,
        retries: int = 2,
        backoff_s: float = 1.5,
        proxy: Optional[str] = None,
    ):
        self.routes = routes
        self.limiter = limiter or RateLimiter(base_delay=settings.DETAIL_FETCH_DELAY)
        self.retries = max(1, int(retries))
        self.backoff_s = max(0.1, float(backoff_s))
        self.proxy = proxy

    def get(
        self,
        url: str,
        validate: Optional[Callable[[str], Optional[str]]] = None,
        wait_class: Optional[str] = None,
    ) -> Page:
        if not self.routes:
            raise FetchError("no transport routes configured")

        failures: List[str] = []
        for route in self.routes:
            for attempt in range(1, self.retries + 1):
                self.limiter.wait()
                try:
                    if isinstance(route, SeleniumRoute):
                        page = route.get(url, wait_class=wait_class)
                    else:
                        page = route.get(url)
                except Exception as exc:
                    msg = str(exc).splitlines()[0] if str(exc) else type(exc).__name__
                    failures.append(f"{route.name}#{attempt}: {msg}")
                    if attempt < self.retries:
                        time.sleep(self.backoff_s * attempt)
                    continue

                if page.status in (401, 403, 407, 429) or page.status >= 500 or page.status == 0:
                    failures.append(f"{route.name}#{attempt}: HTTP {page.status}")
                    if page.status in (429, 503) and attempt < self.retries:
                        time.sleep(self.backoff_s * (2 ** attempt))
                        continue
                    break

                marker = looks_blocked(page.html)
                if marker:
                    failures.append(f"{route.name}#{attempt}: blocked ({marker})")
                    break

                if validate:
                    reason = validate(page.html)
                    if reason:
                        failures.append(f"{route.name}#{attempt}: {reason}")
                        break

                return page

        raise FetchError("all routes failed: " + "; ".join(failures))


def build_fetcher(
    driver_factory: Optional[Callable] = None,
    wait_class: Optional[str] = None,
    proxy=_UNSET,
) -> ChainedFetcher:
    raw_chain = getattr(settings, "NKON_TRANSPORT_CHAIN", None) or os.getenv("NKON_TRANSPORT_CHAIN", "curl_cffi,curl,selenium")
    names = [n.strip().lower() for n in raw_chain.split(",") if n.strip()]
    resolved_proxy = _proxy_url() if proxy is _UNSET else proxy

    routes = []
    for name in names:
        try:
            if name == "curl_cffi":
                routes.append(CurlCffiRoute(proxy=resolved_proxy))
            elif name == "curl":
                routes.append(SystemCurlRoute(proxy=resolved_proxy))
            elif name == "selenium" and driver_factory is not None:
                routes.append(SeleniumRoute(driver_factory, wait_class=wait_class))
        except Exception as exc:
            logger.warning(f"⚠️ Маршрут '{name}' недоступний: {exc}")

    return ChainedFetcher(
        routes=routes,
        limiter=RateLimiter(base_delay=settings.DETAIL_FETCH_DELAY),
        retries=2,
        backoff_s=1.5,
        proxy=resolved_proxy,
    )
