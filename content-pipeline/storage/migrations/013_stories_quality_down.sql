-- Rollback for 013_stories_quality.
-- Requires SQLite >= 3.35.0 for ALTER TABLE ... DROP COLUMN.

DROP INDEX IF EXISTS idx_stories_track_status_quality;
ALTER TABLE stories DROP COLUMN category;
ALTER TABLE stories DROP COLUMN quality_score;
