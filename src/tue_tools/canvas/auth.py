"""Canvas SSO login via shared Entra driver, CDP cookie extraction, and caching."""

from __future__ import annotations

import contextlib
import json
import os
import sys
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

from tue_tools.auth import default_config_dir, entra_login, write_secret

CANVAS_BASE = "https://canvas.tue.nl"
SESSION_COOKIE_NAMES = ("canvas_session", "_legacy_normandy_session", "log_session_id")


def default_cookie_cache() -> Path:
    """Return the path where Canvas cookies are cached (mode 0600)."""
    env = os.environ.get("TUE_CANVAS_COOKIES")
    if env:
        return Path(env).expanduser()
    return default_config_dir() / "canvas-cookies.json"


def filter_domain_cookies(cookies: list[dict[str, Any]], domain_suffix: str = "tue.nl") -> list[dict[str, Any]]:
    """Filter CDP/Playwright cookies to those matching domain_suffix."""
    out: list[dict[str, Any]] = []
    for c in cookies:
        dom = str(c.get("domain") or "").lstrip(".").lower()
        if dom == domain_suffix or dom.endswith("." + domain_suffix):
            out.append(c)
    return out


def build_cookie_header(cookies: list[dict[str, Any]]) -> str:
    """Serialize cookies into an HTTP Cookie header value."""
    return "; ".join(f"{c['name']}={c['value']}" for c in cookies if c.get("name") and c.get("value") is not None)


def validate_cookie_header(cookie_header: str, base_url: str = CANVAS_BASE, timeout: int = 15) -> dict[str, Any] | None:
    """Return the /api/v1/users/self payload if cookie_header is valid, else None."""
    if not cookie_header:
        return None
    req = urllib.request.Request(
        f"{base_url.rstrip('/')}/api/v1/users/self",
        headers={"Cookie": cookie_header, "Accept": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            if r.status == 200:
                return json.loads(r.read().decode("utf-8"))
            return None
    except (urllib.error.HTTPError, urllib.error.URLError, TimeoutError, ValueError, OSError):
        return None


def extract_cdp_cookies(page: Any, context: Any, domain_suffix: str = "tue.nl") -> list[dict[str, Any]]:
    """Extract cookies via CDP Network.getAllCookies (Obscura-friendly), falling back to context.cookies()."""
    cookies: list[dict[str, Any]] | None = None
    try:
        cdp = context.new_cdp_session(page)
        try:
            res = cdp.send("Network.getAllCookies")
            cookies = list(res.get("cookies") or [])
        finally:
            with contextlib.suppress(Exception):
                cdp.detach()
    except Exception:  # noqa: BLE001 - fall back to Playwright context.cookies()
        cookies = None

    if cookies is None:
        cookies = list(context.cookies())
    return filter_domain_cookies(cookies, domain_suffix)


def is_canvas_session_ready(view: dict[str, Any], cookies: list[dict[str, Any]]) -> bool:
    """Return True if view is on canvas.tue.nl (past /login) with a Canvas session cookie."""
    host = str(view.get("host") or "").lower()
    path = str(view.get("path") or "")
    if host != "canvas.tue.nl" or path.startswith("/login"):
        return False
    names = {c.get("name") for c in cookies if str(c.get("domain") or "").lstrip(".").lower().endswith("tue.nl")}
    return any(n in names for n in SESSION_COOKIE_NAMES)


def _load_cached_cookies(cache_path: Path) -> list[dict[str, Any]] | None:
    if not cache_path.exists():
        return None
    try:
        data = json.loads(cache_path.read_text(encoding="utf-8"))
        if isinstance(data, dict) and isinstance(data.get("cookies"), list):
            return list(data["cookies"])
        if isinstance(data, list):
            return list(data)
    except (OSError, ValueError):
        return None
    return None


def _save_cached_cookies(cache_path: Path, cookies: list[dict[str, Any]]) -> None:
    payload = json.dumps({"cookies": cookies}, indent=1)
    write_secret(cache_path, payload)


def cookies_from_cdp_url(cdp_url: str, domain_suffix: str = "tue.nl") -> list[dict[str, Any]]:
    """Read tue.nl cookies from an already-running browser exposed over CDP."""
    from playwright.sync_api import sync_playwright

    with sync_playwright() as p:
        browser = p.chromium.connect_over_cdp(cdp_url)
        ctx = browser.contexts[0] if browser.contexts else browser.new_context()
        target_page = next((pg for pg in ctx.pages if "tue.nl" in (pg.url or "")), None)
        if target_page is None and ctx.pages:
            target_page = ctx.pages[0]
        if target_page is None:
            raise SystemExit(f"no open page found on CDP endpoint {cdp_url}")
        cookies = extract_cdp_cookies(target_page, ctx, domain_suffix)
    if not cookies:
        raise SystemExit(f"no {domain_suffix} cookies — log into Canvas in that browser first")
    return cookies


# Extra JS check for SURFconext / Canvas TU/e login chooser pages if encountered.
_CANVAS_IDP_JS = r"""() => {
  const host = location.host.toLowerCase();
  if (host.includes('surfconext')) {
    const items = [...document.querySelectorAll('a, button, li, [role=option], [data-entityid]')];
    const match = items.find(el => {
      const t = (el.innerText || el.getAttribute('data-entityid') || '').toLowerCase();
      return t.includes('eindhoven university of technology') || t.includes('tue.nl') || /\btu\/e\b/.test(t);
    });
    if (match) {
      if (!match.id) match.id = 'tue-tools-idp';
      return { kind: 'click', sel: '#' + match.id };
    }
    const search = document.querySelector('input[type=search], input[name=q], input#search');
    if (search) {
      if (!search.id) search.id = 'tue-tools-idp-search';
      return { kind: 'search', sel: '#' + search.id };
    }
  }
  return null;
}"""


def headless_canvas_cookies(
    *,
    base_url: str = CANVAS_BASE,
    browser: str = "auto",
    obscura_bin: str | None = None,
    creds_path: Path | str | None = None,
    timeout: int | None = None,
    debug: bool = False,
) -> list[dict[str, Any]]:
    """Log into Canvas via TU/e Entra ID + TOTP and return filtered tue.nl cookies."""
    use_debug = bool(debug or os.environ.get("TUE_AUTH_DEBUG") or os.environ.get("TUE_VPN_DEBUG"))
    last_validate_ts = [0.0]

    def extra_step(page: Any, view: dict[str, Any], once: Any, click: Any, fill: Any) -> bool:
        host = str(view.get("host") or "").lower()
        if "surfconext" not in host:
            return False
        action = page.evaluate(_CANVAS_IDP_JS)
        if not action:
            return False
        if action.get("kind") == "click":
            once("surfconext-tue", lambda: click(action["sel"]))
            return True
        if action.get("kind") == "search":
            once("surfconext-search", lambda: fill(action["sel"], "Eindhoven"))
            return True
        return False

    def is_done(page: Any, ctx: Any, view: dict[str, Any]) -> list[dict[str, Any]] | None:
        host = str(view.get("host") or "").lower()
        path = str(view.get("path") or "")
        if not host:
            try:
                loc = page.evaluate("() => ({ host: location.host, path: location.pathname })")
                host = str(loc.get("host") or "").lower()
                path = str(loc.get("path") or "")
            except Exception:  # noqa: BLE001 - navigation may interrupt page.evaluate
                return None
        if host != "canvas.tue.nl" or path.startswith("/login"):
            return None

        cookies = extract_cdp_cookies(page, ctx, "tue.nl")
        if not is_canvas_session_ready({"host": host, "path": path}, cookies):
            return None

        import time as _time

        now = _time.monotonic()
        if now - last_validate_ts[0] < 2.0:
            return None
        last_validate_ts[0] = now

        hdr = build_cookie_header(cookies)
        user = validate_cookie_header(hdr, base_url=base_url)
        if user:
            if use_debug:
                name = user.get("name") or user.get("short_name") or user.get("id")
                print(f"  canvas auth ok: {name} ({len(cookies)} cookies)", file=sys.stderr)
            return cookies
        return None

    return list(
        entra_login(
            base_url.rstrip("/") + "/",
            is_done,
            extra_step=extra_step,
            creds_path=creds_path,
            browser=browser,
            obscura_bin=obscura_bin,
            timeout=timeout,
            debug=debug,
        )
    )


def get_canvas_cookie_header(
    *,
    force_login: bool = False,
    browser: str = "auto",
    obscura_bin: str | None = None,
    creds_path: Path | str | None = None,
    cookie_cache: Path | str | None = None,
    cdp_url: str | None = None,
    base_url: str = CANVAS_BASE,
    timeout: int | None = None,
    debug: bool = False,
) -> str:
    """Return a validated Canvas Cookie header from CDP, cache, or fresh SSO login."""
    if cdp_url:
        cookies = cookies_from_cdp_url(cdp_url, "tue.nl")
        return build_cookie_header(cookies)

    cache_path = Path(cookie_cache).expanduser() if cookie_cache is not None else default_cookie_cache()
    if not force_login:
        cached = _load_cached_cookies(cache_path)
        if cached:
            hdr = build_cookie_header(cached)
            if validate_cookie_header(hdr, base_url=base_url):
                if debug:
                    print(f"  reused cached Canvas cookies from {cache_path}", file=sys.stderr)
                return hdr

    cookies = headless_canvas_cookies(
        base_url=base_url,
        browser=browser,
        obscura_bin=obscura_bin,
        creds_path=creds_path,
        timeout=timeout,
        debug=debug,
    )
    hdr = build_cookie_header(cookies)
    if not validate_cookie_header(hdr, base_url=base_url):
        raise SystemExit("Canvas login finished but /api/v1/users/self validation failed")
    _save_cached_cookies(cache_path, cookies)
    return hdr
