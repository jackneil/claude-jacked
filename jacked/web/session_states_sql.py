"""The SQL of ``Database.get_active_session_states``.

This module holds the query text only. ``jacked.web.database`` runs it and
imports the name from here.
"""

# The latest open span of each open session, joined to its first span (the
# account that the session started on). first_span reads only the open
# sessions (idx_sa_session), never the whole session_accounts history, which
# is never pruned. The session watcher runs this query after each write.
ACTIVE_SESSION_STATES_SQL = """WITH ranked_open AS (
       SELECT s.*,
              ROW_NUMBER() OVER (
                PARTITION BY session_id
                ORDER BY detected_at DESC, id DESC
              ) AS rn
       FROM session_accounts s
       WHERE ended_at IS NULL
         AND COALESCE(last_activity_at, detected_at) > ?
   ), first_span AS (
       SELECT s.session_id, s.account_id AS started_account_id,
              s.email AS started_email,
              s.detected_at AS started_at,
              s.detection_method AS started_method
       FROM session_accounts s
       JOIN (
           SELECT session_id, MIN(id) AS first_id
           FROM session_accounts
           WHERE session_id IN (
               SELECT session_id FROM ranked_open WHERE rn = 1
           )
           GROUP BY session_id
       ) first ON first.first_id = s.id
   )
   SELECT latest.session_id, latest.account_id, latest.email,
          latest.detected_at, latest.last_activity_at,
          latest.detection_method, latest.repo_path,
          latest.is_subagent, latest.parent_session_id,
          latest.agent_type, latest.credential_scope,
          latest.observed_at, latest.evidence,
          latest.observation_state, latest.credential_revision,
          latest.launch_nonce, first.started_account_id,
          first.started_email, first.started_at,
          first.started_method
   FROM ranked_open latest
   JOIN first_span first ON first.session_id = latest.session_id
   WHERE latest.rn = 1
   ORDER BY latest.last_activity_at DESC"""
