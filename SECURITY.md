# Security Policy

## Local Secret Handling

`tue-tools` runs entirely locally and does not send telemetry or store credentials on third-party servers.

- Credential, cookie, OAuth token, and WireGuard files are written atomically with mode `0600` inside `0700` parent directories.
- Debug mode (`--debug` / `TUE_AUTH_DEBUG=1`) logs page hosts, headings, and boolean form flags only — never passwords, TOTP seeds, generated codes, OAuth tokens, or cookie values.
- Keep `creds`, `canvas-cookies.json`, `token.json`, `wg.key`, and generated `.conf` files out of version control (all are listed in `.gitignore`).

## Reporting a Vulnerability

If you find a security issue (e.g. secret leakage, overly broad file permissions, cookie exfiltration, or unsafe redirects), please do **not** open a public issue with exploit details.

Instead, report it privately via GitHub Security Advisories on the repository or email the maintainer listed in `pyproject.toml`. Include reproduction steps and affected versions.
