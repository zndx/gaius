-- Count a partial bookmark sync as the latest sync. A rate-limit pause
-- still fetched bookmarks; the status view was keeping the last fully
-- completed run.

-- migrate:up

CREATE OR REPLACE VIEW v_x_sync_status AS
SELECT
    t.user_id,
    t.username,
    t.expires_at AS token_expires_at,
    CASE
        WHEN t.expires_at IS NULL THEN 'no_expiry'
        WHEN t.expires_at <= NOW() THEN 'expired'
        WHEN t.expires_at <= NOW() + INTERVAL '1 day' THEN 'expiring_soon'
        ELSE 'valid'
    END AS token_status,
    rl.requests_remaining,
    rl.reset_at AS rate_limit_reset,
    (SELECT COUNT(*) FROM x_bookmark_folders f WHERE f.user_id = t.user_id) AS folder_count,
    (SELECT COUNT(*) FROM x_bookmarks_sync b WHERE b.user_id = t.user_id) AS bookmark_count,
    (SELECT COUNT(*) FROM x_api_requests r WHERE r.user_id = t.user_id AND r.status = 'queued') AS queued_requests,
    (SELECT MAX(completed_at) FROM x_sync_runs r
        WHERE r.user_id = t.user_id AND r.status IN ('completed', 'partial')) AS last_sync_at,
    (SELECT status FROM x_sync_runs r WHERE r.user_id = t.user_id ORDER BY started_at DESC LIMIT 1) AS last_run_status
FROM x_oauth_tokens t
LEFT JOIN x_rate_limits rl ON rl.user_id = t.user_id;

COMMENT ON VIEW v_x_sync_status IS 'X bookmark sync status per user';

-- migrate:down

CREATE OR REPLACE VIEW v_x_sync_status AS
SELECT
    t.user_id,
    t.username,
    t.expires_at AS token_expires_at,
    CASE
        WHEN t.expires_at IS NULL THEN 'no_expiry'
        WHEN t.expires_at <= NOW() THEN 'expired'
        WHEN t.expires_at <= NOW() + INTERVAL '1 day' THEN 'expiring_soon'
        ELSE 'valid'
    END AS token_status,
    rl.requests_remaining,
    rl.reset_at AS rate_limit_reset,
    (SELECT COUNT(*) FROM x_bookmark_folders f WHERE f.user_id = t.user_id) AS folder_count,
    (SELECT COUNT(*) FROM x_bookmarks_sync b WHERE b.user_id = t.user_id) AS bookmark_count,
    (SELECT COUNT(*) FROM x_api_requests r WHERE r.user_id = t.user_id AND r.status = 'queued') AS queued_requests,
    (SELECT MAX(completed_at) FROM x_sync_runs r
        WHERE r.user_id = t.user_id AND r.status = 'completed') AS last_sync_at,
    (SELECT status FROM x_sync_runs r WHERE r.user_id = t.user_id ORDER BY started_at DESC LIMIT 1) AS last_run_status
FROM x_oauth_tokens t
LEFT JOIN x_rate_limits rl ON rl.user_id = t.user_id;
