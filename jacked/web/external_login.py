"""Start an isolated provider CLI sign-in and drain its output.

Grok opens its device link itself. Where available the BROWSER helper
directs that launch into the account profile. The watcher only takes over
if Grok reports that it could not open a browser. Other providers use
the watcher to open the URL and relay separate device codes.

The device URL can carry the one-time user code. It is never logged.

A watcher thread reads the CLI output to its end, so a chatty CLI never
blocks on a full pipe. When the CLI exits, the watcher reports the outcome to
the caller, which imports the new login. A login that runs longer than the
device code lives is stopped.

"""

from __future__ import annotations

import logging
import os
import re
import shlex
import subprocess
import sys
import threading
from pathlib import Path
from typing import Callable, Mapping, Optional, Sequence

from jacked.findbin import build_cli_env, cli_exec_argv, find_bin
from jacked.public_errors import PublicError
from jacked.web.browser_launch import profile_dir_for
from jacked.winproc import NO_WINDOW

logger = logging.getLogger(__name__)

_LOGIN_ARGS = {
    "codex": ("login", "--device-auth"),
    "grok": ("login", "--device-auth"),
    "antigravity": ("login",),
}
_LOGIN_BINS = {
    "antigravity": "agy",
}
# ANSI color sequences. Codex wraps its URL in them, and an escape kept in the
# match makes the URL invalid.
_ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")
_URL_RE = re.compile(r"https://[^\s\"'<>\x1b]+")
# Codex prints a standalone uppercase device code line (e.g. 2A1D-EFVFL)
# right after the verification URL. Never log matched user codes.
_DEVICE_CODE_RE = re.compile(r"^[A-Z0-9]{3,6}-[A-Z0-9]{3,6}$")
# xAI device codes expire after 15 minutes. The watcher stops a login that
# runs longer, with one minute of margin for a slow final poll.
LOGIN_TIMEOUT_SECONDS = 16 * 60
# After the end of the output, how long the CLI gets to exit.
_EXIT_GRACE_SECONDS = 30

# Outcomes that ``on_exit`` receives.
SIGNED_IN = "signed_in"
FAILED = "failed"
TIMED_OUT = "timed_out"
NO_BROWSER = "no_browser"

# The one live login process of each provider. A second sign-in would write
# the same credential file, so it is refused while the first one is
# registered: from its start until its watcher has handled the result
# (``on_exit``), not only while the CLI process runs.
_live_logins: dict[str, subprocess.Popen] = {}
_live_lock = threading.Lock()


class LoginStartError(PublicError):
    """The provider login could not be started.

    Every message is authored text that is safe to show a dashboard client.
    """


class LoginInProgressError(LoginStartError):
    """A sign-in for this provider is still running."""


def login_running(provider: str) -> bool:
    """True while a sign-in that jacked started for ``provider`` is registered.

    The CLI can have exited while the watcher still stores its login. The
    sign-in counts as running until that is done.

    >>> login_running("nobody")
    False
    """
    with _live_lock:
        return provider in _live_logins


def _write_opener(profile_dir: Path) -> Optional[Path]:
    """Write a ``$BROWSER`` program that opens its ``$1`` in ``profile_dir``.

    Returns None on Windows, where a ``sh`` script cannot run.
    """
    if os.name == "nt":
        return None
    profile_dir.mkdir(parents=True, exist_ok=True)
    try:
        profile_dir.chmod(0o700)
    except OSError:
        pass
    script = profile_dir / ".jacked-open-url"
    body = (
        "#!/bin/sh\n"
        f"exec {shlex.quote(sys.executable)} -m jacked.web.profile_opener "
        f"{shlex.quote(str(profile_dir))} \"$1\"\n"
    )
    script.write_text(body, encoding="utf-8")
    try:
        script.chmod(0o700)
    except OSError:
        pass
    return script


def _first_url(line: str) -> Optional[str]:
    """The first https URL in ``line``, with ANSI color codes removed.

    >>> _first_url("  \\x1b[94mhttps://auth.openai.com/codex/device\\x1b[0m")
    'https://auth.openai.com/codex/device'
    >>> _first_url("no link here") is None
    True
    """
    match = _URL_RE.search(_ANSI_RE.sub("", line))
    return match.group(0) if match else None


def _extract_device_code(line: str) -> Optional[str]:
    """Return a standalone device-auth user code from ``line``, or None.

    >>> _extract_device_code("   \\x1b[94m2A1D-EFVFL\\x1b[0m\\n")
    '2A1D-EFVFL'
    >>> _extract_device_code("Enter this one-time code") is None
    True
    """
    clean = _ANSI_RE.sub("", line).strip()
    match = _DEVICE_CODE_RE.match(clean)
    return match.group(0) if match else None


def _user_code_in_url(url: Optional[str]) -> Optional[str]:
    """The ``user_code`` query value when it is a device code, else None.

    Grok prints the code inside the device URL. Codex prints it on its own line.

    >>> _user_code_in_url("https://accounts.x.ai/oauth2/device?user_code=ABCD-EFGH")
    'ABCD-EFGH'
    >>> _user_code_in_url("https://auth.openai.com/codex/device") is None
    True
    >>> _user_code_in_url("https://accounts.x.ai/oauth2/device?user_code=not-a-code") is None
    True
    """
    if not url:
        return None
    from urllib.parse import parse_qs, urlsplit

    raw = (parse_qs(urlsplit(url).query).get("user_code") or [None])[0]
    if raw and _DEVICE_CODE_RE.match(raw):
        return raw
    return None


def _report_code(on_code, url: str, code: str) -> None:
    """Hand a device code to the dashboard. A bad callback does not kill the sign-in."""
    try:
        on_code(url, code)
    except Exception as exc:
        logger.debug("Provider login code callback failed: %s", type(exc).__name__)


def _watch_for_url(
    proc,
    account: dict,
    db,
    *,
    on_code: Optional[Callable[[str, str], None]] = None,
) -> bool:
    """Read the CLI output to its end. Open the first https URL in the profile.

    The output is read until the CLI closes it, so a CLI that prints more
    lines never blocks on a full pipe. Returns False when a URL was printed
    and no browser could open it, else True. If ``on_code`` is given, the
    first standalone device code printed after the URL is passed to it once.
    """
    from jacked.web.browser_launch import open_auth_url

    opened = False
    cli_opens = account.get("provider") == "grok"
    opened_url: Optional[str] = None
    code_sent = False
    usable = True
    stream = proc.stdout
    try:
        while stream is not None:
            line = stream.readline()
            if not line:
                # End of output. readline() returns "" at once from here on,
                # so a loop that waits for poll() would spin a core.
                break
            if opened:
                if on_code is not None and not code_sent:
                    code = _extract_device_code(line)
                    if code is not None:
                        code_sent = True
                        _report_code(on_code, opened_url or "", code)
                continue
            if cli_opens and "could not open browser automatically" in line.lower():
                cli_opens = False
            opened_url = opened_url or _first_url(line)
            if on_code is not None and not code_sent and opened_url:
                embedded = _user_code_in_url(opened_url)
                if embedded:
                    code_sent = True
                    _report_code(on_code, opened_url, embedded)
            if not opened_url or cli_opens:
                continue
            opened = True
            result = open_auth_url(opened_url, account, db)
            if getattr(result, "mode", None) == "manual":
                # Nobody can see the URL, so the sign-in cannot finish.
                usable = False
                _stop(proc)
                continue
            logger.info(
                "Opened %s sign-in in the account browser profile",
                account.get("provider") or "?",
            )
    except Exception:
        logger.debug("Provider login URL watch failed", exc_info=True)
    return usable


def _stop(proc) -> None:
    """Stop the login process that jacked started (by its own handle)."""
    try:
        if proc.poll() is None:
            proc.kill()
    except OSError:
        logger.debug("Could not stop a provider login", exc_info=True)


def _watch_login(
    proc,
    account: dict,
    db,
    provider: str,
    on_exit,
    *,
    on_code: Optional[Callable[[str, str], None]] = None,
    code_ready: Optional[threading.Event] = None,
) -> None:
    """Follow one login process to its end, then report how it ended.

    A timer stops the process after ``LOGIN_TIMEOUT_SECONDS``. ``on_exit``
    gets one of SIGNED_IN, FAILED, TIMED_OUT or NO_BROWSER. The process stays
    registered as the live login until ``on_exit`` returns, so a new sign-in
    cannot start while the result is imported.
    """
    timed_out = threading.Event()

    def _expire() -> None:
        timed_out.set()
        _stop(proc)

    timer = threading.Timer(LOGIN_TIMEOUT_SECONDS, _expire)
    timer.daemon = True
    timer.start()
    try:
        usable = _watch_for_url(proc, account, db, on_code=on_code)
        if code_ready is not None:
            code_ready.set()
        try:
            code = proc.wait(timeout=_EXIT_GRACE_SECONDS)
        except subprocess.TimeoutExpired:
            _stop(proc)
            code = proc.wait()
    finally:
        if code_ready is not None:
            code_ready.set()
        timer.cancel()
    if not usable:
        outcome = NO_BROWSER
    elif timed_out.is_set():
        outcome = TIMED_OUT
    else:
        outcome = SIGNED_IN if code == 0 else FAILED
    logger.info("%s sign-in ended: %s", provider, outcome)
    try:
        if on_exit is not None:
            on_exit(outcome)
    except Exception:
        logger.warning("Handling the end of the %s sign-in failed", provider, exc_info=True)
    finally:
        with _live_lock:
            if _live_logins.get(provider) is proc:
                del _live_logins[provider]


def start_provider_login(
    provider: str,
    account: dict,
    db,
    *,
    env: Optional[Mapping[str, str]] = None,
    binary: Optional[str] = None,
    prepare: Optional[Callable[[], tuple[Mapping[str, str], Sequence[str]]]] = None,
    on_exit: Optional[Callable[[str], None]] = None,
    on_code: Optional[Callable[[str, str], None]] = None,
    wait_for_code_seconds: float = 0.0,
) -> dict:
    """Start the ``provider`` CLI sign-in and aim its browser at this account's profile.

    Returns at once. The CLI keeps running until the user finishes the
    sign-in, or until ``LOGIN_TIMEOUT_SECONDS``. Only one sign-in for each
    provider runs at a time.

    ``prepare`` runs after the check for a running sign-in and before the
    start. It returns more environment values and more CLI arguments, for
    example an isolated home for the new login. ``on_exit`` gets the outcome
    (``SIGNED_IN``, ``FAILED``, ``TIMED_OUT`` or ``NO_BROWSER``) on the
    watcher thread.

    Raises ``LoginInProgressError`` when a sign-in for ``provider`` still
    runs. Raises ``LoginStartError`` when the provider has no CLI sign-in that
    jacked can open, or when its CLI is not installed.
    """
    provider_name = (provider or "").strip().lower()
    login_args = _LOGIN_ARGS.get(provider_name)
    if login_args is None:
        raise LoginStartError(f"jacked cannot open a {provider} sign-in in a browser profile.")

    # find_bin applies the trusted-path rule to every off-PATH candidate and
    # skips a match in an unlisted current folder on Windows.
    resolved = binary or find_bin(_LOGIN_BINS.get(provider_name, provider_name))
    if not resolved:
        raise LoginStartError(
            f"The {provider_name} CLI is not installed. Install it, then try again."
        )

    target = {**account, "provider": provider_name}
    profile_dir = profile_dir_for(target)
    if profile_dir is None:
        raise LoginStartError(
            "This account has no email, so jacked has no profile to keep the sign-in in."
        )

    run_env = dict(env if env is not None else os.environ)
    with _live_lock:
        if provider_name in _live_logins:
            raise LoginInProgressError(
                f"A {provider_name.capitalize()} sign-in is already open. Finish it or "
                "wait for it to end, then try again."
            )
        extra_args: Sequence[str] = ()
        if prepare is not None:
            extra_env, extra_args = prepare()
            run_env.update(extra_env)
        if provider_name == "grok":
            # GROK_AUTH_PATH overrides the isolated GROK_HOME on newer builds.
            run_env.pop("GROK_AUTH_PATH", None)
            run_env.pop("XAI_API_KEY", None)
        opener = _write_opener(profile_dir)
        if opener is not None:
            run_env["BROWSER"] = str(opener)
        try:
            proc = subprocess.Popen(  # noqa: S603 - argv is the resolved CLI plus fixed login args
                cli_exec_argv(resolved, *login_args, *extra_args),
                env=build_cli_env(resolved, run_env),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
                start_new_session=True,
                creationflags=NO_WINDOW,
            )
        except OSError as exc:
            raise LoginStartError(
                f"Could not start {provider_name} CLI ({type(exc).__name__})."
            ) from exc
        _live_logins[provider_name] = proc
    captured_code: dict[str, Optional[str]] = {"url": None, "code": None}
    code_ready = threading.Event() if wait_for_code_seconds > 0 else None

    def _handle_code(url: str, code: str) -> None:
        captured_code["url"] = url
        captured_code["code"] = code
        if code_ready is not None:
            code_ready.set()
        if on_code is not None:
            on_code(url, code)

    code_cb = _handle_code if (on_code is not None or code_ready is not None) else None
    try:
        threading.Thread(
            target=_watch_login,
            args=(proc, target, db, provider_name, on_exit),
            kwargs={"on_code": code_cb, "code_ready": code_ready},
            daemon=True,
            name=f"jacked-{provider_name}-login",
        ).start()
    except RuntimeError:
        # Without a watcher nobody removes the registration, and every later
        # sign-in for this provider would be refused.
        _stop(proc)
        with _live_lock:
            if _live_logins.get(provider_name) is proc:
                del _live_logins[provider_name]
        raise LoginStartError(
            f"jacked could not follow the {provider_name.capitalize()} sign-in. Try again."
        ) from None
    if code_ready is not None:
        code_ready.wait(timeout=wait_for_code_seconds)
    logger.info("Started %s sign-in (pid %s)", provider_name, proc.pid)
    result = {
        "profile_login": True,
        "provider": provider_name,
        "message": (
            f"The {provider_name.capitalize()} sign-in opened in this account's browser "
            "profile. Finish the sign-in there. jacked adds the account when the "
            "sign-in is done."
        ),
    }
    if provider_name == "grok":
        result["message"] = (
            "Finish signing in through Grok in your browser. "
            "jacked will connect the account automatically."
        )
    if captured_code["url"]:
        result["verification_url"] = captured_code["url"]
    if captured_code["code"]:
        result["user_code"] = captured_code["code"]
    return result
