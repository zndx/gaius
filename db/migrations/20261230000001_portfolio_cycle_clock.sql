-- migrate:up
-- Weekday paper-book cycle. The engine marks basis points from FMP closes
-- and thinking's views over the tape, then writes the Agenda card.
-- One live row at a time.

SELECT cron.unschedule('portfolio-cycle')
WHERE EXISTS (SELECT 1 FROM cron.job WHERE jobname = 'portfolio-cycle');

CREATE TABLE IF NOT EXISTS portfolio_books (
    id BIGSERIAL PRIMARY KEY,
    book TEXT NOT NULL DEFAULT 'paper',
    as_of DATE NOT NULL,
    lines JSONB NOT NULL,
    support TEXT[] NOT NULL,
    meta JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

SELECT cron.schedule(
    'portfolio-cycle',
    '15 22 * * 1-5',
    $$INSERT INTO scheduled_tasks (task_type, payload, source, scheduled_for)
      SELECT 'portfolio_cycle', '{}'::jsonb, 'pg_cron', NOW()
      WHERE NOT EXISTS (
        SELECT 1 FROM scheduled_tasks
         WHERE task_type = 'portfolio_cycle'
           AND picked_up_at IS NULL
           AND completed_at IS NULL
      )$$
);

-- migrate:down
SELECT cron.unschedule('portfolio-cycle')
WHERE EXISTS (SELECT 1 FROM cron.job WHERE jobname = 'portfolio-cycle');

DROP TABLE IF EXISTS portfolio_books;
