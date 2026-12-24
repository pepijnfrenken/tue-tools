"""Credential loading, atomic secret storage, and RFC 6238 TOTP generation."""

from __future__ import annotations

import base64
import hashlib
import hmac
import os
import struct
import time
import urllib.parse
from pathlib import Path


def default_config_dir() -> Path:
    """Return the default configuration directory for tue-tools."""
    return Path(os.environ.get("TUE_TOOLS_DIR", "~/.config/tue-tools")).expanduser()


def find_creds_path(explicit: Path | str | None = None) -> Path:
    """Locate the credentials file, checking tue-tools then legacy tue-vpn."""
    if explicit is not None:
        return Path(explicit).expanduser()
    env_creds = os.environ.get("TUE_CREDS")
    if env_creds:
        return Path(env_creds).expanduser()

    primary = default_config_dir() / "creds"
    if primary.exists():
        return primary

    legacy_dir = Path(os.environ.get("TUE_VPN_DIR", "~/.config/tue-vpn")).expanduser()
    legacy = legacy_dir / "creds"
    if legacy.exists():
        return legacy

    return primary


def load_creds(path: Path | str | None = None) -> tuple[str, str, str]:
    """Load (user, password, totp_secret) from a shell-style creds file."""
    creds_path = find_creds_path(path)
    if not creds_path.exists():
        raise SystemExit(
            f"missing {creds_path}: create it (mode 600) with "
            "TUE_USER, TUE_PASS, TUE_TOTP_SECRET"
        )
    env: dict[str, str] = {}
    with creds_path.open("r", encoding="utf-8") as fh:
        for line in fh:
            if "=" in line and not line.lstrip().startswith("#"):
                k, v = line.split("=", 1)
                env[k.strip()] = v.strip().strip("'\"")
    missing = [k for k in ("TUE_USER", "TUE_PASS", "TUE_TOTP_SECRET") if k not in env]
    if missing:
        raise SystemExit(f"missing keys in {creds_path}: {', '.join(missing)}")
    return env["TUE_USER"], env["TUE_PASS"], env["TUE_TOTP_SECRET"]


def write_secret(path: Path | str, data: str) -> None:
    """Atomically write secret text with mode 0600 (creating parent dirs mode 0700)."""
    target = Path(path).expanduser()
    target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    tmp = target.parent / (target.name + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(data)
    except Exception:
        try:
            tmp.unlink()
        except OSError:
            pass
        raise
    os.replace(tmp, target)


def totp(secret: str, now: float | None = None) -> str:
    """Compute an RFC 6238 TOTP code from a base32 seed or otpauth:// URI."""
    digits, period, algo = 6, 30, "sha1"
    if secret.startswith("otpauth://"):
        parsed = urllib.parse.urlparse(secret)
        q = {k: v[0] for k, v in urllib.parse.parse_qs(parsed.query).items()}
        secret = q["secret"]
        digits = int(q.get("digits", 6))
        period = int(q.get("period", 30))
        algo = q.get("algorithm", "SHA1").lower()
    seed = secret.replace(" ", "").upper()
    key = base64.b32decode(seed + "=" * (-len(seed) % 8))
    ts = int(time.time() if now is None else now)
    counter = ts // period
    mac = hmac.new(key, struct.pack(">Q", counter), getattr(hashlib, algo)).digest()
    offset = mac[-1] & 15
    code = (struct.unpack(">I", mac[offset : offset + 4])[0] & 0x7FFFFFFF) % (10**digits)
    return f"{code:0{digits}d}"
