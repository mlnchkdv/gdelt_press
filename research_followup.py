"""Freeze a holdout and collect only the GKG files in its registered schedule."""

import argparse
import hashlib
import json
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zipfile import ZipFile

from collect_extended import DATA, ROOT, fetch
from event_windows import EVENTS
from gdelt_http import utc_now, write_json
from gkg import ARCHIVE_ROOT
from research_audit import EVIDENCE, read_member, table

VERSION = "research-followup-1"
START, END = date(2026, 11, 6), date(2026, 11, 12)
INTERVAL = 5
PLAN = "followup-plan.json"
LOG = "followup-archive-log.json"
FOLDER = "followup-archives"
DICTIONARY = ("analyze_extended.py", "cis_memory.py", "research_audit.py", "catalog.py",
              "research.py", "gkg.py", "topics.json", "extended_aliases.json")
REFERENCE = ("sources-2018.txt", "affinity-2021.csv")


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def order(key, item):
    return hashlib.sha256(f"{VERSION}/{key}/{item}".encode()).digest()


def freeze_rules(folder):
    files = {path: digest(ROOT / path) for path in DICTIONARY}
    files.update({f"reference/{name}": digest(folder / "reference" / name) for name in REFERENCE})
    return files


def filenames(day, clock):
    stamp = str(day).replace("-", "") + clock.replace(":", "") + "00"
    return [stamp + suffix + ".gkg.csv.zip" for suffix in ("", ".translation")]


def make_plan(folder):
    with ZipFile(folder / EVIDENCE) as archive:
        stats = read_member(archive, "statistics.json")
        original = {r["filename"]: r["sha256"] for r in table(archive, "archive_audit.csv")}
        old = read_member(archive, "research-validation.json")["comparison"]
    prior = {name: row["sha256"] for name, row in old["archive_log"].items() if row["status"] == "ok"}
    holdout = []
    for offset in range((END - START).days + 1):
        day = START + timedelta(days=offset)
        for half in range(2):
            slot = min(range(half * 48, (half + 1) * 48), key=lambda x: order(f"holdout/{day}/{half}", x))
            clock = f"{slot // 4:02d}:{slot % 4 * 15:02d}"
            holdout.append({"day": str(day), "clock": clock, "files": filenames(day, clock)})
    anniversary = []
    for key, definition in EVENTS.items():
        existing = [r for r in old["coverage"] if r["event"] == key]
        for row in existing:
            anniversary.append({"event": key, "offset": row["offset"], "clock": row["clock"], "roles": ["prior"]})
        clocks = [r["clock"] for r in existing if r["offset"] == 0]
        by_window = {(r["offset"], r["clock"]): r for r in anniversary if r["event"] == key}
        for offset in (-14, -7, 0):
            for clock in clocks:
                target = by_window.get((offset, clock))
                if target:
                    target["roles"].append("weekday_control")
                else:
                    anniversary.append({"event": key, "offset": offset, "clock": clock, "roles": ["weekday_control"]})
        for offset in (-1, 0, 1):
            selected = {int(r["clock"][:2]) // 6 for r in existing if r["offset"] == offset}
            current_day = date.fromisoformat(definition["2026"]) + timedelta(days=offset)
            clocks = [f"{i // 4:02d}:{i % 4 * 15:02d}" for i in range(96) if i // 24 not in selected]
            eligible = [clock for clock in clocks if set(filenames(current_day, clock)) <= original.keys()]
            extra = min(eligible, key=lambda x: order(f"anniversary/{key}/{offset}", x))
            anniversary.append({"event": key, "offset": offset, "clock": extra, "roles": ["extra_near"]})
    files = {}
    for entry in anniversary:
        entry["days"] = {year: str(date.fromisoformat(EVENTS[entry["event"]][year]) + timedelta(days=entry["offset"]))
                         for year in ("2025", "2026")}
        entry["files"] = {year: filenames(day, entry["clock"]) for year, day in entry["days"].items()}
    all_names = [name for row in holdout for name in row["files"]]
    all_names += [name for row in anniversary for year in ("2025", "2026") for name in row["files"][year]]
    for name in dict.fromkeys(all_names):
        if name in original:
            files[name] = {"directory": "archives", "sha256": original[name]}
        elif name in prior:
            files[name] = {"directory": "comparison-archives", "sha256": prior[name]}
        else:
            files[name] = {"directory": FOLDER, "url": ARCHIVE_ROOT + name}
    return {"version": VERSION, "run_id": stats["run_id"], "rule_hashes": freeze_rules(folder),
            "holdout_start": str(START), "holdout_end": str(END), "holdout": holdout,
            "anniversary": anniversary, "files": files, "minimum_interval_seconds": INTERVAL}


def collect(folder, limit):
    planned = folder / PLAN
    expected = make_plan(folder)
    if planned.is_file():
        current = json.loads(planned.read_bytes())
        if {key: value for key, value in current.items() if key != "registered_utc"} != expected:
            raise ValueError("Сохранённый план или зафиксированные правила изменились")
    else:
        write_json(planned, expected | {"registered_utc": utc_now()})
    resume(folder, limit)


def load_plan(folder):
    plan = json.loads((folder / PLAN).read_bytes())
    if plan["rule_hashes"] != freeze_rules(folder):
        raise ValueError("Исходные файлы зафиксированного словаря изменились")
    return plan


def resume(folder, limit, plan=None, log_name=LOG):
    plan = load_plan(folder) if plan is None else plan
    log_path = folder / log_name
    interval = plan["minimum_interval_seconds"]
    log = json.loads(log_path.read_bytes()) if log_path.is_file() else {"files": {}, "not_before": 0}
    target_folder = folder / FOLDER
    target_folder.mkdir(exist_ok=True)
    sent = 0
    for name, source in plan["files"].items():
        if source["directory"] != FOLDER:
            continue
        path = target_folder / name
        previous = log["files"].get(name, {})
        if previous.get("status") == "ok" and path.is_file() and path.stat().st_size == previous["bytes"]:
            continue
        if sent >= limit:
            break
        pause = log["not_before"] - time.time()
        if pause > 120:
            print("Действует длительная пауза источника. Журнал сохранён.", flush=True)
            break
        if pause > 0:
            time.sleep(pause)
        started = time.time()
        when = utc_now()
        result, delay = fetch({"url": source["url"]}, path)
        history = previous.get("attempts", []) + [{"started_utc": when, "status": result["status"],
                                                  "http_status": result.get("http_status")}]
        log["files"][name] = result | {"url": source["url"], "attempts": history}
        log["not_before"] = max(started + interval, time.time() + delay)
        write_json(log_path, log)
        sent += 1
        if sent == 1 or sent % 8 == 0 or result["status"] != "ok":
            print(f"{sent}: {name} {result['status']} {result.get('http_status')}", flush=True)
        if result.get("http_status") in (429, 503):
            print("Получен сигнал ограничения GDELT. Сбор приостановлен.", flush=True)
            break
    print(f"Попыток в запуске: {sent}; доступных файлов: {sum(r['status'] == 'ok' for r in log['files'].values())}", flush=True)


def verified_files(folder, plan, names=None, log_name=LOG):
    path = folder / log_name
    log = json.loads(path.read_bytes()) if path.is_file() else {"files": {}}
    resolved = {}
    for name, spec in plan["files"].items():
        if names is not None and name not in names:
            continue
        target = folder / spec["directory"] / name
        current = log["files"].get(name, {})
        wanted = spec.get("sha256") or current.get("sha256")
        if target.is_file() and wanted:
            if digest(target) != wanted:
                raise ValueError(f"Контрольный хеш не совпал: {name}")
            resolved[name] = target
    return resolved, log


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--data", type=Path, default=DATA)
    cli.add_argument("--limit", type=int, default=80)
    args = cli.parse_args()
    if not 0 <= args.limit <= 80:
        cli.error("--limit должен быть от 0 до 80")
    collect(args.data, args.limit)
