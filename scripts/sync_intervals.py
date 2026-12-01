#!/usr/bin/env python3
"""Publish confirmed running workouts to Intervals.icu (and then Garmin).

GitHub's data/training-plan.json is the source of truth. Only an explicit
"intervals_workout" is sent as native structured-workout text. API key is
read from the environment, never printed, stored in the repository or CLI.

Dry-run (no network): python scripts/sync_intervals.py
Apply (API key):     python scripts/sync_intervals.py --apply
"""

import argparse
import base64
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

PLAN_PATH = Path(__file__).resolve().parents[1] / "data" / "training-plan.json"
API_BASE = "https://intervals.icu/api/v1/athlete/0/events"
EXTERNAL_PREFIX = "running-dashboard:bologna-half-2027:"


def workout_from_session(session):
    """Produce stable, API-compatible event for a confirmed session."""
    native = session.get("intervals_workout", "").strip()
    if not native:
        return None
    session_id = str(session["id"])
    local_time = session.get("scheduled_time_local") or ""
    time_prefix = f"{local_time} | " if local_time else ""
    length = f"{session['distance_km']} km"
    minutes = session.get("target_duration_min")
    if minutes:
        length += f" | {minutes} min"
    pace = session.get("target_pace_min_km")
    if pace:
        length += f" | {pace}/km"
    return {
        "category": "WORKOUT",
        "start_date_local": f"{session['date']}T{local_time or '00:00'}:00",
        "external_id": EXTERNAL_PREFIX + session_id,
        "type": "Run",
        "name": f"Bologna 2027 - {time_prefix}{session['kind']} ({length})",
        "description": native,
    }


def plan_for_window(plan, start, end):
    """Return desired events, plus protected IDs for sessions awaiting workout text."""
    events = []
    protected_ids = set()
    missing = []
    for week in plan.get("weeks", []):
        if week.get("status") != "confirmed":
            continue
        for session in week.get("sessions", []):
            if session.get("status") != "confirmed":
                continue
            when = date.fromisoformat(session["date"])
            if not start <= when <= end:
                continue
            external_id = EXTERNAL_PREFIX + str(session["id"])
            protected_ids.add(external_id)
            workout = workout_from_session(session)
            if workout is None:
                missing.append(session["id"])
            else:
                events.append(workout)
    return events, protected_ids, missing


def is_running_workout(event):
    return event.get("category") == "WORKOUT" and event.get("type") == "Run"


def select_changes(desired, existing, protected_ids, today):
    """Preserve manually entered workouts and reconcile only our own events.

    Never delete a workout on today's date (it may already be underway),
    nor any event without our explicit external_id prefix.
    """
    by_id = {
        event["external_id"]: event
        for event in existing
        if str(event.get("external_id") or "").startswith(EXTERNAL_PREFIX)
    }
    to_upsert = []
    skipped_manual = []
    unchanged = []
    for planned in desired:
        old = by_id.get(planned["external_id"])
        if old is None:
            same_day = [
                event for event in existing
                if is_running_workout(event)
                and str(event.get("start_date_local", ""))[:10] == planned["start_date_local"][:10]
            ]
            if same_day:
                skipped_manual.append(planned["start_date_local"][:10])
                continue
        if old and all(old.get(key) == value for key, value in planned.items()):
            unchanged.append(planned["external_id"])
            continue
        to_upsert.append(planned)

    stale = [
        {"id": event["id"]} for event in by_id.values()
        if event.get("external_id") not in protected_ids
        and str(event.get("start_date_local", ""))[:10] > today.isoformat()
        and event.get("id") is not None
    ]
    return to_upsert, stale, skipped_manual, unchanged


def api_request(method, path, key, payload=None):
    auth = base64.b64encode(f"API_KEY:{key}".encode("utf-8")).decode("ascii")
    headers = {
        "Authorization": f"Basic {auth}",
        "Accept": "application/json",
        "User-Agent": "Mozilla/5.0 (compatible; RunningDashboardSync/1.0)",
    }
    body = None
    if payload is not None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json"
    request = urllib.request.Request(API_BASE + path, data=body, headers=headers, method=method)
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            data = response.read()
            return json.loads(data) if data else None
    except urllib.error.HTTPError as error:
        # Avoid dumping response bodies or credentials in logs.
        raise RuntimeError(f"Intervals.icu API {method} failed (HTTP {error.code})") from None
    except urllib.error.URLError as error:
        raise RuntimeError(f"Intervals.icu connection failed: {error.reason}") from None


def sync(plan, today, horizon, apply, key):
    end = today + timedelta(days=horizon)
    desired, protected, missing = plan_for_window(plan, today, end)
    print(f"Confirmed structured workouts {today} through {end}: {len(desired)}")
    for event in desired:
        print(f" - {event['start_date_local'][:10]}: {event['name']}")
    for session_id in missing:
        print(f"NOTICE: {session_id} is confirmed but has no intervals_workout; skipping")
    if not apply:
        print("DRY RUN: no API calls, events created or deleted")
        return
    if not key:
        raise RuntimeError("INTERVALS_API_KEY missing. Set it in GitHub Actions secrets.")
    params = urllib.parse.urlencode({"oldest": today.isoformat(), "newest": end.isoformat()})
    existing = api_request("GET", "?" + params, key)
    if not isinstance(existing, list):
        raise RuntimeError("Unexpected event list from Intervals.icu; aborting")
    upsert, stale, skipped, unchanged = select_changes(desired, existing, protected, today)
    print(f"Already up-to-date: {len(unchanged)}; manual workouts protected: {len(skipped)}")
    for day in skipped:
        print(f"NOTICE: running workout already exists on {day}; manual entry preserved")
    if upsert:
        result = api_request("POST", "/bulk?upsert=true", key, upsert)
        if not isinstance(result, list) or len(result) != len(upsert):
            raise RuntimeError("Intervals.icu returned an unexpected upload result")
        for entry in result:
            steps = (entry.get("workout_doc") or {}).get("steps") or []
            if not steps:
                raise RuntimeError("A workout was uploaded but parsed steps are missing; check Intervals.icu")
            if not all(step.get("pace") for step in steps):
                raise RuntimeError("A workout was uploaded without structured pace targets")
            duration = (entry.get("workout_doc") or {}).get("duration")
            if not duration:
                raise RuntimeError("A workout was uploaded without a calculated duration")
            print(f"Validated structured workout for {str(entry.get('start_date_local', ''))[:10]}:"
                  f" {len(steps)} steps; {round(duration / 60)} min; pace targets present")
        print(f"Created/updated: {len(upsert)}")
    if stale:
        api_request("PUT", "/bulk-delete", key, stale)
        print(f"Deleted obsolete future workouts created by this integration: {len(stale)}")
    print("Sync complete. Check Intervals.icu, then Garmin Connect.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true", help="Make authenticated API calls")
    parser.add_argument(
        "--today",
        default=datetime.now(ZoneInfo("Europe/Rome")).date().isoformat(),
        help="Calendar day YYYY-MM-DD",
    )
    parser.add_argument("--days", type=int, default=7, help="Days ahead (default 7)")
    args = parser.parse_args()
    if not 1 <= args.days <= 14:
        parser.error("--days must be between 1 and 14")
    plan = json.loads(PLAN_PATH.read_text(encoding="utf-8"))
    try:
        sync(plan, date.fromisoformat(args.today), args.days, args.apply, os.getenv("INTERVALS_API_KEY", ""))
    except (RuntimeError, ValueError) as error:
        print(f"ERROR: {error}", file=sys.stderr)
        raise SystemExit(1)


if __name__ == "__main__":
    main()
