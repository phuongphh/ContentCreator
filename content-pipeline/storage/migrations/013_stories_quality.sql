-- Migration 013: drama quality scoring (v2)
ALTER TABLE stories ADD COLUMN quality_score INTEGER;
ALTER TABLE stories ADD COLUMN category TEXT;
CREATE INDEX IF NOT EXISTS idx_stories_track_status_quality ON stories(track, status, quality_score);
