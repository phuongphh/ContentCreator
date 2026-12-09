-- Rollback for 012_stories_source_score.
-- Requires SQLite >= 3.35.0 for ALTER TABLE ... DROP COLUMN.

DROP INDEX IF EXISTS idx_stories_source_score;
ALTER TABLE stories DROP COLUMN source_score;
