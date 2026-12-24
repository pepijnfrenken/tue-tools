"""Minimal Canvas REST API client with RFC 5988 pagination support."""

from __future__ import annotations

import json
import re
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

from .auth import CANVAS_BASE

_NEXT_LINK_RE = re.compile(r'<([^>]+)>\s*;\s*rel="next"')


def parse_next_link(link_header: str | None) -> str | None:
    """Extract the rel="next" URL from an HTTP Link header."""
    if not link_header:
        return None
    match = _NEXT_LINK_RE.search(link_header)
    return match.group(1) if match else None


class CanvasClient:
    """HTTP client for Canvas LMS API and file downloads using a session Cookie header."""

    def __init__(self, cookie_header: str, base_url: str = CANVAS_BASE, timeout: int = 30) -> None:
        self.cookie_header = cookie_header
        self.base_url = base_url.rstrip("/")
        self.api_base = f"{self.base_url}/api/v1"
        self.files_base = f"{self.base_url}/files"
        self.timeout = timeout
        parsed = urllib.parse.urlparse(self.base_url)
        self._allowed_host = parsed.hostname

    def _same_origin_url(self, url: str) -> bool:
        p = urllib.parse.urlparse(url)
        return p.scheme in ("http", "https") and p.hostname == self._allowed_host

    def _request(self, url: str, accept: str) -> tuple[int, Any, bytes]:
        req = urllib.request.Request(
            url,
            headers={"Cookie": self.cookie_header, "Accept": accept},
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                return resp.status, resp.headers, resp.read()
        except urllib.error.HTTPError as exc:
            try:
                body = exc.read()
            except OSError:
                body = b""
            headers = exc.headers
            status = exc.code
            exc.close()
            return status, headers, body
        except (urllib.error.URLError, TimeoutError, OSError):
            return 0, {}, b""

    def get_json(self, path_or_url: str, fallback: Any = None, paginate: bool = True) -> Any:
        """GET JSON from Canvas API, following rel="next" pagination for list responses."""
        url = path_or_url if path_or_url.startswith("http") else f"{self.api_base}{path_or_url}"
        status, headers, body = self._request(url, "application/json")
        if status != 200:
            return fallback
        try:
            data = json.loads(body.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            return fallback

        if not paginate or not isinstance(data, list):
            return data

        items = list(data)
        seen = {url}
        next_url = parse_next_link(headers.get("Link") if headers else None)
        while next_url and next_url not in seen and self._same_origin_url(next_url):
            seen.add(next_url)
            status, headers, body = self._request(next_url, "application/json")
            if status != 200:
                break
            try:
                page = json.loads(body.decode("utf-8"))
            except (UnicodeDecodeError, ValueError):
                break
            if not isinstance(page, list):
                break
            items.extend(page)
            next_url = parse_next_link(headers.get("Link") if headers else None)
        return items

    def get_bytes(self, url: str) -> tuple[int, bytes]:
        """Download raw bytes from a Canvas URL."""
        status, _headers, body = self._request(url, "*/*")
        return status, body

    def list_active_courses(self) -> list[dict[str, Any]]:
        """List active enrolled Canvas courses including term metadata."""
        res = self.get_json("/courses?enrollment_state=active&include[]=term&per_page=100", fallback=[])
        return res if isinstance(res, list) else []
