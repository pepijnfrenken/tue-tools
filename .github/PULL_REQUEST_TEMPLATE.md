## Summary
<!-- Brief description of the change. -->

## Checklist
- [ ] `uv run pytest -v` passes
- [ ] `uvx ruff check src tests` passes
- [ ] Subpackage boundaries preserved (`auth` stays service-agnostic; `vpn` and `canvas` do not import each other)
- [ ] No credentials, tokens, cookies, personal paths/course IDs, or copyrighted course files included
