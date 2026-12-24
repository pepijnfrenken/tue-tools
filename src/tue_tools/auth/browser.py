"""Browser engine resolution and lifecycle for Obscura CDP and Playwright Chromium."""

from __future__ import annotations

import contextlib
import os
import shutil
import socket
import subprocess
import time
import urllib.request
from pathlib import Path
from typing import Iterator

VALID_BROWSERS = ("auto", "obscura", "chromium")
DEFAULT_OBSCURA_BUILD = Path("~/src/obscura/target/release/obscura").expanduser()


def _is_executable(path: Path | str | None) -> str | None:
    if not path:
        return None
    p = Path(path).expanduser()
    if p.is_file() and os.access(p, os.X_OK):
        return str(p)
    return None


def _find_obscura(obscura_bin: str | None = None) -> str | None:
    candidates = [
        obscura_bin,
        os.environ.get("OBSCURA"),
        str(DEFAULT_OBSCURA_BUILD),
        shutil.which("obscura"),
    ]
    for candidate in candidates:
        found = _is_executable(candidate)
        if found:
            return found
    return None


def resolve_browser(choice: str = "auto", obscura_bin: str | None = None) -> tuple[str, str | None]:
    """Return (engine, binary_path) where engine is 'obscura' or 'chromium'."""
    mode = (choice or "auto").lower()
    if mode not in VALID_BROWSERS:
        raise ValueError(f"unsupported browser choice {choice!r}; expected one of {VALID_BROWSERS}")
    if mode == "chromium":
        return ("chromium", None)

    found = _find_obscura(obscura_bin)
    if found:
        return ("obscura", found)
    if mode == "obscura":
        raise RuntimeError(
            "Obscura binary not found or not executable; set OBSCURA=/path/to/obscura "
            "or use --browser auto/chromium"
        )
    return ("chromium", None)


def _pick_ephemeral_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _wait_for_cdp(port: int, timeout: float = 10.0) -> None:
    deadline = time.time() + timeout
    url = f"http://127.0.0.1:{port}/json/version"
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(url, timeout=1):
                return
        except OSError:
            time.sleep(0.2)
    raise RuntimeError(f"Obscura CDP endpoint did not start at {url} within {timeout:.0f}s")


@contextlib.contextmanager
def open_browser(
    browser: str = "auto",
    obscura_bin: str | None = None,
) -> Iterator[tuple[object, object, object, str]]:
    """Open a Playwright browser session backed by Obscura CDP or headless Chromium.

    Yields (browser_obj, context, page, engine_name).
    """
    from playwright.sync_api import sync_playwright

    engine, bin_path = resolve_browser(browser, obscura_bin)
    srv: subprocess.Popen[bytes] | None = None
    if engine == "obscura":
        assert bin_path is not None
        port = _pick_ephemeral_port()
        srv = subprocess.Popen(
            [bin_path, "serve", "--port", str(port)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        try:
            _wait_for_cdp(port)
        except Exception:
            srv.terminate()
            srv.wait()
            raise

    try:
        with sync_playwright() as p:
            if engine == "obscura":
                browser_obj = p.chromium.connect_over_cdp(f"http://127.0.0.1:{port}")
                ctx = browser_obj.contexts[0] if browser_obj.contexts else browser_obj.new_context()
                page = ctx.new_page()
            else:
                browser_obj = p.chromium.launch(headless=True)
                ctx = browser_obj.new_context()
                page = ctx.new_page()
            try:
                yield (browser_obj, ctx, page, engine)
            finally:
                if engine == "chromium":
                    try:
                        browser_obj.close()
                    except Exception:
                        pass
    finally:
        if srv is not None:
            srv.terminate()
            srv.wait()
