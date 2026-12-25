"""Course discovery and idempotent Canvas course scraping."""

from __future__ import annotations

import json
import posixpath
import re
import shutil
import subprocess
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from markdownify import markdownify as md

from .client import CanvasClient
from .index import (
    assignment_file,
    build_index,
    diff_manifests,
    from_canvas_filename,
    norm_key,
    prune_empty_dirs,
    read_json,
    resolve_dir,
    resolve_file,
    sanitize_meta,
    slug,
    stem_of,
    sweep_stubs,
    text_slug,
    text_underscore,
    write_bytes,
    write_json_manifest,
    write_json_raw,
    write_text,
)

try:
    import tomllib  # Python 3.11+
except ModuleNotFoundError:  # pragma: no cover
    try:
        import tomli as tomllib  # type: ignore[no-redef]
    except ModuleNotFoundError:
        tomllib = None  # type: ignore[assignment]


@dataclass(frozen=True)
class CourseTarget:
    key: str
    id: int
    text_naming: str = "underscore"
    text_overrides: dict[str, str] = field(default_factory=dict)


def html_to_markdown(html: str | None) -> str:
    """Convert Canvas HTML fragments to clean ATX Markdown."""
    return md(html or "", heading_style="ATX", code_language="").strip()


def _load_courses_from_toml(path: Path) -> list[CourseTarget]:
    if tomllib is None:
        raise SystemExit("TOML config requires Python 3.11+ (tomllib)")
    data = tomllib.loads(path.read_text(encoding="utf-8"))
    targets: list[CourseTarget] = []
    for item in data.get("courses") or []:
        raw_overrides = item.get("text_overrides") or {}
        targets.append(
            CourseTarget(
                key=str(item["key"]),
                id=int(item["id"]),
                text_naming=str(item.get("text_naming", "underscore")),
                text_overrides={str(k): str(v) for k, v in raw_overrides.items()},
            )
        )
    return targets


def discover_courses(
    root: Path,
    filters: list[str] | None = None,
    config_path: Path | None = None,
) -> list[CourseTarget]:
    """Discover Canvas courses from a TOML config or existing canvas-manifest.json files."""
    targets: list[CourseTarget] = []
    cfg_candidates = [config_path] if config_path else [root / ".tools" / "canvas.toml", root / "canvas.toml"]
    chosen_cfg = next((p for p in cfg_candidates if p and p.exists()), None)

    if chosen_cfg is not None:
        targets = _load_courses_from_toml(chosen_cfg)
    elif root.exists():
        for entry in sorted(root.iterdir(), key=lambda e: e.name):
            if not entry.is_dir() or entry.name.startswith("."):
                continue
            manifest = read_json(entry / "canvas" / "canvas-manifest.json")
            if isinstance(manifest, dict) and manifest.get("canvasId") is not None:
                targets.append(CourseTarget(key=entry.name, id=int(manifest["canvasId"]), text_naming="underscore"))

    if filters:
        targets = [t for t in targets if any(t.key.startswith(f) for f in filters)]
    return targets


def _unique_preserve(values: list[str]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for v in values:
        if v and v not in seen:
            seen.add(v)
            out.append(v)
    return out


def _iso_now_ms() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def scrape_course(
    target: CourseTarget,
    root: Path,
    client: CanvasClient,
    *,
    diff_only: bool = False,
    extract_text: bool = True,
    include_folder_files: bool = False,
) -> dict[str, Any]:
    """Scrape a single Canvas course into root/<key>/canvas/."""
    base = root / target.key / "canvas"
    idx = build_index(base)
    cid = target.id

    course = client.get_json(f"/courses/{cid}", fallback={}, paginate=False) or {}
    tabs = client.get_json(f"/courses/{cid}/tabs", fallback=[]) or []
    modules = client.get_json(f"/courses/{cid}/modules?include[]=items&include[]=content_details&per_page=100", fallback=[]) or []
    folders = client.get_json(f"/courses/{cid}/folders?per_page=100", fallback=[]) or []
    assignments = client.get_json(
        f"/courses/{cid}/assignments?per_page=100&include[]=all_dates&include[]=overrides",
        fallback=[],
    ) or []
    announcements = client.get_json(
        f"/courses/{cid}/discussion_topics?only_announcements=true&per_page=50",
        fallback=[],
    ) or []
    quizzes = client.get_json(f"/courses/{cid}/quizzes?per_page=100", fallback=[]) or []
    now_date = datetime.now(timezone.utc).date()
    start_date = (now_date - timedelta(days=180)).isoformat()
    end_date = (now_date + timedelta(days=180)).isoformat()
    calendar_events = client.get_json(
        f"/calendar_events?context_codes[]=course_{cid}&start_date={start_date}&end_date={end_date}&per_page=100",
        fallback=[],
    ) or []
    front_page = client.get_json(f"/courses/{cid}/front_page", fallback=None, paginate=False)

    # Module directories first: every later step keys off them
    file_titles_by_module: dict[Any, list[dict[str, Any]]] = {}
    for m in modules:
        items = [it for it in (m.get("items") or []) if it.get("type") == "File"]
        file_titles_by_module[m.get("id")] = [{"candidates": [it.get("title")]} for it in items]

    dir_for_module: dict[Any, str] = {}
    for m in modules:
        dir_for_module[m.get("id")] = resolve_dir(idx, m.get("name") or "unfiled", file_titles_by_module.get(m.get("id"), []))

    def dir_of(module_id: Any, fallback: str | None = None) -> str:
        if module_id in dir_for_module:
            return dir_for_module[module_id]
        try:
            num_id = int(module_id)
            if num_id in dir_for_module:
                return dir_for_module[num_id]
        except (TypeError, ValueError):
            pass
        return resolve_dir(idx, fallback or "unfiled")

    # ---- files from module items
    files: list[dict[str, Any]] = []
    for m in modules:
        for it in m.get("items") or []:
            if it.get("type") != "File":
                continue
            cd = it.get("content_details") or {}
            fid = it.get("content_id") if it.get("content_id") is not None else cd.get("id")
            if not fid:
                continue
            meta = client.get_json(f"/files/{fid}", fallback=None, paginate=False)
            display_name = (meta or {}).get("display_name") or it.get("title") or str(fid)
            candidates = _unique_preserve(
                [from_canvas_filename((meta or {}).get("filename") or ""), display_name]
            )
            files.append(
                {
                    "id": fid,
                    "module": m.get("name"),
                    "moduleId": m.get("id"),
                    "title": it.get("title"),
                    "displayName": display_name,
                    "candidates": candidates,
                    "size": (meta or {}).get("size") if (meta or {}).get("size") is not None else cd.get("size"),
                    "contentType": (meta or {}).get("content-type") or cd.get("content-type"),
                    "locked": bool(
                        (meta or {}).get("locked_for_user")
                        if (meta or {}).get("locked_for_user") is not None
                        else cd.get("locked_for_user", False)
                    ),
                    "unlockAt": (meta or {}).get("unlock_at") or cd.get("unlock_at"),
                    "url": (meta or {}).get("url") or f"{client.api_base}/courses/{cid}/files/{fid}",
                    "meta": sanitize_meta(meta),
                }
            )

    # ---- announcement attachments
    seen_file_ids = {str(f["id"]) for f in files}
    for a in announcements:
        for att in a.get("attachments") or []:
            fid = att.get("id")
            if not fid or str(fid) in seen_file_ids:
                continue
            seen_file_ids.add(str(fid))
            meta = client.get_json(f"/files/{fid}", fallback=None, paginate=False)
            display_name = (meta or {}).get("display_name") or att.get("display_name") or att.get("filename") or str(fid)
            candidates = _unique_preserve(
                [
                    from_canvas_filename((meta or {}).get("filename") or ""),
                    from_canvas_filename(att.get("filename") or ""),
                    display_name,
                ]
            )
            files.append(
                {
                    "id": fid,
                    "module": "Announcements",
                    "moduleId": None,
                    "title": a.get("title") or display_name,
                    "displayName": display_name,
                    "candidates": candidates,
                    "size": (meta or {}).get("size") if (meta or {}).get("size") is not None else att.get("size"),
                    "contentType": (meta or {}).get("content-type") or att.get("content-type"),
                    "locked": bool(
                        (meta or {}).get("locked_for_user")
                        if (meta or {}).get("locked_for_user") is not None
                        else att.get("locked_for_user", False)
                    ),
                    "unlockAt": (meta or {}).get("unlock_at") or att.get("unlock_at"),
                    "url": (meta or {}).get("url") or f"{client.files_base}/{fid}/download?download_frd=1",
                    "meta": sanitize_meta(meta),
                }
            )

    # ---- optional: files listed only under /courses/:id/files
    if include_folder_files:
        folder_names = {f.get("id"): (f.get("full_name") or f.get("name") or "unfiled") for f in folders}
        extra_files = client.get_json(f"/courses/{cid}/files?per_page=100", fallback=[]) or []
        for meta in extra_files:
            fid = meta.get("id")
            if not fid or str(fid) in seen_file_ids:
                continue
            seen_file_ids.add(str(fid))
            folder_name = str(folder_names.get(meta.get("folder_id")) or "course files")
            display_name = meta.get("display_name") or meta.get("filename") or str(fid)
            candidates = _unique_preserve([from_canvas_filename(meta.get("filename") or ""), display_name])
            files.append(
                {
                    "id": fid,
                    "module": folder_name,
                    "moduleId": None,
                    "title": display_name,
                    "displayName": display_name,
                    "candidates": candidates,
                    "size": meta.get("size"),
                    "contentType": meta.get("content-type"),
                    "locked": bool(meta.get("locked_for_user", False)),
                    "unlockAt": meta.get("unlock_at"),
                    "url": meta.get("url") or f"{client.files_base}/{fid}/download?download_frd=1",
                    "meta": sanitize_meta(meta),
                }
            )

    # ---- pages
    page_items: list[dict[str, Any]] = []
    for m in modules:
        for it in m.get("items") or []:
            if it.get("type") == "Page" and it.get("page_url"):
                page_items.append(
                    {
                        "moduleId": m.get("id"),
                        "moduleName": m.get("name") or "unfiled",
                        "url": it["page_url"],
                        "title": it.get("title"),
                    }
                )

    pages: list[dict[str, Any]] = []
    pages_index: list[dict[str, Any]] = []
    seen_pages: set[str] = set()
    for pi in page_items:
        if pi["url"] in seen_pages:
            continue
        seen_pages.add(pi["url"])
        page = client.get_json(f"/courses/{cid}/pages/{pi['url']}", fallback=None, paginate=False)
        if not page:
            continue
        p_dir = dir_of(pi["moduleId"], pi["moduleName"])
        p_file = idx.page_file.get(norm_key(pi["url"])) or posixpath.join(p_dir, f"{pi['url']}.md")
        pages.append({**page, "moduleId": pi["moduleId"], "moduleName": pi["moduleName"], "diskFile": p_file})
        pages_index.append(
            {
                "url": pi["url"],
                "title": pi["title"] or page.get("title"),
                "module": pi["moduleName"],
                "file": p_file,
            }
        )
        if not diff_only:
            write_text(base / "pages" / p_file, f"# {page.get('title', '')}\n\n{html_to_markdown(page.get('body'))}\n")

    # ---- downloads
    files_index: list[dict[str, Any]] = []
    seen_download: set[Any] = set()
    unlocked_ids: set[str] = set()
    downloaded = 0
    locked_count = 0
    for f in files:
        if not f["locked"]:
            unlocked_ids.add(str(f["id"]))
        prior = idx.files.get(norm_key(f["id"]))
        resolved = prior or resolve_file(idx, dir_of(f["moduleId"], f["module"]), f["candidates"], f["locked"])
        clean_dir = re.sub(r"^_locked[/\\]", "", str(resolved["dir"]))
        if f["locked"]:
            disk_dir = posixpath.join("_locked", clean_dir)
        else:
            disk_dir = clean_dir
        disk_name = str(resolved["name"])
        f["diskDir"] = disk_dir
        f["diskName"] = disk_name

        row: dict[str, Any] = {
            "id": f["id"],
            "filename": f["displayName"],
            "url": f["url"],
            "folder": f["module"],
            "disk_dir": clean_dir,
            "disk_name": disk_name,
        }
        if f["locked"]:
            row["locked_until"] = f["unlockAt"]
        files_index.append(row)

        if f["locked"]:
            locked_count += 1
        if diff_only or f["id"] in seen_download:
            continue
        seen_download.add(f["id"])

        dest = base / "downloads" / disk_dir / disk_name
        if f["locked"]:
            if not dest.exists():
                write_text(dest, json.dumps(f["meta"] or {}))
            continue

        if dest.exists() and f["size"] is not None and dest.stat().st_size == f["size"]:
            continue
        status, buf = client.get_bytes(f"{client.files_base}/{f['id']}/download?download_frd=1")
        if status != 200:
            print(f"    ! {status} {disk_name}")
            continue
        write_bytes(dest, buf)
        downloaded += 1

    if not diff_only:
        sweep_stubs(base, unlocked_ids)
        prune_empty_dirs(base / "downloads" / "_locked")

    # ---- PDF text extraction
    text_names: list[str] = []
    if not diff_only and extract_text and shutil.which("pdftotext"):
        unique_pdfs = {
            f["id"]: f
            for f in files
            if not f["locked"] and str(f["diskName"]).lower().endswith(".pdf")
        }
        for f in unique_pdfs.values():
            src = base / "downloads" / f["diskDir"] / f["diskName"]
            if not src.exists():
                continue
            stem = stem_of(f["diskName"])
            if target.text_naming == "module":
                derived = f"{f['diskDir']}_{stem}"
            elif target.text_naming == "slug":
                derived = target.text_overrides.get(stem, text_slug(stem))
            else:
                derived = text_underscore(stem)
            existing = (
                idx.texts.get(norm_key(stem))
                or idx.texts.get(norm_key(derived))
                or idx.texts.get(norm_key(f"{f['diskDir']}_{stem}"))
                or idx.texts.get(norm_key(text_slug(stem)))
                or idx.texts.get(norm_key(text_underscore(stem)))
            )
            out_stem = existing or derived
            out_name = f"{out_stem}.txt"
            idx.texts[norm_key(out_stem)] = out_stem
            text_names.append(out_name)
            txt_dest = base / "text" / out_name
            txt_dest.parent.mkdir(parents=True, exist_ok=True)
            try:
                subprocess.run(
                    ["pdftotext", "-layout", str(src), str(txt_dest)],
                    check=True,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
            except (OSError, subprocess.CalledProcessError) as exc:
                print(f"    ! pdftotext {f['diskName']}: {exc}")

    # ---- embedded images in page bodies
    if not diff_only:
        for p in pages:
            p_dir = posixpath.dirname(p["diskFile"])
            for fid in re.findall(r"/files/(\d+)/preview", str(p.get("body") or "")):
                known = idx.by_name.get(norm_key(f"vp-howto-{fid}"))
                if known:
                    img_dest = base / "downloads" / known["dir"] / known["name"]
                else:
                    img_dest = base / "downloads" / p_dir / f"vp-howto-{fid}.png"
                if img_dest.exists():
                    continue
                status, buf = client.get_bytes(f"{client.files_base}/{fid}/download?download_frd=1")
                if status == 200:
                    write_bytes(img_dest, buf)

    # ---- course home
    if not diff_only and isinstance(front_page, dict) and front_page.get("body"):
        home_md = html_to_markdown(front_page["body"])
        write_text(
            base / "pages" / "course-home.md",
            f"# {course.get('name', target.key)} — Course Home (raw)\n\n```\n{home_md}\n```\n",
        )

    # ---- assignments
    if not diff_only:
        for a in assignments:
            a_name = str(a.get("name") or "assignment")
            content = "\n".join(
                [
                    f"# {a_name.strip()}",
                    "",
                    f"- Due: {a.get('due_at') or '?'}",
                    f"- Points: {a.get('points_possible') if a.get('points_possible') is not None else '?'}",
                    f"- URL: {a.get('html_url') or ''}",
                    "",
                    html_to_markdown(a.get("description")),
                ]
            ) + "\n"
            write_text(base / "assignments" / f"{assignment_file(a_name)}.md", content)

    external_urls = [
        {
            "external_url": it.get("external_url") or it.get("url"),
            "module": m.get("name"),
            "title": it.get("title"),
        }
        for m in modules
        for it in (m.get("items") or [])
        if it.get("type") == "ExternalUrl"
    ]

    manifest = {
        **(idx.prev or {}),
        "canvasId": cid,
        "course": course.get("name"),
        "courseCode": course.get("course_code"),
        "timeZone": course.get("time_zone") or "Europe/Amsterdam",
        "scrapedAt": _iso_now_ms(),
        "tabs": tabs,
        "modules": modules,
        "folders": folders,
        "files": files,
        "filesSource": "module-items+announcement-attachments+folder-files"
        if include_folder_files
        else "module-items+announcement-attachments",
        "pages": pages,
        "assignments": assignments,
        "announcements": announcements,
        "quizzes": quizzes,
        "calendarEvents": calendar_events,
        "externalUrls": external_urls,
    }

    return {
        "manifest": manifest,
        "filesIndex": files_index,
        "pagesIndex": pages_index,
        "prev": idx.prev,
        "stats": {
            "files": len(files),
            "pages": len(pages),
            "downloaded": downloaded,
            "locked": locked_count,
            "text": len(text_names),
        },
    }


def sync_courses(
    root: Path,
    client: CanvasClient,
    *,
    filters: list[str] | None = None,
    config_path: Path | None = None,
    diff_only: bool = False,
    extract_text: bool = True,
    include_folder_files: bool = False,
) -> list[dict[str, Any]]:
    """Sync all discovered courses under root and return per-course results."""
    targets = discover_courses(root, filters=filters, config_path=config_path)
    if not targets:
        raise SystemExit(
            f"no Canvas courses found under {root}; add canvas.toml or run 'tue canvas init {root}'"
        )

    results: list[dict[str, Any]] = []
    for target in targets:
        print(f"\n=== {target.key} ({target.id})")
        res = scrape_course(
            target,
            root,
            client,
            diff_only=diff_only,
            extract_text=extract_text,
            include_folder_files=include_folder_files,
        )
        diffs = diff_manifests(res["prev"], res["manifest"])
        for line in diffs:
            print(f"  {line}")
        if not diff_only:
            base = root / target.key / "canvas"
            write_json_manifest(base / "canvas-manifest.json", res["manifest"])
            write_json_raw(base / "files-index.json", res["filesIndex"])
            write_json_raw(base / "pages-index.json", res["pagesIndex"])
            st = res["stats"]
            print(
                f"  wrote: {st['files']} file records, {st['pages']} pages, {st['text']} text extractions; "
                f"{st['downloaded']} downloaded, {st['locked']} locked"
            )
        results.append({"target": target, "diffs": diffs, "stats": res["stats"]})
    print("\ndone.")
    return results


def init_courses(root: Path, client: CanvasClient, *, term_filter: str | None = None) -> Path:
    """Query active Canvas courses and write root/canvas.toml."""
    courses = client.list_active_courses()
    if term_filter:
        tf = term_filter.lower()
        courses = [
            c for c in courses if tf in str((c.get("term") or {}).get("name") or "").lower()
        ]
    if not courses:
        raise SystemExit("no matching active Canvas courses found")

    lines = ["# Generated by tue canvas init", ""]
    for c in sorted(courses, key=lambda x: str(x.get("course_code") or x.get("name") or "")):
        code = str(c.get("course_code") or c.get("name") or c.get("id"))
        key = slug(code)
        lines.append("[[courses]]")
        lines.append(f'key = "{key}"')
        lines.append(f"id = {int(c['id'])}")
        lines.append('text_naming = "underscore"')
        lines.append("")

    cfg_path = root / "canvas.toml"
    write_text(cfg_path, "\n".join(lines))
    print(f"wrote {cfg_path} ({len(courses)} courses)")
    return cfg_path
