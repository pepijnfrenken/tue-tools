"""Command-line interface for tue-tools (`tue`, `tue-canvas`, `tue-vpn-cli`)."""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Sequence
from pathlib import Path

from tue_tools.auth import default_config_dir
from tue_tools.canvas import CanvasClient, get_canvas_cookie_header, init_courses, sync_courses
from tue_tools.vpn import run_vpn


def _add_auth_flags(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--login", action="store_true", help="force fresh headless Entra ID login")
    parser.add_argument(
        "--browser",
        choices=("auto", "obscura", "chromium"),
        default="auto",
        help="browser engine for headless SSO (default: auto)",
    )
    parser.add_argument("--obscura", default=None, metavar="PATH", help="explicit Obscura binary path")
    parser.add_argument("--creds", default=None, metavar="PATH", help="path to credentials file (mode 600)")
    parser.add_argument("--timeout", type=int, default=None, help="login timeout in seconds")
    parser.add_argument("--debug", action="store_true", help="print SSO view transitions (never secrets)")


def _add_vpn_flags(parser: argparse.ArgumentParser) -> None:
    _add_auth_flags(parser)
    parser.add_argument("--profile", default=None, help="eduVPN profile ID (default: TUE_VPN_PROFILE or student-split)")
    parser.add_argument("--out", default=None, metavar="PATH", help="output wireproxy config path")
    parser.add_argument("--socks", default=None, metavar="ADDR", help="SOCKS5 bind address (default: 127.0.0.1:25344)")
    parser.add_argument("--service", default=None, help="systemd user service to restart")
    parser.add_argument("--no-restart", action="store_true", help="do not restart systemd user service")


def _add_canvas_sync_flags(parser: argparse.ArgumentParser) -> None:
    _add_auth_flags(parser)
    parser.add_argument("root", nargs="?", default=".", help="quarter root folder containing course dirs (default: .)")
    parser.add_argument("courses", nargs="*", help="optional course directory prefix filters")
    parser.add_argument("--diff", action="store_true", help="report manifest drift only; write nothing")
    parser.add_argument("--cdp", default=None, metavar="URL", help="reuse cookies from a running browser CDP URL")
    parser.add_argument("--config", default=None, metavar="PATH", help="path to canvas.toml course config")
    parser.add_argument("--no-text", action="store_true", help="skip pdftotext PDF extraction")
    parser.add_argument(
        "--include-folder-files",
        action="store_true",
        help="also ingest files from /courses/:id/files not listed in modules",
    )


def _cookie_header_from_args(args: argparse.Namespace) -> str:
    return get_canvas_cookie_header(
        force_login=args.login,
        browser=args.browser,
        obscura_bin=args.obscura,
        creds_path=args.creds,
        cdp_url=getattr(args, "cdp", None),
        timeout=args.timeout,
        debug=args.debug,
    )


def _handle_vpn(args: argparse.Namespace) -> int:
    run_vpn(
        force_login=args.login,
        browser=args.browser,
        obscura_bin=args.obscura,
        creds_path=args.creds,
        out_path=args.out,
        socks_addr=args.socks,
        service=args.service,
        no_restart=args.no_restart,
        profile=args.profile,
        timeout=args.timeout,
        debug=args.debug,
    )
    return 0


def _handle_canvas_sync(args: argparse.Namespace) -> int:
    cookie = _cookie_header_from_args(args)
    client = CanvasClient(cookie)
    root = Path(args.root).expanduser().resolve()
    cfg = Path(args.config).expanduser().resolve() if args.config else None
    sync_courses(
        root,
        client,
        filters=list(args.courses) or None,
        config_path=cfg,
        diff_only=args.diff,
        extract_text=not args.no_text,
        include_folder_files=args.include_folder_files,
    )
    return 0


def _handle_canvas_courses(args: argparse.Namespace) -> int:
    cookie = _cookie_header_from_args(args)
    client = CanvasClient(cookie)
    courses = client.list_active_courses()
    if args.json:
        print(json.dumps(courses, indent=2))
    else:
        for c in sorted(courses, key=lambda x: str(x.get("course_code") or x.get("name") or "")):
            term = (c.get("term") or {}).get("name") or ""
            print(f"{c.get('id')}\t{c.get('course_code') or ''}\t{c.get('name') or ''}\t{term}")
    return 0


def _handle_canvas_init(args: argparse.Namespace) -> int:
    cookie = _cookie_header_from_args(args)
    client = CanvasClient(cookie)
    root = Path(args.root).expanduser().resolve()
    init_courses(root, client, term_filter=args.term)
    return 0


def _handle_canvas_auth(args: argparse.Namespace) -> int:
    header = _cookie_header_from_args(args)
    if args.print_header:
        print(header)
    else:
        count = len([x for x in header.split(";") if x.strip()])
        print(f"canvas auth ok ({count} cookies cached in {default_config_dir() / 'canvas-cookies.json'})")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="tue", description="TU/e headless automation tools")
    sub = parser.add_subparsers(dest="command", required=True)

    vpn_p = sub.add_parser("vpn", help="refresh or fetch TU/e eduVPN WireGuard config for wireproxy")
    _add_vpn_flags(vpn_p)
    vpn_p.set_defaults(handler=_handle_vpn)

    canvas_p = sub.add_parser("canvas", help="authenticate and sync TU/e Canvas courses")
    canvas_sub = canvas_p.add_subparsers(dest="canvas_command", required=True)

    sync_p = canvas_sub.add_parser("sync", help="idempotently sync Canvas courses into course folders")
    _add_canvas_sync_flags(sync_p)
    sync_p.set_defaults(handler=_handle_canvas_sync)

    courses_p = canvas_sub.add_parser("courses", help="list active enrolled Canvas courses")
    _add_auth_flags(courses_p)
    courses_p.add_argument("--cdp", default=None, metavar="URL", help="reuse cookies from a running browser CDP URL")
    courses_p.add_argument("--json", action="store_true", help="output raw JSON")
    courses_p.set_defaults(handler=_handle_canvas_courses)

    init_p = canvas_sub.add_parser("init", help="generate canvas.toml from active Canvas courses")
    _add_auth_flags(init_p)
    init_p.add_argument("root", nargs="?", default=".", help="directory where canvas.toml will be written")
    init_p.add_argument("--cdp", default=None, metavar="URL", help="reuse cookies from a running browser CDP URL")
    init_p.add_argument("--term", default=None, help="filter courses by term name substring")
    init_p.set_defaults(handler=_handle_canvas_init)

    auth_p = canvas_sub.add_parser("auth", help="verify or refresh cached Canvas session cookies")
    _add_auth_flags(auth_p)
    auth_p.add_argument("--cdp", default=None, metavar="URL", help="reuse cookies from a running browser CDP URL")
    auth_p.add_argument("--print-header", action="store_true", help="print Cookie header to stdout")
    auth_p.set_defaults(handler=_handle_canvas_auth)

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.handler(args))


def vpn_main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="tue-vpn-cli", description="TU/e eduVPN WireGuard renewal")
    _add_vpn_flags(parser)
    args = parser.parse_args(argv)
    return _handle_vpn(args)


def canvas_main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="tue-canvas", description="TU/e Canvas course sync")
    canvas_sub = parser.add_subparsers(dest="canvas_command", required=True)

    sync_p = canvas_sub.add_parser("sync", help="idempotently sync Canvas courses into course folders")
    _add_canvas_sync_flags(sync_p)
    sync_p.set_defaults(handler=_handle_canvas_sync)

    courses_p = canvas_sub.add_parser("courses", help="list active enrolled Canvas courses")
    _add_auth_flags(courses_p)
    courses_p.add_argument("--cdp", default=None, metavar="URL", help="reuse cookies from a running browser CDP URL")
    courses_p.add_argument("--json", action="store_true", help="output raw JSON")
    courses_p.set_defaults(handler=_handle_canvas_courses)

    init_p = canvas_sub.add_parser("init", help="generate canvas.toml from active Canvas courses")
    _add_auth_flags(init_p)
    init_p.add_argument("root", nargs="?", default=".", help="directory where canvas.toml will be written")
    init_p.add_argument("--cdp", default=None, metavar="URL", help="reuse cookies from a running browser CDP URL")
    init_p.add_argument("--term", default=None, help="filter courses by term name substring")
    init_p.set_defaults(handler=_handle_canvas_init)

    auth_p = canvas_sub.add_parser("auth", help="verify or refresh cached Canvas session cookies")
    _add_auth_flags(auth_p)
    auth_p.add_argument("--cdp", default=None, metavar="URL", help="reuse cookies from a running browser CDP URL")
    auth_p.add_argument("--print-header", action="store_true", help="print Cookie header to stdout")
    auth_p.set_defaults(handler=_handle_canvas_auth)

    args = parser.parse_args(argv)
    return int(args.handler(args))


if __name__ == "__main__":
    sys.exit(main())
