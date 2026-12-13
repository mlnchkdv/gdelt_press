"""Collect a pre-specified, balanced sample of public GKG archives."""

import argparse
import hashlib
import json
import os
import shutil
import time
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from gdelt_http import USER_AGENT, retry_after, utc_now, write_json
from gkg import ARCHIVE_ROOT

ROOT = Path(__file__).resolve().parent
DATA = ROOT / "data" / "extended"
START = datetime(2026, 11, 13, tzinfo=timezone.utc)
DAYS = 28
SEED = "gdelt-historical-memory-2026-12-11/v1"
MAX_BYTES = 160 * 1024 * 1024
BULK_INTERVAL = 2.5


def plan(windows_per_stratum=1, *, start=START, days=DAYS):
    """Choose distinct quarter-hours per UTC stratum, retaining the original draw."""
    if windows_per_stratum not in {1, 2}:
        raise ValueError("Поддерживаются одно или два окна в шестичасовой страте.")
    for day in range(days):
        date = start + timedelta(days=day)
        for stratum in range(4):
            key = f"{SEED}/{date.date().isoformat()}/{stratum}"
            slot = int.from_bytes(hashlib.sha256(key.encode()).digest()[:8], "big") % 24
            offset = 1 + int.from_bytes(hashlib.sha256(f"{key}/second-window".encode()).digest()[:8], "big") % 23
            for draw, chosen in enumerate((slot, (slot + offset) % 24)[:windows_per_stratum]):
                slot_start = date + timedelta(hours=6 * stratum, minutes=15 * chosen)
                for stream, suffix in (("main", ""), ("translation", ".translation")):
                    stamp = slot_start.strftime("%Y%m%d%H%M%S")
                    filename = f"{stamp}{suffix}.gkg.csv.zip"
                    entry = {
                        "filename": filename, "url": ARCHIVE_ROOT + filename, "day": date.date().isoformat(),
                        "start_utc": slot_start.isoformat(), "stratum_utc": stratum, "stream": stream,
                        "slot_in_stratum": chosen, "planned_probability": windows_per_stratum / 24,
                    }
                    if windows_per_stratum > 1:
                        entry["draw"] = draw + 1
                    yield entry


def fetch(item, target):
    part = target.with_name("." + target.name + ".part")
    digest, size = hashlib.sha256(), 0
    try:
        request = Request(item["url"], headers={"User-Agent": USER_AGENT})
        with urlopen(request, timeout=16) as response, part.open("wb") as stream:
            length = response.headers.get("Content-Length")
            for chunk in iter(lambda: response.read(1024 * 1024), b""):
                size += len(chunk)
                if size > MAX_BYTES:
                    raise ValueError("archive exceeds file size limit")
                digest.update(chunk)
                stream.write(chunk)
        if length and size != int(length):
            raise ValueError("archive length does not match Content-Length")
        with zipfile.ZipFile(part) as checked:
            contents = checked.infolist()
            if len(contents) != 1 or not contents[0].filename.lower().endswith(".csv"):
                raise ValueError("unexpected archive directory")
        os.replace(part, target)
        return {"status": "ok", "http_status": 200, "sha256": digest.hexdigest(), "bytes": size}, 0
    except HTTPError as exc:
        with exc:
            delay = retry_after(exc.headers.get("Retry-After"), 120 if exc.code == 429 else 30)
        return {"status": "http_error", "http_status": exc.code, "error": str(exc)}, delay if exc.code in {429, 503} else 0
    except (OSError, URLError, ValueError, zipfile.BadZipFile) as exc:
        return {"status": "unavailable", "http_status": None, "error": str(exc)}, 2
    finally:
        part.unlink(missing_ok=True)


def collect(folder, attempts, limit=None, windows_per_stratum=None):
    archives = folder / "archives"
    archives.mkdir(parents=True, exist_ok=True)
    ledger_path = folder / "archive-manifest.json"
    ledger = json.loads(ledger_path.read_text(encoding="utf-8")) if ledger_path.exists() else {"files": {}}
    old_windows = ledger.get("windows_per_stratum", 1)
    window_count = old_windows if windows_per_stratum is None else windows_per_stratum
    if ledger.get("plans", list(plan(old_windows))) != list(plan(old_windows)) or window_count < old_windows:
        raise ValueError("Предварительный план выборки расходится с журналом.")
    selection = list(plan(window_count))
    ledger.update(seed=SEED, start_utc=START.isoformat(), end_exclusive_utc=(START + timedelta(days=DAYS)).isoformat(),
                  design=f"SHA-256, {window_count} quarter-hours per six-hour UTC stratum, both GKG streams",
                  windows_per_stratum=window_count, bulk_min_interval_seconds=BULK_INTERVAL, plans=selection)
    write_json(ledger_path, ledger)
    # Interleave weeks and retain file pairs when an upstream outage interrupts a pass.
    ordered = sorted(selection, key=lambda a: (a["stratum_utc"], (datetime.fromisoformat(a["day"]) - START.replace(tzinfo=None)).days % 7,
                                              a["day"], a["start_utc"], a["stream"]))
    consecutive_errors = sent = 0
    next_request = ledger.get("next_request_timestamp", 0.0)
    for pass_number in range(attempts):
        for item in ordered:
            name = item["filename"]
            state = ledger["files"].get(name, {})
            target = archives / name
            if state.get("status") == "ok" and target.is_file() and target.stat().st_size == state["bytes"]:
                continue
            if state.get("http_status") in {404, 410}:
                continue
            if limit is not None and sent >= limit:
                return
            if shutil.disk_usage(folder).free < 450 * 1024 * 1024:
                raise OSError("Свободного места осталось меньше 450 МБ.")
            wait = next_request - time.time()
            if wait > 120:
                print(f"Пауза источника до {datetime.fromtimestamp(next_request, timezone.utc).isoformat()}.", flush=True)
                return
            if wait > 0:
                time.sleep(wait)
            started = time.time()
            outcome, delay = fetch(item, target)
            sent += 1
            history = state.get("history", []) + [
                {"utc": utc_now(), "status": outcome["status"], "http_status": outcome["http_status"],
                 "error": outcome.get("error")}
            ]
            ledger["files"][name] = outcome | {"history": history}
            ledger["updated_utc"] = utc_now()
            next_request = max(started + BULK_INTERVAL, time.time() + delay)
            ledger["next_request_timestamp"] = next_request
            write_json(ledger_path, ledger)
            if outcome["status"] == "ok":
                consecutive_errors = 0
            else:
                consecutive_errors += 1
                print("archive", name, outcome["status"], outcome["http_status"], outcome.get("error"), flush=True)
            if sent == 1 or sent % 10 == 0:
                received = sum(row["status"] == "ok" for row in ledger["files"].values())
                print(f"{received}/{len(selection)} complete ({sent} requests this invocation)", flush=True)
            if delay > 120 or consecutive_errors >= 5:
                print("Upstream deferred; rerun after it recovers. Checkpoint retained.", flush=True)
                return
    received = sum(row["status"] == "ok" for row in ledger["files"].values())
    print(f"Finished with {received}/{len(selection)} complete.", flush=True)


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--data", type=Path, default=DATA)
    cli.add_argument("--attempts", type=int, default=2, choices=(1, 2, 3))
    cli.add_argument("--limit", type=int)
    cli.add_argument("--windows-per-stratum", type=int, choices=(1, 2))
    args = cli.parse_args()
    collect(args.data, args.attempts, args.limit, args.windows_per_stratum)
