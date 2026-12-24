"""Reusable Microsoft Entra ID + TOTP Playwright login state machine."""

from __future__ import annotations

import contextlib
import os
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from .browser import open_browser
from .creds import load_creds, totp

# Which Microsoft Entra / SSO view is showing. Entra keeps hidden inputs of
# other views in the DOM, so its heading is the reliable signal.
VIEW_JS = r"""() => {
  const text = sel => ((document.querySelector(sel) || {}).innerText || '').trim();
  const approve = [...document.querySelectorAll('button, input[type=submit], a, [role=button], body *')]
    .find(b => /^\s*(approve|allow|toestaan|goedkeuren)\s*$/i.test(b.value || b.innerText || ''));
  if (approve && !approve.id) approve.id = 'tue-tools-approve';
  return {
    host: location.host,
    path: location.pathname,
    header: text('#loginHeader') || text('[role=heading]'),
    error: ['#usernameError', '#passwordError', '#idSpan_SAOTCC_Error_OTC', '#iOTCError'].map(text).find(Boolean) || '',
    loginfmt: !!document.querySelector('input[name=loginfmt]'),
    otc: !!document.querySelector('input[name=otc]'),
    phoneAppOtp: !!document.querySelector('[data-value=PhoneAppOTP]'),
    otherWay: !!document.querySelector('#signInAnotherWay'),
    approve: approve ? '#' + approve.id : '',
  };
}"""

ClickFn = Callable[[str], None]
FillFn = Callable[[str, str], None]
OnceFn = Callable[[str, Callable[[], Any]], None]
ExtraStepFn = Callable[[Any, dict[str, Any], OnceFn, ClickFn, FillFn], bool]
OnPageSetupFn = Callable[[Any, Any], None]
IsDoneFn = Callable[[Any, Any, dict[str, Any]], Any]


def _debug_enabled(explicit: bool = False) -> bool:
    return bool(explicit or os.environ.get("TUE_AUTH_DEBUG") or os.environ.get("TUE_VPN_DEBUG"))


def entra_login(
    start_url: str,
    is_done: IsDoneFn,
    *,
    extra_step: ExtraStepFn | None = None,
    on_page_setup: OnPageSetupFn | None = None,
    creds_path: Path | str | None = None,
    browser: str = "auto",
    obscura_bin: str | None = None,
    timeout: int | None = None,
    debug: bool = False,
    wait_until: str = "load",
    poll_interval: float = 1.0,
) -> Any:
    """Drive a TU/e Microsoft Entra ID + TOTP login and return is_done()'s truthy result."""
    user, pw, seed = load_creds(creds_path)
    use_debug = _debug_enabled(debug)
    max_wait = timeout if timeout is not None else int(os.environ.get("TUE_VPN_TIMEOUT", "120"))

    with open_browser(browser=browser, obscura_bin=obscura_bin) as (_b, ctx, page, engine):
        if use_debug:
            print(f"  browser engine: {engine}", file=sys.stderr)
        if on_page_setup is not None:
            on_page_setup(page, ctx)
        with contextlib.suppress(Exception):
            page.goto(start_url, wait_until=wait_until, timeout=30000)

        acted: dict[str, str] = {}
        otp_step: int | None = None
        last_view: dict[str, Any] | None = None
        deadline = time.time() + max_wait

        def fill(sel: str, value: str) -> None:
            # DOM-level: Knockout's value bindings listen for input/change
            page.eval_on_selector(
                sel,
                """(e, v) => { e.focus(); e.value = v;
                    e.dispatchEvent(new Event('input', {bubbles: true}));
                    e.dispatchEvent(new Event('change', {bubbles: true})); }""",
                value,
            )

        def click(sel: str) -> None:
            page.eval_on_selector(sel, "e => e.click()")

        def once(view_name: str, action: Callable[[], Any]) -> None:
            # Act once per view; a view that persists after acting is an error.
            if acted.get(view_name) == page.url:
                return
            action()
            acted[view_name] = page.url

        while time.time() < deadline:
            try:
                view: dict[str, Any] = page.evaluate(VIEW_JS)
                if use_debug and view != last_view:
                    print("  view:", view, file=sys.stderr)
                    last_view = view

                done = is_done(page, ctx, view)
                if done:
                    return done

                header = str(view.get("header") or "").lower()
                if view.get("error") and acted:
                    raise SystemExit("login error: " + str(view["error"]))

                handled = False
                if extra_step is not None:
                    handled = bool(extra_step(page, view, once, click, fill))

                if not handled:
                    if view.get("otc"):
                        step = int(time.time()) // 30
                        if otp_step != step:  # one attempt per 30 s code window
                            fill("input[name=otc]", totp(seed))
                            click("#idSubmit_SAOTCC_Continue")
                            otp_step = step
                            acted["otc"] = page.url
                    elif view.get("phoneAppOtp"):
                        click("[data-value=PhoneAppOTP]")  # "use a verification code"
                    elif view.get("otherWay"):
                        click("#signInAnotherWay")  # push / number match -> code
                    elif header.startswith("enter password"):
                        once("pass", lambda: (fill("input[name=passwd]", pw), click("#idSIButton9")))
                    elif header.startswith("stay signed in"):
                        once("kmsi", lambda: click("#idBtn_Back"))  # "No"
                    elif header.startswith("sign in") and view.get("loginfmt"):
                        once("user", lambda: (fill("input[name=loginfmt]", user), click("#idSIButton9")))
            except SystemExit:
                raise
            except Exception as exc:  # noqa: BLE001 - Playwright/Obscura raises diverse transient nav errors
                # Re-check completion in case a navigation interrupted page.evaluate
                with contextlib.suppress(Exception):
                    done = is_done(page, ctx, {})
                    if done:
                        return done
                if use_debug:
                    msg = str(exc).splitlines()[0] if str(exc) else exc.__class__.__name__
                    print("  tick error:", msg, file=sys.stderr)
            time.sleep(poll_interval)

        # Final check before failing
        with contextlib.suppress(Exception):
            done = is_done(page, ctx, {})
            if done:
                return done

        if use_debug:
            try:
                print(page.evaluate("document.body.innerText"), file=sys.stderr)
            except Exception as exc:  # noqa: BLE001
                print("dump:", exc, file=sys.stderr)
        raise SystemExit(f"login did not finish; stuck at {page.url}")
