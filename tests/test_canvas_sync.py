from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from tue_tools.canvas.auth import build_cookie_header, filter_domain_cookies, is_canvas_session_ready
from tue_tools.canvas.client import parse_next_link
from tue_tools.canvas.index import build_index, diff_manifests, write_json_manifest, write_json_raw
from tue_tools.canvas.sync import CourseTarget, discover_courses, init_courses, scrape_course


class FakeCanvasClient:
    api_base = "https://canvas.tue.nl/api/v1"
    files_base = "https://canvas.tue.nl/files"

    def __init__(self, json_map: dict[str, Any], byte_map: dict[str, tuple[int, bytes]]) -> None:
        self._json = json_map
        self._bytes = byte_map
        self.download_calls: list[str] = []

    def get_json(self, path_or_url: str, fallback: Any = None, paginate: bool = True) -> Any:
        if path_or_url.startswith("/calendar_events?"):
            return self._json.get("/calendar_events", fallback)
        return self._json.get(path_or_url, fallback)

    def get_bytes(self, url: str) -> tuple[int, bytes]:
        self.download_calls.append(url)
        return self._bytes.get(url, (404, b""))

    def list_active_courses(self) -> list[dict[str, Any]]:
        return self._json.get("active_courses", [])


def test_cookie_helpers() -> None:
    raw = [
        {"name": "canvas_session", "value": "abc", "domain": ".canvas.tue.nl"},
        {"name": "other", "value": "xyz", "domain": "example.com"},
    ]
    filtered = filter_domain_cookies(raw, "tue.nl")
    assert len(filtered) == 1
    assert build_cookie_header(filtered) == "canvas_session=abc"
    assert is_canvas_session_ready({"host": "canvas.tue.nl", "path": "/"}, filtered) is True
    assert is_canvas_session_ready({"host": "canvas.tue.nl", "path": "/login/saml"}, filtered) is False
    assert is_canvas_session_ready({"host": "login.microsoftonline.com", "path": "/"}, filtered) is False


def test_parse_next_link() -> None:
    hdr = '<https://canvas.tue.nl/api/v1/courses?page=2&per_page=100>; rel="next", <https://canvas.tue.nl/api/v1/courses?page=3>; rel="last"'
    assert parse_next_link(hdr) == "https://canvas.tue.nl/api/v1/courses?page=2&per_page=100"
    assert parse_next_link('<https://canvas.tue.nl/api/v1/courses?page=1>; rel="current"') is None


def test_scrape_course_is_idempotent(tmp_path: Path) -> None:
    pdf_bytes = b"%PDF-1.4\nhello world\n"
    json_map: dict[str, Any] = {
        "/courses/999": {"id": 999, "name": "Test Course", "course_code": "1TEST", "time_zone": "Europe/Amsterdam"},
        "/courses/999/tabs": [],
        "/courses/999/modules?include[]=items&include[]=content_details&per_page=100": [
            {
                "id": 10,
                "name": "Week 1",
                "items": [
                    {"id": 1, "type": "File", "title": "Slides 1.pdf", "content_id": 501, "content_details": {"size": len(pdf_bytes)}},
                    {"id": 2, "type": "Page", "title": "Overview", "page_url": "week-1-overview"},
                ],
            }
        ],
        "/courses/999/folders?per_page=100": [],
        "/courses/999/assignments?per_page=100&include[]=all_dates&include[]=overrides": [
            {
                "id": 77,
                "name": "Homework 1",
                "due_at": "2026-12-30T23:59:00Z",
                "points_possible": 10,
                "html_url": "https://canvas.tue.nl/courses/999/assignments/77",
                "description": "<p>Solve <strong>all</strong> problems.</p>",
            }
        ],
        "/courses/999/discussion_topics?only_announcements=true&per_page=50": [],
        "/courses/999/quizzes?per_page=100": [],
        "/calendar_events?context_codes[]=course_999&start_date=2026-06-01&end_date=2027-03-01&per_page=100": [],
        "/courses/999/front_page": {"body": "<h2>Welcome</h2>"},
        "/files/501": {
            "id": 501,
            "filename": "Slides+1.pdf",
            "display_name": "Slides 1.pdf",
            "size": len(pdf_bytes),
            "content-type": "application/pdf",
            "locked_for_user": False,
            "url": "https://canvas.tue.nl/files/501/download?download_frd=1",
            "canvadoc_session_url": "https://ephemeral-jwt",
        },
        "/courses/999/pages/week-1-overview": {
            "url": "week-1-overview",
            "title": "Overview",
            "body": "<p>Read chapter 1.</p>",
        },
    }
    byte_map = {"https://canvas.tue.nl/files/501/download?download_frd=1": (200, pdf_bytes)}

    target = CourseTarget(key="1TEST", id=999, text_naming="underscore")
    client = FakeCanvasClient(json_map, byte_map)

    first = scrape_course(target, tmp_path, client, diff_only=False, extract_text=False)
    base = tmp_path / "1TEST" / "canvas"
    write_json_manifest(base / "canvas-manifest.json", first["manifest"])
    write_json_raw(base / "files-index.json", first["filesIndex"])
    write_json_raw(base / "pages-index.json", first["pagesIndex"])

    assert first["stats"]["downloaded"] == 1
    assert (base / "downloads" / "Week-1" / "Slides_1.pdf").read_bytes() == pdf_bytes
    assert (base / "pages" / "Week-1" / "week-1-overview.md").read_text(encoding="utf-8") == "# Overview\n\nRead chapter 1.\n"
    assert "**all**" in (base / "assignments" / "Homework 1.md").read_text(encoding="utf-8")
    assert "canvadoc_session_url" not in json.dumps(first["manifest"])

    # Second run must download 0 bytes and report 0 diffs
    client2 = FakeCanvasClient(json_map, byte_map)
    second = scrape_course(target, tmp_path, client2, diff_only=False, extract_text=False)
    assert second["stats"]["downloaded"] == 0
    assert client2.download_calls == []
    assert diff_manifests(second["prev"], second["manifest"]) == []


def test_discover_courses_from_manifests_and_prefix_filter(tmp_path: Path) -> None:
    for name, cid in (("COURSE-A", 101), ("COURSE-B", 202), ("OTHER-C", 303)):
        manifest = tmp_path / name / "canvas" / "canvas-manifest.json"
        write_json_manifest(manifest, {"canvasId": cid})

    all_targets = discover_courses(tmp_path)
    assert [(t.key, t.id) for t in all_targets] == [("COURSE-A", 101), ("COURSE-B", 202), ("OTHER-C", 303)]

    filtered = discover_courses(tmp_path, filters=["COURSE-"])
    assert [t.key for t in filtered] == ["COURSE-A", "COURSE-B"]

    for t in all_targets:
        idx = build_index(tmp_path / t.key / "canvas")
        assert idx.prev is not None
        assert idx.prev.get("canvasId") == t.id


def test_discover_courses_from_canvas_toml_with_overrides(tmp_path: Path) -> None:
    cfg = tmp_path / "canvas.toml"
    cfg.write_text(
        '[[courses]]\n'
        'key = "CS101"\n'
        'id = 42\n'
        'text_naming = "slug"\n'
        '[courses.text_overrides]\n'
        'old_name = "custom-stem"\n',
        encoding="utf-8",
    )
    targets = discover_courses(tmp_path)
    assert targets == [
        CourseTarget(key="CS101", id=42, text_naming="slug", text_overrides={"old_name": "custom-stem"})
    ]


def test_init_courses_writes_canvas_toml_with_term_filter(tmp_path: Path) -> None:
    client = FakeCanvasClient(
        {
            "active_courses": [
                {"id": 11, "course_code": "MATH 101", "name": "Linear Algebra", "term": {"name": "2026-Q2"}},
                {"id": 22, "course_code": "PHYS 201", "name": "Mechanics", "term": {"name": "2026-Q1"}},
            ]
        },
        {},
    )
    cfg_path = init_courses(tmp_path, client, term_filter="Q2")
    assert cfg_path == tmp_path / "canvas.toml"
    targets = discover_courses(tmp_path)
    assert [(t.key, t.id, t.text_naming) for t in targets] == [("MATH-101", 11, "underscore")]
