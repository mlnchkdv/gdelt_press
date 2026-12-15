"""Check the latest GKG slot and dispatch the existing collector if needed."""

import argparse
import json
import logging
import os
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from logging.handlers import RotatingFileHandler
from urllib.error import URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from monitor_gkg import SCHEDULE_UTC, STATUS


WORKFLOW = "https://api.github.com/repos/mlnchkdv/gdelt_press/actions/workflows/452476559"
GRACE = timedelta(minutes=45)
PENDING = {"planned", "waiting", "partial"}


def backup_slot(now):
    deadline = now - GRACE
    slots = [deadline.replace(hour=int(slot[:2]), minute=int(slot[3:]), second=0, microsecond=0)
             for slot in SCHEDULE_UTC]
    return max(slot if slot <= deadline else slot - timedelta(days=1) for slot in slots)


def decision(journal, runs, slot, now):
    recent = [run for run in runs if datetime.fromisoformat(run["created_at"]) >= slot]
    native = [run for run in recent if run["event"] == "schedule"]
    evidence = ", ".join(f"{run['id']} ({run['conclusion'] or run['status']})" for run in native)
    prefix = f"GitHub slot {slot.isoformat()}: {evidence or 'no schedule event'}"

    if any(run["status"] != "completed" for run in runs):
        return False, f"{prefix}. The collector is already queued or running."
    if any(run["conclusion"] == "success" for run in native):
        return False, f"{prefix}. A scheduled collector completed."
    if any(run["event"] == "workflow_dispatch" for run in recent):
        return False, f"{prefix}. A dispatch was already made for this collection window."
    if journal.get("retry_utc") and datetime.fromisoformat(journal["retry_utc"]) > now:
        return False, f"{prefix}. GDELT cooldown until {journal['retry_utc']}."

    yesterday = (slot.date() - timedelta(days=1)).isoformat()
    rows = journal["days"] + journal.get("extra_days", [])
    pending = any(day["day"] <= yesterday and day["state"] in PENDING for day in rows)
    if journal.get("continuous") and (journal.get("last_complete_day") or "") < yesterday:
        pending = True
    if not pending:
        return False, f"{prefix}. No pending GKG day through {yesterday}."
    return True, f"{prefix}. Pending GKG coverage through {yesterday}."


def git_token():
    env = os.environ | {"GIT_TERMINAL_PROMPT": "0", "GCM_INTERACTIVE": "never"}
    result = subprocess.run(["git", "credential", "fill"], input="protocol=https\nhost=github.com\n\n",
                            capture_output=True, encoding="utf-8", timeout=15, env=env,
                            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    fields = dict(line.split("=", 1) for line in result.stdout.splitlines() if "=" in line)
    if result.returncode or not fields.get("password"):
        raise ValueError("Git credential manager has no usable GitHub credential.")
    return fields["password"]


def main(check_only):
    now = datetime.now(timezone.utc)
    slot = backup_slot(now)
    request = Request(f"{STATUS}?{urlencode({'t': int(now.timestamp())})}", headers={"Cache-Control": "no-cache"})
    with urlopen(request, timeout=15) as response:
        journal = json.load(response)
    if journal.get("schema") != 1 or not isinstance(journal.get("days"), list):
        raise ValueError("Unexpected GKG journal schema.")

    headers = {"Authorization": f"Bearer {git_token()}", "Accept": "application/vnd.github+json",
               "User-Agent": "GDELT-Scheduled-Fallback"}
    request = Request(f"{WORKFLOW}/runs?per_page=30", headers=headers)
    with urlopen(request, timeout=15) as response:
        runs = json.load(response)["workflow_runs"]
    needed, message = decision(journal, runs, slot, now)
    logging.info(message)
    if not needed or check_only:
        return

    payload = {"ref": "main", "inputs": {"fallback_for": slot.isoformat()}}
    request = Request(f"{WORKFLOW}/dispatches", data=json.dumps(payload).encode("utf-8"), method="POST",
                      headers=headers | {"Content-Type": "application/json"})
    with urlopen(request, timeout=15) as response:
        if response.status not in {200, 201, 204}:
            raise ValueError(f"Unexpected dispatch response HTTP {response.status}.")
        logging.info("GitHub accepted the fallback dispatch for %s (HTTP %s).", slot.isoformat(), response.status)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check-only", action="store_true", help="Read the journal and Actions without dispatching.")
    parser.add_argument("--log")
    args = parser.parse_args()
    handlers = [logging.StreamHandler()] if sys.stderr else []
    if args.log:
        handlers.append(RotatingFileHandler(args.log, maxBytes=262144, backupCount=2, encoding="utf-8"))
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s", handlers=handlers)
    try:
        main(args.check_only)
    except (OSError, URLError, ValueError, KeyError, subprocess.SubprocessError) as error:
        logging.error("GKG fallback check failed: %s", error)
        raise SystemExit(1) from None
