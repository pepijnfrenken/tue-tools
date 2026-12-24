# Changelog

All notable changes to this project will be documented in this file.

## [0.1.0] - 2026-12-24

### Added
- Shared `tue_tools.auth` package with credential lookup (`~/.config/tue-tools/creds` and legacy `~/.config/tue-vpn/creds` fallback), atomic `0600` secret storage, RFC 6238 TOTP (base32 and `otpauth://`), Obscura CDP / Playwright Chromium browser launcher, and reusable Microsoft Entra ID login state machine.
- `tue_tools.vpn` (`tue vpn`) for headless TU/e eduVPN OAuth PKCE authentication, rotating refresh tokens, WireGuard key management, IP-only DNS filtering, and `wireproxy` config generation.
- `tue_tools.canvas` (`tue canvas`) for headless Canvas SSO cookie caching, RFC 5988 pagination, course discovery (`canvas.toml` or existing manifests), idempotent downloads, `_locked/` stub sweeping, Markdown page/assignment conversion, `pdftotext -layout` extraction, and manifest diffing.
- CLI entrypoints `tue`, `tue-canvas`, and `tue-vpn-cli`.
- Offline pytest suite covering auth, VPN helpers, Canvas indexing/diffing, course discovery, and idempotent syncing.
