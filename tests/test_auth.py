from __future__ import annotations

import os
import stat
from pathlib import Path

import pytest

from tue_tools.auth import find_creds_path, load_creds, resolve_browser, totp, write_secret


def test_totp_rfc6238_sha1_vector() -> None:
    # RFC 6238 Appendix B test seed "12345678901234567890" -> base32 GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ
    seed = "GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ"
    assert totp(seed, now=59) == "287082"
    assert totp(seed, now=1111111109) == "081804"
    assert totp(seed, now=1111111111) == "050471"


def test_totp_otpauth_uri_parameters() -> None:
    # RFC 6238 8-digit SHA1 vector at t=59 is 94287082
    uri = "otpauth://totp/TUe:user@tue.nl?secret=GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ&digits=8&period=30&algorithm=SHA1"
    assert totp(uri, now=59) == "94287082"


def test_totp_otpauth_sha256() -> None:
    # RFC 6238 SHA256 seed (32 bytes of "1234567890..." -> base32)
    secret_b32 = "GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQGEZA"
    uri = f"otpauth://totp/Test?secret={secret_b32}&digits=8&period=30&algorithm=SHA256"
    assert totp(uri, now=59) == "46119246"


def test_write_secret_sets_0600_mode(tmp_path: Path) -> None:
    target = tmp_path / "secret-dir" / "creds"
    write_secret(target, "TUE_USER=alice@tue.nl\n")
    assert target.read_text(encoding="utf-8") == "TUE_USER=alice@tue.nl\n"
    assert stat.S_IMODE(target.stat().st_mode) == 0o600
    assert stat.S_IMODE(target.parent.stat().st_mode) == 0o700


def test_load_creds_prefers_tue_tools_then_falls_back_to_tue_vpn(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    tools_dir = tmp_path / "tue-tools"
    vpn_dir = tmp_path / "tue-vpn"
    monkeypatch.setenv("TUE_TOOLS_DIR", str(tools_dir))
    monkeypatch.setenv("TUE_VPN_DIR", str(vpn_dir))
    monkeypatch.delenv("TUE_CREDS", raising=False)

    # Legacy fallback when only tue-vpn/creds exists
    write_secret(
        vpn_dir / "creds",
        "# comment\nTUE_USER='legacy@tue.nl'\nTUE_PASS=\"secret\"\nTUE_TOTP_SECRET=JBSWY3DPEHPK3PXP\n",
    )
    assert find_creds_path() == vpn_dir / "creds"
    assert load_creds() == ("legacy@tue.nl", "secret", "JBSWY3DPEHPK3PXP")

    # Primary tue-tools/creds wins once present
    write_secret(
        tools_dir / "creds",
        "TUE_USER=primary@tue.nl\nTUE_PASS=pw2\nTUE_TOTP_SECRET=AAAA\n",
    )
    assert find_creds_path() == tools_dir / "creds"
    assert load_creds() == ("primary@tue.nl", "pw2", "AAAA")


def test_load_creds_missing_raises(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TUE_TOOLS_DIR", str(tmp_path / "empty-tools"))
    monkeypatch.setenv("TUE_VPN_DIR", str(tmp_path / "empty-vpn"))
    monkeypatch.delenv("TUE_CREDS", raising=False)
    with pytest.raises(SystemExit, match="missing"):
        load_creds()


def test_resolve_browser_modes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fake_bin = tmp_path / "obscura"
    fake_bin.write_text("#!/bin/sh\n", encoding="utf-8")
    os.chmod(fake_bin, 0o755)

    assert resolve_browser("chromium") == ("chromium", None)
    assert resolve_browser("obscura", obscura_bin=str(fake_bin)) == ("obscura", str(fake_bin))
    assert resolve_browser("auto", obscura_bin=str(fake_bin)) == ("obscura", str(fake_bin))

    monkeypatch.setenv("OBSCURA", str(tmp_path / "nonexistent"))
    monkeypatch.setattr("tue_tools.auth.browser.DEFAULT_OBSCURA_BUILD", tmp_path / "nonexistent")
    monkeypatch.setattr("tue_tools.auth.browser.shutil.which", lambda _name: None)
    assert resolve_browser("auto") == ("chromium", None)
    with pytest.raises(RuntimeError, match="Obscura binary not found"):
        resolve_browser("obscura")
