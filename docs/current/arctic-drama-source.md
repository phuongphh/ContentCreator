# Arctic Shift drama source

The `arctic` collector pulls high-upvote Reddit stories from the public Arctic Shift archive API (`https://arctic-shift.photon-reddit.com`, no key). It runs in the `collect` step of `main_drama.py`.

For each subreddit it keeps a cursor `arctic_cursor:<subreddit>` (epoch seconds, `pipeline_state`), scans posts older than `ARCTIC_SETTLE_DAYS` oldest-first, and keeps posts with score >= `DRAMA_MIN_SOURCE_SCORE`, not 18+, with a body inside the length bounds. The top level comments (best `ARCTIC_TOP_COMMENTS`) are appended to the story. Any network/HTTP/JSON failure skips that subreddit for the day without advancing its cursor; the collector only raises if every subreddit failed.

If every subreddit failed because the service is down (5xx, timeout, redirect loop, not 4xx), the date is stored in `pipeline_state` as `arctic_outage_since` and the morning report says so once. From then on each daily run sends one small probe, also on days when collecting is skipped, and skips the collector. When the probe returns real posts the mark is cleared, the report says the source works again, and collecting resumes from the saved cursors. `ARCTIC_ENABLED=0` turns off both the collector and the probe.

Manual: `python -m collectors.arctic_drama_collector [--subreddit X] [--limit N]`.

Enrich Google Sheet stories (report only unless `--apply`): `python -m collectors.arctic_drama_collector enrich [--apply]`. Looks up scores for `gsheet` stories with a reddit URL and moves `parked` stories meeting the threshold back to `pending`.

## Configuration (env)

| Variable | Default |
|---|---|
| `ARCTIC_ENABLED` | `1` |
| `ARCTIC_BASE_URL` | `https://arctic-shift.photon-reddit.com` |
| `ARCTIC_TIMEOUT` | `30` |
| `ARCTIC_USER_AGENT` | `ai5phut-content-pipeline/1.0 (drama story collector)` |
| `ARCTIC_SUBREDDITS` | `BestofRedditorUpdates,pettyrevenge,ProRevenge,JUSTNOMIL,entitledparents,MaliciousCompliance` |
| `ARCTIC_START_DATE` | `2025-01-01` |
| `ARCTIC_SETTLE_DAYS` | `7` |
| `ARCTIC_DAILY_LIMIT` | `3` (new stories per subreddit per run) |
| `ARCTIC_MAX_PAGES` | `5` |
| `ARCTIC_MIN_BODY_CHARS` / `ARCTIC_MAX_BODY_CHARS` | `800` / `20000` |
| `ARCTIC_TOP_COMMENTS` | `3` |
