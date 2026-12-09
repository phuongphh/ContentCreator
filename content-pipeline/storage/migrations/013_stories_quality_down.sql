-- Down 013: drop the index only (SQLite DROP COLUMN support varies; columns are harmless)
DROP INDEX IF EXISTS idx_stories_track_status_quality;
