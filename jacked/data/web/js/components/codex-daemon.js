// Codex keeps its login in a background service. After a switch that service
// still runs the login it started with, and closing the Codex windows does
// not stop it (#516). The server says so with codex_daemon: 'needs_restart'.
// Stopping it ends running Codex work, so the person chooses it here; the
// second request stops it (it writes no login) and reads the service again.
// The next Codex window starts the service on the new login. jacked never
// starts it: Codex would then run with the environment of the jacked service.
const CODEX_DAEMON_STOP_TIMEOUT_MS = 180000;

async function offerCodexDaemonRestart(result, id) {
    if (!result || result.codex_daemon !== 'needs_restart') return result;
    // The server stops Codex only for the computer that runs it: no question from another one.
    if (typeof isRemoteDashboard === 'function' && isRemoteDashboard()) return result;
    const choice = await Swal.fire({
        title: 'Stop Codex so it uses the new login?',
        html: 'The saved Codex login changed, but Codex still runs the login it started with. '
            + 'Its background service keeps that login until it stops.<br><br>'
            + 'Stopping it ends Codex work that is running now. The next Codex window starts on the new login.',
        icon: 'warning',
        showCancelButton: true,
        confirmButtonText: 'Stop Codex',
        cancelButtonText: 'Not now',
    });
    if (!choice.isConfirmed) return result;
    showToast('Stopping the Codex background service. A busy Codex can take a minute.', 'info', 8000);
    try {
        const { actionId, operationId, pageSessionId } = mintSwitchIds();
        const stopped = await api.post(`/api/auth/accounts/${encodeURIComponent(id)}/use?restart_codex=1`, undefined, {
            headers: {
                'X-Jacked-Action-Id': actionId,
                'X-Jacked-Operation-Id': operationId,
                'X-Jacked-Page-Session': pageSessionId,
            },
            timeout: CODEX_DAEMON_STOP_TIMEOUT_MS,
        });
        // Only the first answer knows that Codex had signed out of an account.
        if (!result.signed_out_account_id || stopped.signed_out_account_id) return stopped;
        return {
            ...stopped,
            signed_out_account_id: result.signed_out_account_id,
            message: `${stopped.message || ''} Codex had signed out of an account before this switch, so that saved login is probably dead. If its card says Re-auth, sign in again there.`.trim(),
        };
    } catch (e) {
        // A refusal (4xx) says why nothing was stopped, and what to do. Anything else (a
        // timeout, a lost connection, a server error) leaves the result unknown: the stop
        // may have worked.
        const refused = !!e && e.status >= 400 && e.status < 500;
        const why = (e && e.message) ? e.message : String(e);
        return {
            ...result,
            codex_daemon: 'unverified',
            codex_daemon_stale: true,
            message: refused
                ? `Codex was not stopped. ${why}`
                : 'jacked did not hear whether Codex stopped. Open Codex and check /status. If Codex still acts '
                    + 'on the old login, close every Codex window, then run `codex app-server daemon stop`.',
        };
    }
}
