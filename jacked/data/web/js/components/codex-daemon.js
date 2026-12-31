// Codex keeps its login in a background service. After a switch that service
// still answers as the old account until it restarts, and closing the Codex
// windows does not stop it (#516). The server says so with
// codex_daemon: 'needs_restart'. A restart stops running Codex work, so the
// person chooses it here; the second request does the restart and reads the
// service again.
const CODEX_DAEMON_RESTART_TIMEOUT_MS = 180000;

async function offerCodexDaemonRestart(result, id) {
    if (!result || result.codex_daemon !== 'needs_restart') return result;
    const choice = await Swal.fire({
        title: 'Restart Codex in the background?',
        html: 'The saved Codex login changed, but Codex still runs with the login it started with. '
            + 'Its background service keeps that login until it restarts.<br><br>'
            + 'A restart stops Codex work that is running now. Open your Codex windows again afterwards.',
        icon: 'warning',
        showCancelButton: true,
        confirmButtonText: 'Restart Codex',
        cancelButtonText: 'Not now',
    });
    if (!choice.isConfirmed) return result;
    showToast('Restarting Codex in the background. A busy Codex can take a minute.', 'info', 8000);
    const { actionId, operationId, pageSessionId } = mintSwitchIds();
    try {
        const restarted = await api.post(`/api/auth/accounts/${encodeURIComponent(id)}/use?restart_codex=1`, undefined, {
            headers: {
                'X-Jacked-Action-Id': actionId,
                'X-Jacked-Operation-Id': operationId,
                'X-Jacked-Page-Session': pageSessionId,
            },
            timeout: CODEX_DAEMON_RESTART_TIMEOUT_MS,
        });
        // Only the first answer knows that Codex had signed out of an account.
        if (!result.signed_out_account_id || restarted.signed_out_account_id) return restarted;
        return {
            ...restarted,
            signed_out_account_id: result.signed_out_account_id,
            message: `${restarted.message || ''} Codex had signed out of an account before this switch, so that saved login is probably dead. If its card says Re-auth, sign in again there.`.trim(),
        };
    } catch (e) {
        const why = (e && e.message) ? e.message : String(e);
        return {
            ...result,
            codex_daemon: 'unverified',
            codex_daemon_stale: true,
            message: `The restart did not finish (${why}). Codex may still run as the old account. `
                + 'Open Codex and check /status. If it shows the old account, close every Codex window, '
                + 'then run `codex app-server daemon restart`.',
        };
    }
}
