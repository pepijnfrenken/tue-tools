# tue-tools

Headless automation tools for Eindhoven University of Technology (TU/e), built around a shared Microsoft Entra ID + TOTP SSO driver.

- **`tue vpn`** — renews TU/e eduVPN WireGuard configs for `wireproxy` using OAuth PKCE + rotating refresh tokens.
- **`tue canvas`** — idempotently archives TU/e Canvas courses (files, pages, assignments, announcements, PDF text extraction, `_locked/` stub sweeping, manifest diffing) into local folders.

> Unofficial community project. Not affiliated with or endorsed by TU/e.

## Architecture

The package keeps strict internal boundaries so either tool can be extracted into its own repository later without refactoring:

```text
src/tue_tools/
├── auth/     # Shared Entra ID + TOTP state machine, credential loading, browser launcher
├── vpn/      # eduVPN OAuth + WireGuard/wireproxy config generator (depends only on auth)
├── canvas/   # Canvas REST client, cookie cache, idempotent sync engine (depends only on auth)
└── cli.py    # Entrypoints: `tue`, `tue-canvas`, `tue-vpn-cli`
```

## Requirements

- Python 3.10+
- [`uv`](https://docs.astral.sh/uv/) (recommended) or `pipx`
- Optional: `poppler-utils` (`pdftotext`) for PDF text extraction in `tue canvas sync`
- Optional: `wireguard-tools` (`wg`) for WireGuard key generation in `tue vpn`

## Install

```bash
uv tool install git+https://github.com/pepijnfrenken/tue-tools.git
# or from a local checkout:
uv tool install --editable .
```

If you plan to use the Playwright Chromium fallback (instead of Obscura), install Chromium once:

```bash
playwright install chromium
```

## Credentials

Create `~/.config/tue-tools/creds` with mode `0600` (existing `~/.config/tue-vpn/creds` is also detected automatically):

```sh
TUE_USER=you@tue.nl
TUE_PASS=your-password
TUE_TOTP_SECRET=BASE32SECRET   # raw base32 seed or otpauth:// URI
```

```bash
chmod 600 ~/.config/tue-tools/creds
```

All secret files (`creds`, `canvas-cookies.json`, `token.json`, `wg.key`, generated WireGuard configs) are written atomically with mode `0600`.

## Browser Backends

SSO login supports `--browser auto|obscura|chromium`:

- **`auto` (default):** uses [Obscura](https://github.com/h4ckf0r0day/obscura) if an executable binary is found (via `--obscura`, `$OBSCURA`, `~/src/obscura/target/release/obscura`, or `PATH`), otherwise falls back to Playwright headless Chromium.
- **`obscura`:** requires an Obscura build with CSS animation events (stock v0.2.9 stalls on Microsoft Entra ID's "Trying to sign you in" transition).
- **`chromium`:** uses Playwright's headless Chromium directly.

## Usage

### Canvas

```bash
# List active enrolled courses and their IDs/terms
tue canvas courses

# Generate canvas.toml for a folder (optionally filtered by term substring)
tue canvas init ~/courses/2026-q2 --term Q2

# Preview drift without writing anything
tue canvas sync ~/courses/2026-q2 --diff

# Sync all courses in the folder (idempotent)
tue canvas sync ~/courses/2026-q2

# Sync a subset by course folder prefix
tue canvas sync ~/courses/2026-q2 COURSE1 COURSE2

# Include files listed only under /courses/:id/files (outside modules)
tue canvas sync ~/courses/2026-q2 --include-folder-files

# Verify or refresh cached Canvas session cookies
tue canvas auth
```

Cached Canvas cookies live at `~/.config/tue-tools/canvas-cookies.json` (`0600`) and are reused automatically until `/api/v1/users/self` rejects them. Pass `--cdp http://127.0.0.1:9222` to read cookies from an already-running browser instead of launching headless SSO.

#### Course Discovery & `canvas.toml`

`tue canvas sync <ROOT>` discovers courses from:
1. `--config <PATH>`, `<ROOT>/.tools/canvas.toml`, or `<ROOT>/canvas.toml`, or
2. Existing `<ROOT>/*/canvas/canvas-manifest.json` files (reading `canvasId` from each manifest).

Example `canvas.toml`:

```toml
[[courses]]
key = "COURSE1-EXAMPLE"
id = 12345
text_naming = "underscore" # "underscore" | "module" | "slug"

# Optional manual PDF stem overrides when text_naming = "slug"
# [courses.text_overrides]
# original_stem = "custom-name"
```

#### Output Layout

```text
<ROOT>/<COURSE>/canvas/
├── canvas-manifest.json   # Full Canvas API payload (sorted keys, ASCII-escaped)
├── files-index.json       # One row per scraped file (module or announcement attachment)
├── pages-index.json       # One row per Canvas page
├── downloads/
│   ├── <module>/          # Unlocked files
│   └── _locked/<module>/  # Metadata JSON stubs for locked files (swept once unlocked)
├── pages/
│   ├── course-home.md
│   └── <module>/<url>.md
├── assignments/<name>.md
└── text/<name>.txt        # pdftotext -layout output for each PDF
```

### eduVPN

```bash
tue vpn                     # refresh OAuth token, or log in headlessly if expired
tue vpn --login             # force fresh headless Entra ID login
tue vpn --no-restart        # write wireproxy config without restarting systemd unit
tue vpn --out ./wg.conf     # override output path
tue vpn --browser chromium  # use Playwright Chromium instead of Obscura
```

## Environment Variables

| Variable | Default | Purpose |
|---|---|---|
| `TUE_TOOLS_DIR` | `~/.config/tue-tools` | Base config and cache directory |
| `TUE_CREDS` | `$TUE_TOOLS_DIR/creds` (fallback `~/.config/tue-vpn/creds`) | Credentials file path |
| `TUE_CANVAS_COOKIES` | `$TUE_TOOLS_DIR/canvas-cookies.json` | Cached Canvas cookie JSON |
| `TUE_VPN_DIR` | `~/.config/tue-vpn` | eduVPN state dir (`token.json`, `wg.key`) |
| `TUE_VPN_OUT` | `~/.config/tue-vpn/wireproxy.conf` | Generated wireproxy config path |
| `TUE_VPN_SOCKS` | `127.0.0.1:25344` | SOCKS5 bind address in generated config |
| `TUE_VPN_SERVICE` | `wireproxy-tue` | User systemd service to restart (empty disables) |
| `TUE_VPN_PROFILE` | `student-split` | eduVPN profile ID (empty picks first available) |
| `OBSCURA` | `~/src/obscura/target/release/obscura` | Explicit Obscura binary path |
| `TUE_AUTH_DEBUG` | unset | Log SSO view transitions (never prints secrets) |

## Security & Privacy

See [SECURITY.md](SECURITY.md) for local secret handling and vulnerability reporting. Never commit `creds`, cookie caches, OAuth tokens, WireGuard keys, or copyrighted course files.

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md).

## License

[MIT](LICENSE)
