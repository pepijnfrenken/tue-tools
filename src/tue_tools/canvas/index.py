r"""Path indexing, naming rules, _locked stub sweeping, and manifest diffing.

Preserves exact compatibility with the existing canvas-scrape.mjs layout:
- canvas-manifest.json   1-space indent, sorted keys, ASCII-escaped (\uXXXX)
- files-index.json       1-space indent, insertion order, raw UTF-8
- pages-index.json       1-space indent, insertion order, raw UTF-8
"""

from __future__ import annotations

import json
import os
import posixpath
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


def from_canvas_filename(name: str) -> str:
    """Canvas percent-encoded filename (+ for space) -> legacy on-disk name."""
    return name.replace("+", "_").replace("%", "_")


def sanitize_meta(meta: dict[str, Any] | None) -> dict[str, Any] | None:
    """Drop per-request fields (e.g. freshly minted canvadoc JWT) for stable manifests."""
    if not isinstance(meta, dict):
        return None
    return {k: v for k, v in meta.items() if k != "canvadoc_session_url"}


def slug(name: str) -> str:
    """Best-effort directory name for material with no prior on-disk home."""
    s = re.sub(r"\s+", " ", name).strip()
    s = s.replace("/", "-")
    s = re.sub(r"[^A-Za-z0-9.\- ]", "", s)
    s = re.sub(r" +", " ", s)
    s = s.replace(" ", "-")
    s = re.sub(r"^Module-(\d+)-+", r"\1---", s)
    s = re.sub(r"-+$", "", s)
    return s


def norm_key(value: Any) -> str:
    """Comparison key: alphanumerics only, lowercased."""
    return re.sub(r"[^a-z0-9]", "", str(value if value is not None else ""), flags=re.IGNORECASE).lower()


def posix_path(p: Any) -> str:
    return str(p if p is not None else "").replace("\\", "/")


def stem_of(name: str) -> str:
    return re.sub(r"\.[a-z0-9]+$", "", str(name), flags=re.IGNORECASE)


def text_slug(s: str) -> str:
    """Lowercase dash slug: 'Lecture 2_Bullwhip_2026' -> 'lecture2-bullwhip'."""
    out = re.sub(r"^lecture[_\s]*(\d)", r"lecture\1", s, flags=re.IGNORECASE)
    out = re.sub(r"[^A-Za-z0-9]+", "-", out)
    out = re.sub(r"^-|-$", "", out)
    out = re.sub(r"-20\d\d$", "", out)
    return out.lower()


def text_underscore(s: str) -> str:
    """Replace commas and whitespace with underscores."""
    return re.sub(r"[,\s]", "_", s)


def assignment_file(name: str) -> str:
    """Normalize an assignment title for use as a markdown filename stem."""
    out = re.sub(r"[&:/]", "_", name)
    return re.sub(r"\s+", " ", out).strip()


def write_text(path: Path, value: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(value, encoding="utf-8")


def write_bytes(path: Path, value: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(value)


def write_json_manifest(path: Path, value: Any) -> None:
    """1-space indent, sorted keys, non-ASCII escaped as \\uXXXX."""
    write_text(path, json.dumps(value, indent=1, sort_keys=True, ensure_ascii=True))


def write_json_raw(path: Path, value: Any) -> None:
    """1-space indent, insertion order, raw UTF-8."""
    write_text(path, json.dumps(value, indent=1, ensure_ascii=False))


def read_json(path: Path, fallback: Any = None) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return fallback


def prune_empty_dirs(root: Path) -> None:
    """Remove empty directories bottom-up."""
    if not root.exists():
        return
    for entry in list(root.iterdir()):
        if entry.is_dir():
            prune_empty_dirs(entry)
    try:
        if not any(root.iterdir()):
            root.rmdir()
    except OSError:
        pass


def sweep_stubs(base: Path, unlocked_ids: set[str]) -> None:
    """Delete _locked/ metadata JSON stubs whose file ID is no longer locked."""
    root = base / "downloads" / "_locked"
    if not root.exists() or not unlocked_ids:
        return
    for dirpath, _dirnames, filenames in os.walk(root):
        for fname in filenames:
            p = Path(dirpath) / fname
            try:
                if p.stat().st_size >= 4096:
                    continue
                meta = json.loads(p.read_text(encoding="utf-8"))
                if isinstance(meta, dict) and meta.get("id") is not None and str(meta["id"]) in unlocked_ids:
                    p.unlink()
            except (OSError, ValueError):
                pass


def _strip_locked_prefix(dir_path: str) -> str:
    return re.sub(r"^_locked[/\\]", "", dir_path)


@dataclass
class CourseIndex:
    prev: dict[str, Any] | None = None
    files: dict[str, dict[str, Any]] = field(default_factory=dict)
    by_name: dict[str, dict[str, Any]] = field(default_factory=dict)
    file_dir: dict[str, str] = field(default_factory=dict)
    page_dir: dict[str, str] = field(default_factory=dict)
    dl_dirs: list[str] = field(default_factory=list)
    page_dirs: list[str] = field(default_factory=list)
    page_file: dict[str, str] = field(default_factory=dict)
    texts: dict[str, str] = field(default_factory=dict)


def build_index(base: Path) -> CourseIndex:
    """Index existing on-disk Canvas material for idempotent path reuse."""
    idx = CourseIndex()
    dl_dir_set: set[str] = set()
    page_dir_set: set[str] = set()

    def register(name: str, rel_dir: str, locked: bool = False) -> None:
        k = norm_key(stem_of(name))
        if k not in idx.by_name:
            idx.by_name[k] = {"dir": rel_dir, "name": name, "locked": locked}
        dl_dir_set.add(_strip_locked_prefix(rel_dir))

    # 1. Previous manifest — exact IDs and module directories
    prev = read_json(base / "canvas-manifest.json")
    idx.prev = prev if isinstance(prev, dict) else None
    if idx.prev:
        for f in idx.prev.get("files") or []:
            if not isinstance(f, dict):
                continue
            disk_name = f.get("diskName")
            disk_dir = f.get("diskDir")
            if disk_name and disk_dir:
                d = posix_path(disk_dir)
                idx.files[norm_key(f.get("id"))] = {"dir": d, "name": disk_name, "locked": f.get("locked")}
                if f.get("module"):
                    idx.file_dir[norm_key(f["module"])] = re.sub(r"^_locked/", "", d)

    # 2. Previous indexes
    for rec in read_json(base / "files-index.json", []) or []:
        if not isinstance(rec, dict):
            continue
        d = posix_path(rec.get("disk_dir") or rec.get("folder"))
        name = rec.get("disk_name") or rec.get("filename")
        if rec.get("id") is not None and d and name:
            idx.files[norm_key(rec["id"])] = {
                "dir": d,
                "name": name,
                "locked": True if rec.get("locked_until") is not None else None,
            }
        if rec.get("folder") and d:
            idx.file_dir[norm_key(rec["folder"])] = re.sub(r"^_locked/", "", d)

    for rec in read_json(base / "pages-index.json", []) or []:
        if not isinstance(rec, dict):
            continue
        f_rel = posix_path(rec["file"]) if rec.get("file") else None
        if rec.get("url") and f_rel:
            idx.page_file[norm_key(rec["url"])] = f_rel
        if rec.get("module") and f_rel:
            idx.page_dir[norm_key(rec["module"])] = f_rel.split("/")[0]

    # 3. Walk existing tree — unlocked wins over _locked/
    def walk_downloads(root: Path, rel: str, locked: bool) -> None:
        if not root.exists():
            return
        for entry in sorted(root.iterdir(), key=lambda e: e.name):
            r = posixpath.join(rel, entry.name) if rel else entry.name
            if entry.is_dir():
                if entry.name == "_locked" and not locked:
                    continue
                walk_downloads(entry, r, locked or entry.name == "_locked")
            else:
                register(entry.name, rel, locked)

    walk_downloads(base / "downloads", "", False)
    walk_downloads(base / "downloads" / "_locked", "_locked", True)

    pages_root = base / "pages"
    if pages_root.exists():
        def walk_pages(root: Path, rel: str) -> None:
            for entry in sorted(root.iterdir(), key=lambda e: e.name):
                if entry.is_dir():
                    walk_pages(entry, posixpath.join(rel, entry.name) if rel else entry.name)
                elif rel:
                    page_dir_set.add(rel)

        walk_pages(pages_root, "")

    text_dir = base / "text"
    if text_dir.exists():
        for entry in sorted(text_dir.iterdir(), key=lambda e: e.name):
            idx.texts[norm_key(stem_of(entry.name))] = stem_of(entry.name)

    idx.dl_dirs = list(dl_dir_set)
    idx.page_dirs = list(page_dir_set)
    return idx


def resolve_file(idx: CourseIndex, module_dir_name: str, candidates: list[str], locked: bool) -> dict[str, Any]:
    """Resolve where a Canvas file should live: prior basename -> newly derived."""
    for c in candidates:
        hit = idx.by_name.get(norm_key(stem_of(c)))
        if not hit or "." not in str(hit["name"]):
            continue
        if hit.get("locked") and not locked:
            return {"dir": _strip_locked_prefix(hit["dir"]), "name": hit["name"], "locked": False}
        return hit
    name = next((c for c in candidates if c), "unnamed")
    rel_dir = posixpath.join("_locked", module_dir_name) if locked else module_dir_name
    return {"dir": rel_dir, "name": name, "locked": locked}


def resolve_dir(idx: CourseIndex, module_name: str, module_files: list[dict[str, Any]] | None = None) -> str:
    """Resolve one stable directory per module."""
    for f in module_files or []:
        for c in f.get("candidates") or []:
            hit = idx.by_name.get(norm_key(stem_of(c)))
            if hit:
                return _strip_locked_prefix(hit["dir"])
    prior = idx.file_dir.get(norm_key(module_name)) or idx.page_dir.get(norm_key(module_name))
    if prior:
        return _strip_locked_prefix(prior)
    s = slug(module_name)
    for d in [*idx.dl_dirs, *idx.page_dirs]:
        if norm_key(d) == norm_key(s):
            return d
    return s


def _canonical_json(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True)


def diff_manifests(prev: dict[str, Any] | None, nxt: dict[str, Any]) -> list[str]:
    """Report meaningful drift between previous and newly scraped Canvas manifests."""
    if not prev:
        return ["(no previous manifest — first scrape)"]
    lines: list[str] = []
    for k in sorted(set(prev.keys()) | set(nxt.keys())):
        if k == "scrapedAt":
            continue
        if _canonical_json(prev.get(k)) != _canonical_json(nxt.get(k)):
            lines.append(f"{k}: changed")

    def by_id(arr: Any) -> dict[Any, dict[str, Any]]:
        out: dict[Any, dict[str, Any]] = {}
        for x in arr or []:
            if isinstance(x, dict):
                ident = x.get("id") if x.get("id") is not None else (x.get("url") or x.get("html_url"))
                out[ident] = x
        return out

    for section in ("assignments", "quizzes", "announcements", "calendarEvents", "modules"):
        old_map = by_id(prev.get(section))
        new_map = by_id(nxt.get(section))
        for ident, v in new_map.items():
            raw_label = v.get("name") or v.get("title") or v.get("message") or ident
            label = re.sub(r"\s+", " ", str(raw_label)[:80]).strip()
            if ident not in old_map:
                lines.append(f"  + {section}: NEW {label}")
                continue
            o = old_map[ident]
            for fld in ("due_at", "lock_at", "unlock_at", "start_at", "end_at", "name", "title", "message", "description"):
                before = o.get(fld)
                after = v.get(fld)
                if before != after and (before or after):
                    lines.append(
                        f'  ~ {section} "{label[:45]}" .{fld}: {str(before)[:70]} -> {str(after)[:70]}'
                    )
        for ident, v in old_map.items():
            if ident not in new_map:
                raw_label = v.get("name") or v.get("title") or ident
                lines.append(f"  - {section}: GONE {str(raw_label)[:80]}")
    return lines
