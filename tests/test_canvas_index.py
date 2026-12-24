from __future__ import annotations

import json
from pathlib import Path

from tue_tools.canvas.index import (
    assignment_file,
    build_index,
    diff_manifests,
    from_canvas_filename,
    resolve_dir,
    resolve_file,
    sanitize_meta,
    slug,
    sweep_stubs,
    text_slug,
    text_underscore,
    write_json_manifest,
    write_json_raw,
)


def test_naming_helpers_match_canvas_scrape_mjs() -> None:
    assert from_canvas_filename("Week+1%20Slides.pdf") == "Week_1_20Slides.pdf"
    assert slug("Organization/General") == "Organization-General"
    assert slug("Module 0 - Review") == "0---Review"
    assert slug("Week 1: Intro & Setup (2026) -") == "Week-1-Intro-Setup-2026"
    assert text_slug("Lecture 2_Bullwhip_2026") == "lecture2-bullwhip"
    assert text_underscore("L1.2 X Questions, Writing up") == "L1.2_X_Questions__Writing_up"
    assert assignment_file("Instructions i1&i2: assignment/1") == "Instructions i1_i2_ assignment_1"


def test_sanitize_meta_drops_canvadoc_jwt() -> None:
    meta = {"id": 42, "display_name": "a.pdf", "canvadoc_session_url": "https://jwt.example/secret"}
    assert sanitize_meta(meta) == {"id": 42, "display_name": "a.pdf"}
    assert sanitize_meta(None) is None


def test_json_writers_match_exact_formatting(tmp_path: Path) -> None:
    manifest = tmp_path / "manifest.json"
    write_json_manifest(manifest, {"b": "café", "a": 1})
    assert manifest.read_text(encoding="utf-8") == '{\n "a": 1,\n "b": "caf\\u00e9"\n}'

    raw = tmp_path / "index.json"
    write_json_raw(raw, {"b": "café", "a": 1})
    assert raw.read_text(encoding="utf-8") == '{\n "b": "café",\n "a": 1\n}'


def test_build_index_and_unlocked_file_moves_out_of_locked(tmp_path: Path) -> None:
    base = tmp_path / "canvas"
    stub_dir = base / "downloads" / "_locked" / "Week-3"
    stub_dir.mkdir(parents=True)
    stub = stub_dir / "Solutions.pdf"
    stub.write_text(json.dumps({"id": 1001, "locked_for_user": True}), encoding="utf-8")

    # Also create an unlocked copy of another file
    unlocked_dir = base / "downloads" / "Week-1"
    unlocked_dir.mkdir(parents=True)
    (unlocked_dir / "Intro_Slides.pdf").write_bytes(b"%PDF-1.4")

    idx = build_index(base)
    assert resolve_dir(idx, "Week 1", [{"candidates": ["Intro Slides.pdf"]}]) == "Week-1"
    res = resolve_file(idx, "Week-3", ["Solutions.pdf"], locked=False)
    assert res == {"dir": "Week-3", "name": "Solutions.pdf", "locked": False}

    # Stub sweeping deletes only unlocked IDs and preserves still-locked stubs
    still_locked = stub_dir / "Exam.pdf"
    still_locked.write_text(json.dumps({"id": 1002, "locked_for_user": True}), encoding="utf-8")
    sweep_stubs(base, {"1001"})
    assert not stub.exists()
    assert still_locked.exists()


def test_diff_manifests_reports_changes_and_ignores_scraped_at() -> None:
    prev = {
        "scrapedAt": "2026-12-01T00:00:00Z",
        "assignments": [{"id": 1, "name": "HW 1", "due_at": "2026-12-10T00:00:00Z"}],
        "announcements": [],
    }
    same = {**prev, "scrapedAt": "2026-12-24T00:00:00Z"}
    assert diff_manifests(prev, same) == []

    changed = {
        "scrapedAt": "2026-12-24T00:00:00Z",
        "assignments": [
            {"id": 1, "name": "HW 1", "due_at": "2026-12-12T00:00:00Z"},
            {"id": 2, "name": "HW 2", "due_at": "2026-12-20T00:00:00Z"},
        ],
        "announcements": [],
    }
    diff = diff_manifests(prev, changed)
    assert any("assignments: changed" in line for line in diff)
    assert any("NEW HW 2" in line for line in diff)
    assert any(".due_at:" in line for line in diff)
    assert diff_manifests(None, changed) == ["(no previous manifest — first scrape)"]
