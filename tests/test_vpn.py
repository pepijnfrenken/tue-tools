from __future__ import annotations

import base64
import hashlib
import stat
from pathlib import Path

from tue_tools.vpn import filter_dns_ips, is_ip, pkce_pair
from tue_tools.vpn.eduvpn import write_wireproxy_config


def test_pkce_pair_s256() -> None:
    verifier, challenge = pkce_pair()
    assert len(verifier) >= 43
    expected = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    assert challenge == expected


def test_is_ip() -> None:
    assert is_ip("131.155.1.1") is True
    assert is_ip("2001:610:1108::1") is True
    assert is_ip("tue.nl") is False
    assert is_ip("") is False


def test_filter_dns_ips_strips_search_domains() -> None:
    conf = (
        "[Interface]\n"
        "Address = 10.0.0.2/32\n"
        "DNS = 131.155.1.1, tue.nl, 2001:610:1108::1, campus.tue.nl\n"
        "\n"
        "[Peer]\n"
        "PublicKey = abc=\n"
    )
    filtered = filter_dns_ips(conf)
    assert "DNS = 131.155.1.1,2001:610:1108::1" in filtered
    assert "tue.nl" not in filtered


def test_write_wireproxy_config_backs_up_previous(tmp_path: Path) -> None:
    out = tmp_path / "wireproxy.conf"
    out.write_text("old-config\n", encoding="utf-8")

    raw_conf = "[Interface]\nAddress = 10.0.0.2/32\nDNS = 1.1.1.1, tue.nl\n\n[Peer]\nPublicKey = pk\n"
    write_wireproxy_config(out, raw_conf, "privkey123", "student-split", "Mon, 01 Jan 2027 00:00:00 GMT", "127.0.0.1:25344")

    assert (tmp_path / "wireproxy.conf.prev").read_text(encoding="utf-8") == "old-config\n"
    content = out.read_text(encoding="utf-8")
    assert "PrivateKey = privkey123" in content
    assert "DNS = 1.1.1.1\n" in content
    assert "tue.nl" not in content
    assert "[Socks5]\nBindAddress = 127.0.0.1:25344" in content
    assert stat.S_IMODE(out.stat().st_mode) == 0o600
