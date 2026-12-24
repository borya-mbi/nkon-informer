#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Diagnostic script for nkon-informer.
Checks local Chrome/Python versions, recent log errors, and what NKON returns
over requests, curl_cffi, and system curl from this host/IP.
"""

import os
import shutil
import subprocess
import sys

from bs4 import BeautifulSoup

import settings
from proxy_manager import ProxyConfigError, load_proxy_file, resolve_run_proxy


def _run_cmd(cmd):
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", timeout=20, errors="replace")
        return proc.returncode, (proc.stdout or "").strip(), (proc.stderr or "").strip()
    except Exception as exc:
        return -1, "", str(exc)


def _inspect_html(label: str, status: int, html: str):
    soup = BeautifulSoup(html or "", "html.parser")
    items = soup.find_all("li", class_="product-item")
    btn_samples = []
    for item in items[:5]:
        for btn in item.find_all("button"):
            txt = " ".join(btn.get_text(" ", strip=True).split())
            cls = " ".join(btn.get("class", []))
            if txt or cls:
                btn_samples.append(f"[{cls}] {txt[:50]}")
    title = soup.title.get_text(strip=True) if soup.title else "(no title)"
    print(f"[{label}] HTTP={status}, len={len(html)}, items={len(items)}, title={title!r}")
    for sample in btn_samples[:6]:
        print(f"   button: {sample}")


def main():
    print("=== NKON Diagnostic ===")
    print(f"Python: {sys.version.split()[0]}")
    print(f"NKON_URL: {settings.NKON_URL}")
    print(f"PROXY (env) configured: {bool(settings.PROXY_HOST and settings.PROXY_PORT)} (auth={bool(settings.PROXY_USER)})")
    proxy_file = getattr(settings, "PROXY_LIST_FILE", "proxies.txt")
    if proxy_file and os.path.exists(proxy_file):
        try:
            entries = load_proxy_file(proxy_file)
            print(f"PROXY_LIST_FILE ({proxy_file}): {len(entries)} active proxies (syntax OK)")
        except ProxyConfigError as cfg_err:
            print(f"PROXY_LIST_FILE ({proxy_file}): SYNTAX ERROR ({len(cfg_err.errors)}):")
            for err_line in cfg_err.errors[:10]:
                print(f"  - {err_line}")
            sys.exit(2)
    else:
        print(f"PROXY_LIST_FILE ({proxy_file}): not found (using env proxy / direct)")

    for chrome_bin in ("google-chrome", "chromium", "chromium-browser"):
        path = shutil.which(chrome_bin)
        if path:
            rc, out, _ = _run_cmd([path, "--version"])
            print(f"Chrome ({chrome_bin}): {out if rc == 0 else 'error'}")
            break
    else:
        print("Chrome: not found in PATH")

    log_path = "nkon_monitor.log"
    if os.path.exists(log_path):
        with open(log_path, "r", encoding="utf-8", errors="replace") as f:
            lines = f.readlines()
        err_lines = [l.rstrip() for l in lines if any(k in l for k in ("ERROR", "CRITICAL", "Знайдено", "отримано через", "Запуск перервано"))]
        print(f"\nLast relevant log lines ({min(12, len(err_lines))}):")
        for line in err_lines[-12:]:
            print(f"  {line}")
    else:
        print("\nnkon_monitor.log: not found")

    url = settings.NKON_URL
    proxy, proxy_display, proxy_failures = resolve_run_proxy(persist_last=False)
    if proxy_display:
        print(f"Active proxy for probes: {proxy_display}")
    elif proxy_failures:
        print(f"Active proxy for probes: direct fallback (failed: {len(proxy_failures)})")
    else:
        print("Active proxy for probes: direct (no proxy)")
    proxies = {"http": proxy, "https": proxy} if proxy else None

    print("\n--- Transport probes ---")
    # 1. requests
    try:
        import requests
        r = requests.get(url, timeout=20, proxies=proxies)
        _inspect_html("requests", r.status_code, r.text)
    except Exception as exc:
        print(f"[requests] ERROR: {exc}")

    # 2. curl_cffi
    try:
        from curl_cffi import requests as cffi_requests
        s = cffi_requests.Session(impersonate="chrome")
        if proxies:
            s.proxies = proxies
        r = s.get(url, timeout=20, headers={"Accept-Language": "uk-UA,uk;q=0.9,en;q=0.8"})
        _inspect_html("curl_cffi", r.status_code, r.text)
    except ImportError:
        print("[curl_cffi] not installed (pip install curl_cffi)")
    except Exception as exc:
        print(f"[curl_cffi] ERROR: {exc}")

    # 3. system curl
    curl_bin = shutil.which("curl")
    if curl_bin:
        marker = "__CODE__"
        cmd = [curl_bin, "-sS", "-L", "--max-time", "20", "-w", f"\n{marker}:%{{http_code}}", url]
        if proxy:
            cmd.extend(["-x", proxy])
        rc, out, err = _run_cmd(cmd)
        if rc == 0 and f"\n{marker}:" in out:
            html, code = out.rsplit(f"\n{marker}:", 1)
            _inspect_html("curl", int(code.strip() or 0), html)
        else:
            print(f"[curl] ERROR rc={rc}: {err or out[:200]}")
    else:
        print("[curl] not found in PATH")


if __name__ == "__main__":
    main()
