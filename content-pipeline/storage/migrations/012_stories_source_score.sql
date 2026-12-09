-- Migration 012: stories.source_score — original Reddit upvote count.
--
-- No BEGIN/COMMIT here — storage/migrate.py wraps this file.

ALTER TABLE stories ADD COLUMN source_score INTEGER;
CREATE INDEX IF NOT EXISTS idx_stories_source_score ON stories(source_score);
