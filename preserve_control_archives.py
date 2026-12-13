"""Retain verified GKG files for preregistered weeks from the collector's cache."""

import argparse
import shutil
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from archive_ingest import checksum
from daily_gkg import read_json
from gdelt_http import write_json
from prospective_gkg import PLAN


def stage(state, scratch, output, days):
    slots = read_json(PLAN, {})["slots"]
    files = read_json(state / "ledger.json", {})["days"]
    stored = {}
    for slot in slots:
        day = slot["day"]
        if day not in days:
            continue
        verified = files.get(day, {}).get("files", {})
        for name in slot["files"]:
            stored_hash = verified.get(name, {}).get("sha256")
            path = scratch / name
            if stored_hash and path.is_file() and checksum(path) == stored_hash:
                output.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(path, output / name)
                stored[name] = stored_hash
    if stored:
        write_json(output / "sha256.json", stored)
    return len(stored)


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--state", type=Path, required=True)
    cli.add_argument("--scratch", type=Path, required=True)
    cli.add_argument("--output", type=Path, required=True)
    cli.add_argument("--retry-day", type=date.fromisoformat)
    args = cli.parse_args()
    today = datetime.now(timezone.utc).date()
    days = {str(today - timedelta(days=offset)) for offset in range(1, 4)}
    if args.retry_day:
        days.add(args.retry_day.isoformat())
    print(stage(args.state, args.scratch, args.output, days))
