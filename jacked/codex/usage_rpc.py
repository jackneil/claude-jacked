"""Codex app-server usage protocol. Never echo provider bodies or request data."""

from __future__ import annotations

import asyncio
import json

from jacked.public_errors import PublicError

REAUTH = "Codex rejected this sign-in. Open the account menu and choose Re-auth."
REVOKED = (
    "Codex revoked this session. Choose Re-auth for this account. "
    "To switch later, choose Use Account in jacked and restart Codex without signing out."
)


class CodexUsageError(PublicError):
    """The app-server call failed. The message is safe for the dashboard."""


class _Unauthorized(CodexUsageError):
    """Only an explicit authorization failure can trigger a renewal."""


async def _send(proc: asyncio.subprocess.Process, obj: dict) -> None:
    assert proc.stdin is not None
    proc.stdin.write((json.dumps(obj) + "\n").encode())
    await proc.stdin.drain()


async def _read_result(proc: asyncio.subprocess.Process, want_id: int) -> dict:
    """Read newline-delimited JSON-RPC until the message with ``id == want_id``.

    Skips notifications. Raises ``CodexUsageError`` on an error or an early EOF.
    """
    assert proc.stdout is not None
    while True:
        line = await proc.stdout.readline()
        if not line:
            raise CodexUsageError("codex app-server closed the stream unexpectedly")
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except json.JSONDecodeError:
            continue  # tolerate non-JSON log lines
        if msg.get("id") != want_id:
            continue  # a notification or a different request's reply
        if error := msg.get("error"):  # values-free: its message can echo an HTTP body
            code = error.get("code") if isinstance(error, dict) else None
            message = str(error.get("message", "")) if isinstance(error, dict) else ""
            message = message.lower()
            if "refresh_token_invalidated" in message or "refresh token was revoked" in message:
                raise CodexUsageError(REVOKED)
            if "401 unauthorized" in message or "token_invalidated" in message:
                raise _Unauthorized(REVOKED if "revoked" in message else REAUTH)
            if "429 too many requests" in message:
                raise CodexUsageError("Codex is rate limiting usage checks. Try again later.")
            if type(code) is not int:
                raise CodexUsageError("Codex rejected the usage request.")
            raise CodexUsageError(f"codex app-server returned JSON-RPC error {code}")
        return msg.get("result") or {}


async def drive(proc: asyncio.subprocess.Process, client_version: str, renew_saved=None) -> dict:
    await _send(
        proc,
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "clientInfo": {
                    "name": "jacked",
                    "title": "jacked",
                    "version": client_version,
                }
            },
        },
    )
    await _read_result(proc, 1)
    await _send(proc, {"jsonrpc": "2.0", "method": "initialized", "params": {}})

    async def request(mid, method, **params):
        await _send(proc, {"jsonrpc": "2.0", "id": mid, "method": method, "params": params})
        return await _read_result(proc, mid)

    try:
        return await request(2, "account/rateLimits/read")
    except _Unauthorized as denied:
        failure = denied.public_message
        if renew_saved is None:
            raise
        if not await asyncio.to_thread(renew_saved):
            raise CodexUsageError(REAUTH) from None
    # Only Codex handles the single-use refresh credential. Keep the same
    # app-server, verified saved home, swap lock and original time budget.
    try:
        renewed = await request(3, "account/read", refreshToken=True)
    except CodexUsageError as exc:
        if exc.public_message == REVOKED:
            raise
        raise CodexUsageError(REAUTH) from None
    # Codex leaves the account out only when OpenAI refused the refresh token for
    # good. After a renewal that got no answer the account is still there, and the
    # next read is denied again: that does not prove that the login is dead.
    if not renewed.get("account"):
        raise CodexUsageError(failure)
    try:
        return await request(4, "account/rateLimits/read")
    except _Unauthorized:
        raise CodexUsageError(REAUTH) from None
