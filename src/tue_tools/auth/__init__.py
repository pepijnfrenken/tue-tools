"""Shared TU/e Microsoft Entra ID + TOTP authentication and browser helpers."""

from .browser import open_browser, resolve_browser
from .creds import default_config_dir, find_creds_path, load_creds, totp, write_secret
from .entra import VIEW_JS, entra_login

__all__ = [
    "VIEW_JS",
    "default_config_dir",
    "entra_login",
    "find_creds_path",
    "load_creds",
    "open_browser",
    "resolve_browser",
    "totp",
    "write_secret",
]
