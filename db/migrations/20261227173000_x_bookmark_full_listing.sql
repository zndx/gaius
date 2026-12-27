-- Resume bookmark and folder listings across rate-limit windows, and
-- do not treat a saturated folder page as the whole folder.

-- migrate:up

ALTER TABLE x_bookmark_folders
    ADD COLUMN IF NOT EXISTS page_token TEXT,
    ADD COLUMN IF NOT EXISTS listing_complete BOOLEAN NOT NULL DEFAULT FALSE;

ALTER TABLE x_auto_sync_schedules
    ADD COLUMN IF NOT EXISTS bookmarks_page_token TEXT;

ALTER TABLE x_auto_sync_schedules
    ALTER COLUMN max_iterations SET DEFAULT 500;

UPDATE x_auto_sync_schedules
SET max_iterations = 500
WHERE max_iterations < 500;

COMMENT ON COLUMN x_bookmark_folders.page_token IS
    'next_token for the folder contents listing, when X issued one';
COMMENT ON COLUMN x_bookmark_folders.listing_complete IS
    'True only after a short page with no next_token. A full page of 20 is not complete.';
COMMENT ON COLUMN x_auto_sync_schedules.bookmarks_page_token IS
    'next_token for GET /2/users/:id/bookmarks across sync runs';

-- migrate:down

ALTER TABLE x_auto_sync_schedules DROP COLUMN IF EXISTS bookmarks_page_token;
ALTER TABLE x_bookmark_folders DROP COLUMN IF EXISTS listing_complete;
ALTER TABLE x_bookmark_folders DROP COLUMN IF EXISTS page_token;
