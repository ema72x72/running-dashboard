# running-dashboard

Single-page running dashboard (`index.html`) backed by data synced from Strava.

## Data pipeline

- `scripts/sync_strava.py` — runs on a schedule via `.github/workflows/sync-strava.yml`.
  Purely incremental: downloads only the running activities newer than the
  last one already saved, writes `data/runs.json`, `data/metadata.json` and
  per-run GPS tracks in `data/tracks/<id>.json`. Also reverse-geocodes each
  new run's start coordinates (via `location_utils.py`) and writes
  `location_city` / `location_state` / `location_country` /
  `location_country_code`, caching lookups in `data/location_cache.json` so
  Nominatim is only queried once per ~100 m grid cell. It does not re-check
  or re-download activities that are already in `data/runs.json` — if you
  edit a run on Strava after it's been synced, the correction won't be
  picked up automatically. Historical backfill is not its job either; that
  is what `tcx_import.py` below is for.

- `scripts/tcx_import.py` — **local-only** maintenance script, not part of
  the GitHub Action. Backfills `data/tracks/*.json` for historical runs from
  local Smashrun `.tcx` exports instead of Strava's streams API (which is
  only ever queried for the small incremental sync window, and would take
  days to backfill hundreds of activities against Strava's rate limits).
  Run it whenever you have a folder of `smashrun-YYYY-MM-DD-<id>.tcx` files
  to import:

  ```
  python scripts/tcx_import.py --tcx-dir /path/to/tcx/folder
  ```

  Safe to re-run repeatedly (idempotent): tracks it already generated get
  refreshed if the parser improves, tracks that came from Strava are never
  touched. Runs that were never uploaded to Strava (no numeric id) get a
  stable synthetic id `sr<smashrun-id>` so the frontend can address them
  like any other run.

- `scripts/backfill_locations.py` — **local-only** maintenance script.
  Backfills `location_city`/`location_state`/`location_country` for runs
  that already existed before the automated sync started doing this itself
  (e.g. right after importing historical tracks with `tcx_import.py`).
  Shares its cache and field names with the automated sync, so this is
  safe to run at any time:

  ```
  python scripts/backfill_locations.py
  ```

## Known limitation

Around 60 historical runs have no matching Strava activity and no local
`.tcx` export either, so they have no GPS track and no `id`. They still show
up in the "Runs" tab with their basic stats (distance, time, heart rate).

## Bologna 2027 training plan

- `training.html` — lightweight, read-only preparation view linked from the main dashboard navigation.
- `data/training-plan.json` — source of truth for the 15-week outline and currently operational workouts. Only week 1 is operational initially; later weeks remain provisional and should be revised after recovery/training review.
- `data/runs.json` — existing Strava sync, read by the training page to show weekly actual distance and *possible* same-day matches (not automatic workout completion).
- Outlook integration is deliberately not active. Future scheduling should occur only after confirming real appointment times and workout dates.


## Garmin fenix 7 workout automation via Intervals.icu

- Source of truth: confirmed sessions in `data/training-plan.json`. A session must
  have `status: confirmed`, belong to a confirmed week, and include
  an `intervals_workout` native Intervals.icu structured description.
- `scripts/sync_intervals.py` publishes the next seven days. It uses
  stable `external_id` values to update previously published workouts,
  protects any manually entered running workout on the same day (including
  the test workout entered 1 December), and deletes only **future workouts
  created by this integration** when removed from the confirmed plan.
- `.github/workflows/sync-intervals.yml` runs on changes to the
  plan and daily at 05:40 UTC. It skips automatically when the API secret
  has not been configured.
- **Setup (once):** In Intervals.icu Settings > Developer Settings, obtain
  your personal API key. In GitHub repository Settings > Secrets and
  variables > Actions, add a new repository secret named
  `INTERVALS_API_KEY`. **Do not put the key in this file,
  the plan, source code, an issue, a commit, or ChatGPT messages.**
- In GitHub Actions > **Sync confirmed training to Garmin**, choose
  **Run workflow** to trigger the initial upload. Check the workflow
  log, then the Intervals.icu calendar, Garmin Connect, and finally
  synchronize the watch.
- Test without writing: `python scripts/sync_intervals.py`.
  The workflow uses `--apply` once the secret is present.
- The API syncs structured workouts by **date**, not by the planned Outlook
  time of day; Outlook is still used for appointment times. Garmin normally
  receives planned sessions within roughly the next seven days.
- Recovery instructions remain important: the optional Friday run should
  be skipped after poor sleep or muscle fatigue from Thursday volleyball.
