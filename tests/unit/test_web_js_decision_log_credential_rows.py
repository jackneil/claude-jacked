"""The credential switch rows of the decision log ("Show all checks").

A credential transaction writes two decision_log rows
(jacked/web/credential_repository.py): ``credential_switch_committed``
(detail: operation_id, credential_revision) and ``credential_switch_outcome``
(detail: operation_id, message). Each names its account by account_id and
target_id, not by detail.active. Such a row shows its own badge, the name of
that account, and the fields of its detail. It shows no decision flag that
the row does not carry. The node harness is the one of test_web_js_swap_ui.py.
Skipped when node is not on PATH.
"""

import json
import re
import shutil

import pytest

from tests.unit.test_web_js_swap_ui import _run_js

pytestmark = pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")

ACCOUNTS = [{"id": 2, "email": "b@example.test", "display_name": "Work"},
            {"id": 3, "email": "c@example.test", "display_name": None}]
ENTRIES = [
    {"id": 11, "timestamp": "2026-11-28T10:00:00Z", "action": "credential_switch_committed",
     "account_id": 2, "target_id": 2, "trigger": "dashboard", "reason": "committed",
     "detail": {"operation_id": "op-1", "credential_revision": 7}},
    {"id": 12, "timestamp": "2026-11-28T10:00:01Z", "action": "credential_switch_outcome",
     "account_id": 3, "target_id": 3, "trigger": "transaction", "reason": "observed_target_unfenced",
     "detail": {"operation_id": "op-2", "message": "the target is <live>"}},
    {"id": 13, "timestamp": "2026-11-28T10:00:02Z", "action": "check", "account_id": 2,
     "reason": "no swap", "detail": {"active": {"label": "Work", "5h": 10, "7d": 20},
                                     "should_swap": False, "cooldown_active": True}},
]


def _rows(tmp_path):
    html = _run_js(tmp_path, """
window.jackedState.accounts = __ACCOUNTS__;
out({ html: renderDecisionLogTable(__ENTRIES__) });
""".replace("__ACCOUNTS__", json.dumps(ACCOUNTS)).replace("__ENTRIES__", json.dumps(ENTRIES)))["html"]
    body = html.split("<tbody>", 1)[1]
    rows = re.findall(r'<tr class="border-t[^"]*"[^>]*>(.*?)</tr>(<tr id="decision-detail-\d+".*?</tr>)?', body)
    out = []
    for main, detail in rows:
        cells = [re.sub(r"<[^>]+>", "", c) for c in re.findall(r"<td\b[^>]*>(.*?)</td>", main)]
        out.append({"badge": cells[1], "account": cells[2], "detail": re.sub(r"<[^>]+>", " ", detail)})
    return out


def test_each_credential_switch_action_has_its_own_badge(tmp_path):
    badges = [row["badge"] for row in _rows(tmp_path)]
    assert badges == ["switch", "switch result", "check"]


def test_a_credential_switch_row_names_its_account(tmp_path):
    accounts = [row["account"] for row in _rows(tmp_path)]
    assert accounts == ["Work", "c@example.test", "Work"]


def test_a_credential_switch_detail_shows_its_fields_and_no_flag_it_does_not_carry(tmp_path):
    committed, outcome, check = (row["detail"] for row in _rows(tmp_path))
    for detail in (committed, outcome):
        assert "undefined" not in detail
        assert "should_swap" not in detail and "cooldown" not in detail
    assert "op-1" in committed and "7" in committed
    assert "op-2" in outcome and "the target is &lt;live&gt;" in outcome
    assert "should_swap=false" in check and "cooldown=true" in check
