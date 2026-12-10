"""Google Antigravity (agy) provider support for claude-jacked."""

from jacked.antigravity.accounts import (
    AntigravityAuthError,
    forget_antigravity_slot,
    import_live_antigravity,
    live_antigravity_account_id,
    switch_to_antigravity_slot,
    sync_active_slot_from_live,
    validate_antigravity_account,
)
from jacked.antigravity.installer import (
    antigravity_present,
    install_for_antigravity,
    uninstall_for_antigravity,
)
from jacked.antigravity.login_import import run_antigravity_login
from jacked.antigravity.plugins import (
    import_claude_plugins,
    list_antigravity_plugins,
    passerjack_hooks_present,
    set_antigravity_plugin_enabled,
)
from jacked.antigravity.usage import fetch_antigravity_usage, normalize_antigravity_usage

__all__ = [
    "AntigravityAuthError",
    "antigravity_present",
    "fetch_antigravity_usage",
    "forget_antigravity_slot",
    "import_claude_plugins",
    "import_live_antigravity",
    "install_for_antigravity",
    "list_antigravity_plugins",
    "live_antigravity_account_id",
    "normalize_antigravity_usage",
    "passerjack_hooks_present",
    "run_antigravity_login",
    "set_antigravity_plugin_enabled",
    "switch_to_antigravity_slot",
    "sync_active_slot_from_live",
    "uninstall_for_antigravity",
    "validate_antigravity_account",
]
