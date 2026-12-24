"""Get a fresh TU/e eduVPN WireGuard config (for wireproxy) via shared Entra auth."""

from __future__ import annotations

import base64
import hashlib
import ipaddress
import json
import os
import secrets
import subprocess
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

from tue_tools.auth import entra_login, write_secret

BASE = "https://tue.eduvpn.nl/portal"
CLIENT_ID = "org.eduvpn.app.linux"
REDIRECT = "http://127.0.0.1:8000/callback"


def _vpn_dir() -> Path:
    return Path(os.environ.get("TUE_VPN_DIR", "~/.config/tue-vpn")).expanduser()


def _post(url: str, data: dict[str, str], headers: dict[str, str] | None = None) -> tuple[str, Any]:
    req = urllib.request.Request(url, urllib.parse.urlencode(data).encode(), headers or {})
    with urllib.request.urlopen(req, timeout=30) as r:
        return r.read().decode(), r.headers


def pkce_pair() -> tuple[str, str]:
    """Generate an RFC 7636 S256 (code_verifier, code_challenge) pair."""
    verifier = secrets.token_urlsafe(64)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    return verifier, challenge


def is_ip(value: str) -> bool:
    """Return True if value parses as an IPv4 or IPv6 address."""
    try:
        ipaddress.ip_address(value)
        return True
    except ValueError:
        return False


def filter_dns_ips(conf: str) -> str:
    """Keep only IP addresses in DNS lines (wireproxy rejects search domains like tue.nl)."""
    out_lines: list[str] = []
    for line in conf.splitlines():
        if line.startswith("DNS"):
            _, _, rhs = line.partition("=")
            ips = [d for d in (x.strip() for x in rhs.split(",")) if is_ip(d)]
            out_lines.append("DNS = " + ",".join(ips))
        else:
            out_lines.append(line)
    return "\n".join(out_lines)


def write_wireproxy_config(
    out_path: Path,
    conf: str,
    private_key: str,
    profile: str,
    expires: str | None,
    socks_addr: str,
) -> None:
    """Inject PrivateKey, strip non-IP DNS entries, back up previous config, and write atomically."""
    merged = conf.replace("[Interface]", f"[Interface]\nPrivateKey = {private_key}", 1)
    merged = filter_dns_ips(merged)
    header = f"# Written by tue-tools ({BASE})\n# Profile: {profile}\n# Expires: {expires}\n\n"
    if out_path.exists():
        os.replace(out_path, out_path.with_name(out_path.name + ".prev"))
    write_secret(out_path, header + merged.rstrip() + f"\n\n[Socks5]\nBindAddress = {socks_addr}\n")


def headless_code(
    url: str,
    *,
    browser: str = "auto",
    obscura_bin: str | None = None,
    creds_path: Path | str | None = None,
    timeout: int | None = None,
    debug: bool = False,
) -> str:
    """Drive the Entra ID SAML login + eduVPN approval and return the OAuth callback URL."""
    hit: list[str] = []

    def on_page_setup(page: Any, _ctx: Any) -> None:
        page.on("request", lambda r: r.url.startswith(REDIRECT) and hit.append(r.url))
        page.on("framenavigated", lambda f: f.url.startswith(REDIRECT) and hit.append(f.url))

    def extra_step(_page: Any, view: dict[str, Any], once: Any, click: Any, _fill: Any) -> bool:
        if "eduvpn" in str(view.get("host") or "") and view.get("approve"):
            once("approve", lambda: click(view["approve"]))
            return True
        return False

    def is_done(_page: Any, _ctx: Any, _view: dict[str, Any]) -> str | None:
        return hit[0] if hit else None

    return str(
        entra_login(
            url,
            is_done,
            extra_step=extra_step,
            on_page_setup=on_page_setup,
            creds_path=creds_path,
            browser=browser,
            obscura_bin=obscura_bin,
            timeout=timeout,
            debug=debug,
        )
    )


def _login(
    token_path: Path,
    *,
    browser: str = "auto",
    obscura_bin: str | None = None,
    creds_path: Path | str | None = None,
    timeout: int | None = None,
    debug: bool = False,
) -> str:
    verifier, challenge = pkce_pair()
    state = secrets.token_urlsafe(16)
    url = BASE + "/oauth/authorize?" + urllib.parse.urlencode(
        {
            "client_id": CLIENT_ID,
            "redirect_uri": REDIRECT,
            "response_type": "code",
            "scope": "config",
            "state": state,
            "code_challenge_method": "S256",
            "code_challenge": challenge,
        }
    )
    callback = headless_code(
        url,
        browser=browser,
        obscura_bin=obscura_bin,
        creds_path=creds_path,
        timeout=timeout,
        debug=debug,
    )
    q = urllib.parse.parse_qs(urllib.parse.urlparse(callback).query)
    if q.get("state", [None])[0] != state:
        raise SystemExit("OAuth state mismatch")
    body, _ = _post(
        BASE + "/oauth/token",
        {
            "grant_type": "authorization_code",
            "code": q["code"][0],
            "redirect_uri": REDIRECT,
            "client_id": CLIENT_ID,
            "code_verifier": verifier,
        },
    )
    tok = json.loads(body)
    write_secret(token_path, body)
    return str(tok["access_token"])


def _refreshed_token(token_path: Path) -> str:
    tok = json.loads(token_path.read_text(encoding="utf-8"))
    body, _ = _post(
        BASE + "/oauth/token",
        {
            "grant_type": "refresh_token",
            "refresh_token": tok["refresh_token"],
            "client_id": CLIENT_ID,
        },
    )
    write_secret(token_path, body)  # refresh tokens rotate
    return str(json.loads(body)["access_token"])


def run_vpn(
    *,
    force_login: bool = False,
    browser: str = "auto",
    obscura_bin: str | None = None,
    creds_path: Path | str | None = None,
    vpn_dir: Path | str | None = None,
    out_path: Path | str | None = None,
    socks_addr: str | None = None,
    service: str | None = None,
    no_restart: bool = False,
    profile: str | None = None,
    timeout: int | None = None,
    debug: bool = False,
) -> Path:
    """Refresh or fetch a TU/e eduVPN WireGuard config for wireproxy."""
    state_dir = Path(vpn_dir).expanduser() if vpn_dir is not None else _vpn_dir()
    state_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    token_path = state_dir / "token.json"
    key_path = state_dir / "wg.key"
    target_out = Path(
        out_path if out_path is not None else os.environ.get("TUE_VPN_OUT", "~/.config/tue-vpn/wireproxy.conf")
    ).expanduser()
    target_socks = socks_addr if socks_addr is not None else os.environ.get("TUE_VPN_SOCKS", "127.0.0.1:25344")
    target_service = "" if no_restart else (
        service if service is not None else os.environ.get("TUE_VPN_SERVICE", "wireproxy-tue")
    )
    target_profile = profile if profile is not None else os.environ.get("TUE_VPN_PROFILE", "student-split")

    access_token: str | None = None
    if not force_login and token_path.exists():
        try:
            access_token = _refreshed_token(token_path)
            print("refresh token ok")
        except (urllib.error.HTTPError, KeyError, ValueError):
            print("refresh token expired, logging in")
    if not access_token:
        access_token = _login(
            token_path,
            browser=browser,
            obscura_bin=obscura_bin,
            creds_path=creds_path,
            timeout=timeout,
            debug=debug,
        )
        print("headless login ok")

    auth = {"Authorization": "Bearer " + access_token}
    if not target_profile:
        req = urllib.request.Request(BASE + "/api/v3/info", headers=auth)
        with urllib.request.urlopen(req, timeout=30) as r:
            target_profile = str(json.load(r)["info"]["profile_list"][0]["profile_id"])

    if not key_path.exists():
        write_secret(key_path, subprocess.check_output(["wg", "genkey"], text=True))
    priv = key_path.read_text(encoding="utf-8").strip()
    pub = subprocess.check_output(["wg", "pubkey"], input=priv, text=True).strip()

    conf, hdr = _post(
        BASE + "/api/v3/connect",
        {"profile_id": target_profile, "public_key": pub, "prefer_tcp": "no"},
        {**auth, "Accept": "application/x-wireguard-profile"},
    )
    expires = hdr.get("Expires")
    write_wireproxy_config(target_out, conf, priv, target_profile, expires, target_socks)
    print(f"wrote {target_out}  profile={target_profile}  expires={expires}")

    if target_service:
        subprocess.run(["systemctl", "--user", "restart", target_service], check=True)
        print(f"restarted {target_service}")
    return target_out
