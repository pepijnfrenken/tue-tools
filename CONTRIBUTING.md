# Contributing to tue-tools

Thanks for contributing! Please keep changes small, focused, and easy to review.

## Local Development

```bash
uv sync
uv run pytest -v
uvx ruff check src tests
```

All tests run offline with mocked HTTP clients and temporary directories.

## Architecture Rules

`tue-tools` is structured so each subpackage can stand alone or be extracted into its own repository later:

- **`tue_tools.auth`** must stay service-agnostic (no eduVPN or Canvas imports).
- **`tue_tools.vpn`** and **`tue_tools.canvas`** may depend on `tue_tools.auth`, never on each other.
- **`tue_tools.cli`** wires user-facing commands and flags.

### Adding a New TU/e Service

1. Create `src/tue_tools/<service>/` with its own `__init__.py`.
2. Reuse `tue_tools.auth.entra_login` (plus `extra_step` / `is_done` hooks) instead of duplicating browser or TOTP code.
3. Add a subcommand in `src/tue_tools/cli.py`.
4. Add offline unit tests in `tests/test_<service>.py`.

## Pull Request Hygiene

- **Never commit** credentials, TOTP seeds, cookies, OAuth tokens, WireGuard keys/configs, personal absolute paths, personal course IDs/codes, or copyrighted course materials (PDFs, slides, exam files).
- Debug logging must never print passwords, TOTP secrets, tokens, or cookie values.
- Keep `tue_tools.canvas.index` naming and JSON formatting idempotent for existing archives.
- Make sure `uv run pytest -v` and `uvx ruff check src tests` pass before opening a PR.
