"""Bounded service-side refresh for session credential observations.

Hooks write only non-secret observation requests to SQLite.  This worker drains
those requests off the hook path, re-observes the configured credential
authority, and publishes the canonical secret-free resolver snapshot.  It
never writes a credential store and never claims that a running provider
request used the newly observed identity.
"""

from __future__ import annotations

import asyncio
import logging
import os
import sys
from pathlib import Path
from typing import Any, Callable, Protocol

from jacked.api.identity_watcher import IdentityWatcher
from jacked.api.loop_switches import next_tick
from jacked.credentials.file_store import FileCredentialStore
from jacked.credentials.models import (
    CapabilityMode,
    CredentialCapability,
    CredentialIdentity,
    ExecutableIdentity,
    StoreDeclaration,
    StoreRole,
)
from jacked.credentials.resolver import (
    CanonicalCredentialResolver,
    FileResolverSnapshotSink,
    ResolverObservation,
    ResolverSnapshotSink,
    ResolverState,
    SnapshotUpdate,
)
from jacked.credentials.runtime import GLOBAL_FILE_LOCATOR, KEYCHAIN_LOCATOR

logger = logging.getLogger(__name__)

SESSION_OBSERVER_INTERVAL_SECONDS = 10.0
SESSION_OBSERVER_BATCH_LIMIT = 100

# The production watcher. It keeps ~/.claude.json oauthAccount true to the
# account that holds the credential authority. It runs on its own daemon
# worker thread, so it never holds the observer or the service shutdown.
# Tests inject their own.
IDENTITY_WATCHER = IdentityWatcher()


class SessionObservationDatabase(Protocol):
    def drain_session_observations(self, limit: int = 100) -> list[dict]: ...

    def enqueue_session_observation(
        self,
        session_id: str,
        event_kind: str,
        *,
        credential_revision: str | None = None,
        launch_nonce: str | None = None,
        repo_path: str | None = None,
        idempotency_key: str,
        max_rows: int = 1000,
    ) -> None: ...

    def get_account(self, account_id: int) -> dict | None: ...

    def get_setting(self, key: str) -> str | None: ...


def _config_root() -> tuple[Path, str]:
    configured = os.environ.get("CLAUDE_CONFIG_DIR")
    if configured:
        root = Path(configured).expanduser()
        default_root = Path.home() / ".claude"
        return root, "global" if root == default_root else "scoped"
    return Path.home() / ".claude", "global"


def _build_authority(config_root: Path, scope: str) -> tuple[Any, StoreDeclaration]:
    """Return the authority store adapter and its declaration for a config root.

    The resolver and the identity watcher both read the authority through
    this adapter, so both see the same payload and the same digest.
    """
    if scope == "global" and sys.platform == "darwin":
        from jacked.credentials.macos_store import MacOSCredentialStore

        return MacOSCredentialStore(), StoreDeclaration(
            "macOS Keychain", KEYCHAIN_LOCATOR, StoreRole.AUTHORITY
        )
    # The path still comes from config_root so scoped mode keeps working;
    # only the declaration locator is canonical, because that is the key
    # the resolver looks the adapter up by.
    return FileCredentialStore(
        config_root / ".credentials.json", trusted_root=config_root
    ), StoreDeclaration(
        "configured credential file", GLOBAL_FILE_LOCATOR, StoreRole.AUTHORITY
    )


def _build_resolver(config_root: Path, scope: str) -> CanonicalCredentialResolver:
    """Build a read-only resolver for the authority used by this config root."""
    executable = ExecutableIdentity(
        resolved_path="service-observer",
        sha256="observation-only",
        build_version="unknown",
        config_mode=scope,
    )
    authority, declaration = _build_authority(config_root, scope)
    stores = {declaration.locator: authority}

    capability = CredentialCapability(
        executable=executable,
        mode=(
            CapabilityMode.SCOPED_COOPERATIVE
            if scope == "scoped"
            else CapabilityMode.GLOBAL_UNCOOPERATIVE
        ),
        authority=declaration,
        consumers=("session-observer",),
        capability_epoch=1,
        writer_protocol_epoch=2,
        provenance="read-only-runtime-authority-observation",
        registry_version=1,
    )
    return CanonicalCredentialResolver(capability, stores)


def _default_heal(db: SessionObservationDatabase | None):
    """Repair a foreign write to the runtime authority before observing it."""
    from jacked.api.authority_guard import heal_foreign_authority

    return heal_foreign_authority(db)


def _account_identity(
    db: SessionObservationDatabase | None, account_id: int | None
) -> CredentialIdentity | None:
    if db is None or account_id is None:
        return None
    account = db.get_account(account_id)
    if not account or account.get("is_deleted"):
        return None
    email = account.get("email")
    if not isinstance(email, str) or not email:
        return None
    organization_id = account.get("organization_uuid") or None
    if organization_id is not None and not isinstance(organization_id, str):
        return None
    return CredentialIdentity(account_id, email, organization_id)


def _desired_identity(
    db: SessionObservationDatabase | None,
) -> CredentialIdentity | None:
    """The identity of the account jacked selected for new sessions, or None.

    The selection rule is ``jacked.web.database.selected_account_id``. A
    selected row that is missing or deleted gives None: the observer then
    reports no desired identity, and does not use the active id instead.
    """
    if db is None:
        return None
    from jacked.web.database import selected_account_id

    return _account_identity(db, selected_account_id(db))


def _qualify_observation(
    db: SessionObservationDatabase | None,
    observation: ResolverObservation,
    desired: CredentialIdentity | None,
) -> tuple[ResolverState, CredentialIdentity | None, tuple[str, ...]]:
    state = observation.state
    evidence = observation.evidence
    observed: CredentialIdentity | None = None
    if state is ResolverState.RESOLVED:
        observed = _account_identity(db, observation.identity.account_id)
        if observed is None:
            state = ResolverState.UNUSABLE
            evidence += ("account-metadata:missing",)
        elif (
            observation.identity.organization_id is not None
            and observation.identity.organization_id != observed.organization_id
        ):
            state = ResolverState.CONFLICT
            evidence += ("account-metadata:organization-conflict",)
        elif desired is not None and desired.account_id != observed.account_id:
            state = ResolverState.CONFLICT
            evidence += ("desired-default:conflict",)
    return state, observed, evidence


def refresh_resolver_snapshot(
    db: SessionObservationDatabase | None,
    *,
    resolver: CanonicalCredentialResolver | None = None,
    sink: ResolverSnapshotSink | None = None,
    config_root: Path | None = None,
    scope: str | None = None,
    heal: Callable[[SessionObservationDatabase | None], object] | None = None,
    watcher: IdentityWatcher | None = None,
) -> SnapshotUpdate:
    """Re-observe one authority and atomically publish a secret-free snapshot.

    After the publish, the update goes to the identity watcher, which
    compares the Claude Code config identity with the observed account on
    its own worker thread. This function does not wait for that check, so a
    slow or failing watcher never delays or blocks the snapshot. A pass that
    finds a check still in flight skips the watcher. The evidence of a
    finished check goes into the next snapshot.
    """
    if config_root is None or scope is None:
        default_root, default_scope = _config_root()
        config_root = config_root or default_root
        scope = scope or default_scope
    # Same rule as the heal: an injected resolver means the caller supplied
    # its own authority, so the default watcher (which reads the real
    # authority and the real config) stays out of the way.
    if watcher is None and resolver is None and db is not None:
        watcher = IDENTITY_WATCHER
    held_evidence = _drain_watcher_evidence(watcher)
    # Heal first: the published snapshot must describe the healed authority,
    # not the foreign write that this pass is about to repair. An injected
    # resolver means the caller supplied its own authority, so the default
    # guard (which reads the real runtime authority) stays out of the way.
    heal_evidence: tuple[str, ...] = ()
    if heal is None and resolver is None and db is not None:
        heal = _default_heal
    if heal is not None:
        try:
            heal_result = heal(db)
        except Exception:
            logger.warning("Authority heal pass failed", exc_info=True)
        else:
            action = getattr(heal_result, "action", None)
            if action and action != "none":
                heal_evidence = (f"authority:foreign-write:{action}",)
    try:
        resolver = resolver or _build_resolver(config_root, scope)
        observation = resolver.resolve()
    except Exception:
        # A locked/unavailable native authority is an observed unusable state,
        # not permission to keep presenting an older identity as fresh.
        observation = ResolverObservation(
            ResolverState.UNUSABLE,
            CredentialIdentity(),
            ("authority:observer:unavailable",),
        )
    desired = _desired_identity(db)
    state, observed, evidence = _qualify_observation(db, observation, desired)
    update = SnapshotUpdate(
        scope=scope,
        state=state,
        evidence=held_evidence + evidence + heal_evidence,
        # A revision is an ordering claim. A passive read has no transaction
        # witness, so it intentionally leaves this unknown.
        credential_revision=None,
        desired=desired,
        observed=observed,
    )
    (
        sink or FileResolverSnapshotSink(config_root / "jacked-resolver-snapshot.json")
    ).publish(update)
    if watcher is not None:
        try:
            # The config lives beside the config root: ~/.claude.json for
            # ~/.claude. The watcher does nothing in a scoped config.
            watcher.submit(update, db, config_root.parent)
        except Exception:
            logger.warning("Claude config identity watcher failed", exc_info=True)
    return update


def _drain_watcher_evidence(watcher: IdentityWatcher | None) -> tuple[str, ...]:
    """Return the evidence the watcher held from the previous pass."""
    if watcher is None:
        return ()
    try:
        return tuple(watcher.drain_evidence())
    except Exception:
        logger.warning("Claude config identity evidence drain failed", exc_info=True)
        return ()


def _requeue_observations(db: SessionObservationDatabase, rows: list[dict]) -> None:
    for row in rows:
        db.enqueue_session_observation(
            row["session_id"],
            row["event_kind"],
            credential_revision=row.get("credential_revision"),
            launch_nonce=row.get("launch_nonce"),
            repo_path=row.get("repo_path"),
            idempotency_key=row["idempotency_key"],
        )


def run_session_observation_pass(
    db: SessionObservationDatabase | None,
    *,
    limit: int = SESSION_OBSERVER_BATCH_LIMIT,
    refresh: Callable[[SessionObservationDatabase | None], SnapshotUpdate]
    | None = None,
) -> int:
    """Run one bounded pass, returning the number of acknowledged requests.

    Requests are drained before the authority read, ensuring the published
    snapshot was observed after each acknowledged hook event. On any failure,
    drained requests are requeued with their original idempotency keys.
    """
    rows = db.drain_session_observations(limit) if db is not None else []
    try:
        (refresh or refresh_resolver_snapshot)(db)
    except Exception:
        if db is not None and rows:
            try:
                _requeue_observations(db, rows)
            except Exception:
                logger.exception("Failed to restore session observation requests")
        raise
    return len(rows)


async def _send_credentials_changed(app, changed: bool) -> bool:
    """Send ``credentials_changed`` when *changed*. Return False if the send failed.

    With no page connected there is nobody to tell: a page refetches every
    value when its socket opens, so that counts as sent.
    """
    registry = getattr(app.state, "ws_registry", None)
    if not changed or registry is None or registry.client_count == 0:
        return True
    try:
        await registry.broadcast("credentials_changed", source="session_observer")
    except Exception as e:
        logger.warning("credentials_changed broadcast failed: %s", type(e).__name__)
        return False
    return True


async def session_observation_loop(
    app,
    interval: float = SESSION_OBSERVER_INTERVAL_SECONDS,
    *,
    limit: int = SESSION_OBSERVER_BATCH_LIMIT,
    refresh: Callable[[SessionObservationDatabase | None], SnapshotUpdate]
    | None = None,
) -> None:
    """Continuously refresh before TTL expiry without blocking the event loop.

    Each pass learns the active credential identity. The loop sends
    ``credentials_changed`` when the identity key of the pass
    (``jacked.api.dashboard_digest.credential_identity_key``: the state, the
    observed account and its organization, and the selected account) is
    different from the key of
    the previous pass. The event carries no credential, token or email: each
    page refetches ``/api/auth/active-credential``. The first pass seeds the
    key and sends nothing. When a pass before the seed failed, the pass that
    seeds sends the event once, because a change can land before it. The
    loop keeps the new key only after the event went out, so a send that
    fails is done again on the next pass.
    """
    from jacked.api.dashboard_digest import credential_identity_key

    refresh = refresh or refresh_resolver_snapshot
    previous_key: tuple | None = None
    seed_failed = False
    while await next_tick("session_observation"):
        updates: list[SnapshotUpdate] = []

        def _refresh(db: SessionObservationDatabase | None) -> SnapshotUpdate:
            update = refresh(db)
            updates.append(update)
            return update

        try:
            db = getattr(app.state, "db", None)
            acknowledged = await asyncio.to_thread(
                run_session_observation_pass, db, limit=limit, refresh=_refresh
            )
            if acknowledged:
                logger.debug(
                    "Refreshed resolver snapshot for %d session event(s)",
                    acknowledged,
                )
            key = credential_identity_key(updates[-1])
        except asyncio.CancelledError:
            raise
        except Exception:
            seed_failed = seed_failed or previous_key is None
            logger.warning("Session observation refresh failed", exc_info=True)
        else:
            changed = seed_failed if previous_key is None else key != previous_key
            if await _send_credentials_changed(app, changed):
                previous_key, seed_failed = key, False
        await asyncio.sleep(interval)
