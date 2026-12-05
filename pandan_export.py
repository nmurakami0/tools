#!/usr/bin/env python3
"""Export Pandan (https://sindresorhus.com/pandan) sessions to monthly JSON files in a git repo.

Pandan keeps only ~120 days of history. Running this daily merges every session into
<repo>/sessions/YYYY-MM.json, never deleting sessions Pandan has pruned, then commits and pushes.
"""
import argparse
import json
import plistlib
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

# Pandan は sandbox 化されているため、設定はコンテナ内の plist に保存される
PANDAN_DOMAIN = Path.home() / "Library/Containers/com.sindresorhus.Pandan/Data/Library/Preferences/com.sindresorhus.Pandan"
DEFAULT_REPO = Path.home() / "projects/src/pandan-history"
# dateRange は Apple の基準日 (2001-01-01 UTC) からの経過秒
APPLE_EPOCH = datetime(2001, 1, 1, tzinfo=timezone.utc)
DEFAULT_TZ = "Asia/Tokyo"


class ExportError(Exception):
    pass


def read_plist(plist_path=None):
    """Return the Pandan preferences dict.

    By default it goes through `defaults export` (cfprefsd), which also sees values the app has not
    flushed to disk yet. A path is read directly, for tests.
    """
    if plist_path:
        try:
            with open(plist_path, "rb") as f:
                return plistlib.load(f)
        except (OSError, plistlib.InvalidFileException) as e:
            raise ExportError(f"cannot read {plist_path}: {e}") from e
    proc = subprocess.run(["defaults", "export", str(PANDAN_DOMAIN), "-"], capture_output=True)
    if proc.returncode != 0:
        raise ExportError(f"defaults export failed: {proc.stderr.decode().strip()}")
    try:
        return plistlib.loads(proc.stdout)
    except plistlib.InvalidFileException as e:
        raise ExportError(f"defaults export returned an unreadable plist: {e}") from e


def to_iso(seconds, tz):
    return (APPLE_EPOCH + timedelta(seconds=seconds)).astimezone(tz).isoformat(timespec="seconds")


def normalize(entry):
    """Turn one raw Pandan entry into the stored record, keeping dateRange verbatim."""
    start, end = entry["dateRange"]
    tz_name = entry.get("timeZone", {}).get("identifier") or DEFAULT_TZ
    tz = ZoneInfo(tz_name)
    return {
        "id": entry["id"],
        "start": to_iso(start, tz),
        "end": to_iso(end, tz),
        "timeZone": tz_name,
        "dateRange": [start, end],
    }


def parse_sessions(prefs):
    raw = prefs.get("sessions")
    if not isinstance(raw, list) or not raw:
        raise ExportError("no 'sessions' array in Pandan preferences (format changed?)")
    try:
        return [normalize(json.loads(s) if isinstance(s, (str, bytes)) else s) for s in raw]
    except (KeyError, ValueError, TypeError) as e:
        raise ExportError(f"unexpected session entry format: {e}") from e


def month_of(record):
    # start は記録自身のタイムゾーンで ISO 化済みなので、先頭7文字がその地域での年月になる
    return record["start"][:7]


def load_existing(sessions_dir):
    records = {}
    for path in sorted(sessions_dir.glob("*.json")):
        for r in json.loads(path.read_text()):
            records[r["id"]] = r
    return records


def merge(existing, incoming):
    """Add new ids and replace changed ones; ids no longer in Pandan are kept."""
    merged = dict(existing)
    added = updated = 0
    for r in incoming:
        old = merged.get(r["id"])
        if old is None:
            added += 1
        elif old != r:
            updated += 1
        else:
            continue
        merged[r["id"]] = r
    return merged, added, updated


def render(records):
    """One session per line inside a JSON array, so git diffs stay line-based."""
    lines = [json.dumps(r, ensure_ascii=False, separators=(",", ":")) for r in records]
    return "[\n" + ",\n".join(lines) + "\n]\n"


def write_months(sessions_dir, records):
    """Write each month's file; return the months whose content changed."""
    by_month = {}
    for r in sorted(records.values(), key=lambda r: (r["dateRange"][0], r["id"])):
        by_month.setdefault(month_of(r), []).append(r)
    sessions_dir.mkdir(parents=True, exist_ok=True)
    changed = []
    for month, rs in sorted(by_month.items()):
        path = sessions_dir / f"{month}.json"
        text = render(rs)
        if not path.exists() or path.read_text() != text:
            path.write_text(text)
            changed.append(month)
    return changed


def git(repo, *args):
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True)


def commit_and_push(repo, added, updated, push=True):
    git(repo, "add", "sessions")
    if subprocess.run(["git", "-C", str(repo), "diff", "--cached", "--quiet"]).returncode == 0:
        return False
    today = datetime.now(ZoneInfo(DEFAULT_TZ)).date()
    git(repo, "commit", "-m", f"data: pandan sessions as of {today} (+{added} new, {updated} updated)")
    if push:
        git(repo, "push")
    return True


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--repo", type=Path, default=DEFAULT_REPO, help="data repository (default: %(default)s)")
    ap.add_argument("--plist", type=Path, help="read this plist file instead of `defaults export`")
    ap.add_argument("--dry-run", action="store_true", help="report what would change; write nothing")
    ap.add_argument("--no-commit", action="store_true", help="write files but do not commit")
    ap.add_argument("--no-push", action="store_true", help="commit but do not push")
    args = ap.parse_args(argv)

    stamp = datetime.now().astimezone().isoformat(timespec="seconds")
    try:
        incoming = parse_sessions(read_plist(args.plist))
        sessions_dir = args.repo / "sessions"
        merged, added, updated = merge(load_existing(sessions_dir), incoming)
        months = sorted({month_of(r) for r in incoming})
        print(f"[{stamp}] pandan: {len(incoming)} sessions ({months[0]}..{months[-1]}); "
              f"stored: {len(merged)}; +{added} new, {updated} updated")
        if args.dry_run:
            return 0
        changed = write_months(sessions_dir, merged)
        if not changed:
            print("no changes")
            return 0
        print(f"wrote: {', '.join(changed)}")
        if not args.no_commit:
            committed = commit_and_push(args.repo, added, updated, push=not args.no_push)
            print("committed" + ("" if args.no_push else " and pushed") if committed else "nothing to commit")
    except ExportError as e:
        print(f"[{stamp}] error: {e}", file=sys.stderr)
        return 1
    except subprocess.CalledProcessError as e:
        print(f"[{stamp}] git {' '.join(e.cmd[3:])} failed: {e.stderr.strip()}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
