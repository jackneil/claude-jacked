"""Single source of truth for update phases.

Consumed by:
  - jacked.service.updater.run_update() (POSIX updater)
  - jacked.service.updater._spawn_windows_tray_updater() (Windows batch generator)
  - jacked.cli._spawn_windows_upgrade_helper() (Windows batch generator)
  - jacked/data/web/update.html (embedded copy — test_update_html_embeds_all_phase_names
    enforces consistency; its OPTIONAL_PHASES set must equal OPTIONAL_PHASE_NAMES)
  - jacked.service.update_status_files.page_mirror_text, which hands the labels
    and the optional flag to jacked/data/web/update_bootstrap.html

If you add or rename a phase here, the test_update_html_embeds_all_phase_names
test will fail until you update update.html to match.
"""

PHASES: list[dict] = [
    {"name": "waiting_for_parent", "label": "Waiting for old tray to exit"},
    {"name": "installing_package", "label": "Installing package"},
    {"name": "preflight", "label": "Checking the new version can start"},
    {"name": "migrating_settings", "label": "Migrating settings"},
    {"name": "waiting_port_free", "label": "Waiting for port to free"},
    {"name": "starting_service", "label": "Starting new service"},
    {"name": "verifying_service", "label": "Verifying new service"},
    # After the service is back: downloading skill packs no longer keeps the
    # service down (#178i). A failure here is a "warning": the upgrade itself
    # succeeded, and `jacked packs update` retries it.
    {"name": "refreshing_packs", "label": "Refreshing skill packs", "may_warn": True},
    # Shown only once it happens: a healthy update never advertises a rollback.
    {"name": "rolling_back", "label": "Rolling back to the previous version", "optional": True},
]

PHASE_NAMES: list[str] = [p["name"] for p in PHASES]

# Phases that can end as "warning" without failing the update. update.html
# must explain each one in its done banner (PHASE_WARNINGS there).
WARNING_PHASE_NAMES: list[str] = [p["name"] for p in PHASES if p.get("may_warn")]

# Phases that both update pages show only once they run.
OPTIONAL_PHASE_NAMES: list[str] = [p["name"] for p in PHASES if p.get("optional")]
