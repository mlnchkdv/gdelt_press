"""Collect and document a dated GKG pilot without updating the published study."""

import argparse
import hashlib
import json
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import BadZipFile

from archive_ingest import checksum, inspect_zip
from catalog import ROOT, load_catalog
from collect_extended import SEED, fetch, plan
from exports import csv_bytes
from gdelt_http import utc_now, write_json
from gkg_analysis import REGIONS, calculate
from monitor_gkg import SCHEDULE_UTC


PILOT_DAYS = 7
FILES_PER_RUN = 16
INTERVAL_SECONDS = 15
MAX_MISSING_ATTEMPTS = 3
CATCHUP_DAYS = 2
FINAL_STATES = {"complete", "incomplete"}
CODES = {"ALL", "CIS9"} | REGIONS["CIS9"]
FIELDS = ("topic_id", "country_fips", "baseline_urls", "matched_urls", "share_pct", "tone_n", "tone_mean")
CSV_COLUMNS = ("Источник", "День UTC", "SHA-256 входных файлов", "Полные пары", "Карточка", "Страна источника",
               "Уникальные URL в базе", "URL-кандидаты", "Доля кандидатов, %", "URL с тоном", "Средний V2Tone")
METHOD_FILES = ("topics.json", "extended_aliases.json", "data/extended/reference/sources-2018.txt",
                "data/extended/reference/affinity-2021.csv")


def read_json(path, default):
    return json.loads(path.read_bytes()) if path.is_file() else default


def archive_plan(day):
    start = datetime.combine(day, datetime.min.time(), timezone.utc)
    return list(plan(2, start=start, days=1))


def cached(path, previous):
    if not path.is_file():
        return None
    try:
        if previous.get("sha256"):
            if path.stat().st_size == previous.get("bytes") and checksum(path) == previous["sha256"]:
                return previous | {"status": "ok", "misses": 0}
        else:
            inspect_zip(path)
            return {"status": "ok", "http_status": 200, "bytes": path.stat().st_size, "sha256": checksum(path)}
    except (OSError, ValueError, BadZipFile):
        pass
    return None


def complete_archives(available):
    slots = {}
    for item, path, digest in available:
        slots.setdefault(item["start_utc"], []).append((path, digest))
    return [entry for _, pair in sorted(slots.items()) if len(pair) == 2 for entry in pair]


def summarize(day, complete, state_path):
    if not complete:
        return None
    fingerprint = hashlib.sha256(json.dumps([(p.name, h) for p, h in complete]).encode()).hexdigest()
    output = state_path / "days" / f"{day}.json"
    previous = read_json(output, {})
    if previous.get("inputs_sha256") == fingerprint:
        return previous["summary"]
    registry = load_catalog()
    result = calculate([p for p, _ in complete], {"settings": {
        "topic_ids": [topic["id"] for topic in registry["topics"]], "start": day, "end": day,
    }})
    if result["archive_coverage"][0]["paired_slots"] != len(complete) // 2:
        raise ValueError("Число прочитанных пар расходится с журналом.")
    all_links = {item["normalized_url"] for item in result["articles"]}
    cis_links = {item["normalized_url"] for item in result["articles"] if item["sourcecountry"] in REGIONS["CIS9"]}
    panel = [{field: row.get(field) for field in FIELDS} for row in result["gkg_series"]
             if row["grain"] == "day" and row["country_fips"] in CODES]
    baselines = {row["country_fips"]: row["baseline_urls"] for row in panel}
    summary = {"pairs": len(complete) // 2, "candidates": len(all_links), "cis9_candidates": len(cis_links),
               "baseline": baselines["ALL"], "cis9_baseline": baselines["CIS9"]}
    output.parent.mkdir(exist_ok=True)
    write_json(output, {
        "day_utc": day, "source": "GDELT GKG 2.1", "inputs_sha256": fingerprint,
        "archives": [{"name": p.name, "sha256": h} for p, h in complete],
        "registry_version": result["settings"]["registry_version"],
        "dictionary_sha256": result["settings"]["dictionary_sha256"], "summary": summary, "rows": panel,
    })
    return summary


def daily_csv(data):
    base = (data["source"], data["day_utc"], data["inputs_sha256"], data["summary"]["pairs"])
    return csv_bytes((dict(zip(CSV_COLUMNS, (*base, *(row[field] for field in FIELDS)))) for row in data["rows"]),
                     CSV_COLUMNS)


def publish_csv(folder, data):
    content = daily_csv(data)
    digest = hashlib.sha256(content).hexdigest()
    name = f"{data['day_utc']}-{digest[:12]}.csv"
    target = folder / "days" / name
    if not target.is_file() or checksum(target) != digest:
        with TemporaryDirectory(prefix="gdelt-csv-", dir=folder.parent) as temp:
            staging = Path(temp) / name
            staging.write_bytes(content)
            staging.replace(target)
    return {"name": name, "sha256": digest}


def day_status(folder, ledger, day, today):
    key = day.isoformat()
    recorded = ledger["days"].get(key, {})
    data = read_json(folder / "days" / f"{key}.json", {})
    summary = data.get("summary") or {}
    files = recorded.get("files", {})
    missing = [item["filename"] for item in archive_plan(day) if files.get(item["filename"], {}).get("status") != "ok"]
    return {"day": key, "state": recorded.get("state", "waiting" if day < today else "planned"),
            "files": sum(file["status"] == "ok" for file in recorded.get("files", {}).values()),
            "pairs": summary.get("pairs", 0), "summary": summary or None,
            "csv": publish_csv(folder, data) if summary else None,
            "missing_files": missing,
            "last_attempts": {name: {field: files[name].get(field) for field in ("status", "http_status", "checked_utc")}
                              for name in missing if name in files}}


def status_file(folder, ledger, pilot, diagnostics, today):
    days = [day_status(folder, ledger, day, today) for day in pilot]
    now = time.time()
    retry = ledger.get("pause_until", 0)
    write_json(folder / "status.json", {"schema": 1, "source": "GDELT GKG 2.1", "from": pilot[0].isoformat(),
               "to": pilot[-1].isoformat(), "last_run_utc": ledger.get("last_run_utc"),
               "first_run_utc": ledger.get("first_run_utc"),
               "last_scheduled_utc": ledger.get("last_scheduled_utc"), "last_complete_day": ledger.get("last_complete_day"),
               "schedule_utc": list(SCHEDULE_UTC), "last_trigger": ledger.get("last_trigger"),
               "last_scheduled_run": ledger.get("last_scheduled_run"),
               "last_fallback_run": ledger.get("last_fallback_run"),
               "completed_days": sum(item["state"] == "complete" for item in days),
               "pilot_finished": all(item["state"] in FINAL_STATES for item in days),
               "continuous": ledger.get("continuous", False), "expected_pairs": 8, "expected_files": 16,
               "retry_utc": datetime.fromtimestamp(retry, timezone.utc).isoformat() if retry > now else None,
               "retry_http_status": ledger.get("pause_http_status") if retry > now else None,
               "days": days, "extra_days": [day_status(folder, ledger, day, today) for day in diagnostics]})


def collect(folder, scratch, first, today, *, limit=FILES_PER_RUN, downloader=fetch, backfill=(), event="manual",
            retry_day=None, run_id=None, cron=None, fallback_for=None):
    folder.mkdir(parents=True, exist_ok=True)
    scratch.mkdir(parents=True, exist_ok=True)
    ledger_path = folder / "ledger.json"
    setup = {"schema": 1, "pilot_start": first.isoformat(), "seed": SEED,
             "method_sha256": {name: checksum(ROOT / name) for name in METHOD_FILES}}
    ledger = read_json(ledger_path, setup | {"days": {}})
    if any(ledger.get(key) != value for key, value in setup.items()):
        raise ValueError("План сбора расходится с сохранённым манифестом.")
    if event not in {"manual", "schedule", "recovery", "push", "workflow_dispatch"}:
        raise ValueError("Неизвестный тип запуска.")
    if fallback_for:
        slot = datetime.fromisoformat(fallback_for)
        if (event != "workflow_dispatch" or not run_id or retry_day or slot.utcoffset() != timedelta(0)
                or slot.strftime("%H:%M") not in SCHEDULE_UTC or slot.second or slot.microsecond
                or slot > datetime.now(timezone.utc)):
            raise ValueError("Неверный слот резервного сбора.")
    pilot = [first + timedelta(days=i) for i in range(PILOT_DAYS)]
    if any(day >= today or day >= first for day in backfill):
        raise ValueError("Восстановить можно завершённые дни перед началом пилота.")
    repairs = set(backfill) | {date.fromisoformat(day) for day in ledger.get("backfill", [])}
    ledger["backfill"] = sorted(day.isoformat() for day in repairs)
    reopened = set(ledger.get("reopened_days", []))
    if retry_day is not None:
        key = retry_day.isoformat()
        record = ledger["days"].get(key)
        if retry_day >= today or not record or record["state"] != "incomplete":
            raise ValueError("Выберите завершённый календарный день со статусом «Есть пропуски».")
        record["state"] = "partial"
        for file in record["files"].values():
            if file["status"] != "ok":
                file["misses"] = 0
        reopened.add(key)
    ledger["reopened_days"] = sorted(reopened)
    sent = 0
    ledger.setdefault("first_run_utc", ledger.get("last_run_utc") or utc_now())
    ledger["last_run_utc"] = utc_now()
    ledger["last_trigger"] = {"event": event, "run_id": run_id, "cron": cron}
    if event == "schedule":
        ledger["last_scheduled_utc"] = ledger["last_run_utc"]
        ledger["last_scheduled_run"] = ledger["last_trigger"]
    if fallback_for:
        ledger["last_trigger"]["fallback_for"] = slot.isoformat()
    write_json(ledger_path, ledger)

    def pilot_accepted():
        return bool(ledger.get("last_scheduled_utc") or ledger.get("last_fallback_run")) and all(
            ledger["days"].get(day.isoformat(), {}).get("state") == "complete" for day in pilot)

    ledger["continuous"] = pilot_accepted()
    following = pilot[-1] + timedelta(days=1)
    if ledger["continuous"]:
        ongoing = {following + timedelta(days=i) for i in range(max(0, (today - following).days))}
    else:
        ongoing = set()
    due = sorted(day for day in repairs | set(pilot) | ongoing if day < today)
    closed = today > first + timedelta(days=PILOT_DAYS + CATCHUP_DAYS)
    for day in due:
        key = day.isoformat()
        record = ledger["days"].setdefault(key, {"state": "waiting", "files": {}})
        if record["state"] in FINAL_STATES:
            continue
        if closed and day in pilot and key not in reopened:
            record["state"] = "incomplete"
            continue
        available = []
        items = archive_plan(day)
        files = record["files"]
        # Retry missing files before re-fetching an archive evicted from CI scratch space.
        for item in sorted(items, key=lambda row: files.get(row["filename"], {}).get("status") == "ok"):
            name = item["filename"]
            path = scratch / name
            previous = files.get(name, {})
            saved = cached(path, previous)
            if saved:
                files[name] = saved
                available.append((item, path, saved["sha256"]))
                continue
            if previous.get("misses", 0) >= MAX_MISSING_ATTEMPTS or sent == limit:
                continue
            wait = ledger.get("next_request", 0) - time.time()
            if wait > INTERVAL_SECONDS:
                continue
            if wait > 0:
                time.sleep(wait)
            started = time.time()
            ledger["next_request"] = started + INTERVAL_SECONDS
            write_json(ledger_path, ledger)
            response, delay = downloader(item, path)
            sent += 1
            restricted = response["http_status"] in {429, 503}
            ledger["next_request"] = max(ledger["next_request"], time.time() + max(delay, 120 if restricted else 0))
            if restricted:
                ledger["pause_until"] = ledger["next_request"]
                ledger["pause_http_status"] = response["http_status"]
            if response["status"] == "ok" and previous.get("sha256") not in (None, response["sha256"]):
                response = {"status": "integrity_error", "http_status": 200}
                path.unlink(missing_ok=True)
            if response["status"] == "ok":
                try:
                    inspect_zip(path)
                except (OSError, ValueError, BadZipFile):
                    response = {"status": "invalid_archive", "http_status": 200}
                    path.unlink(missing_ok=True)
            if response["status"] == "ok":
                available.append((item, path, response["sha256"]))
            elif previous.get("sha256"):
                # Keep the original pin even when a replacement is unavailable or differs.
                response.update(sha256=previous["sha256"], bytes=previous["bytes"])
            response["misses"] = 0 if response["status"] == "ok" else previous.get("misses", 0) + int(not restricted)
            files[name] = response | {"url": item["url"], "checked_utc": utc_now()}
            write_json(ledger_path, ledger)
        old = read_json(folder / "days" / f"{key}.json", {})
        complete = complete_archives(available)
        analyzed = {(row["name"], row["sha256"]) for row in old.get("archives", [])}
        accessible = {(path.name, digest) for path, digest in complete}
        current = summarize(key, complete, folder) if analyzed <= accessible else old["summary"]
        all_accounted = all(files.get(item["filename"], {}).get("status") == "ok" or
                            files.get(item["filename"], {}).get("misses", 0) >= MAX_MISSING_ATTEMPTS for item in items)
        record["state"] = "complete" if current and current["pairs"] == 8 else (
            "incomplete" if all_accounted and len(available) == sum(row["status"] == "ok" for row in files.values())
            else "partial" if current else "waiting")
        if record["state"] in FINAL_STATES:
            reopened.discard(key)
            ledger["reopened_days"] = sorted(reopened)
        write_json(ledger_path, ledger)
        if sent == limit or ledger.get("next_request", 0) - time.time() > INTERVAL_SECONDS:
            break
    last_complete = max((day for day, entry in ledger["days"].items() if entry["state"] == "complete"), default=None)
    if fallback_for and (sent or last_complete != ledger.get("last_complete_day")):
        ledger["last_fallback_run"] = ledger["last_trigger"] | {"run_utc": ledger["last_run_utc"]}
    ledger["continuous"] = pilot_accepted()
    ledger["last_complete_day"] = last_complete
    write_json(ledger_path, ledger)
    status_file(folder, ledger, pilot, sorted(repairs | {day for day in ongoing if day >= today - timedelta(days=14)}), today)
    return sent


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state", required=True, type=Path)
    parser.add_argument("--scratch", required=True, type=Path)
    parser.add_argument("--start", required=True, type=date.fromisoformat)
    parser.add_argument("--as-of", type=date.fromisoformat)
    parser.add_argument("--backfill", action="append", type=date.fromisoformat, default=[])
    parser.add_argument("--event", default="manual")
    parser.add_argument("--run-id", type=int)
    parser.add_argument("--cron")
    parser.add_argument("--fallback-for")
    parser.add_argument("--retry-day", type=date.fromisoformat)
    parser.add_argument("--limit", type=int, choices=range(FILES_PER_RUN + 1), default=FILES_PER_RUN)
    args = parser.parse_args()
    requests_sent = collect(args.state, args.scratch, args.start, args.as_of or datetime.now(timezone.utc).date(),
                            limit=args.limit, backfill=args.backfill, event=args.event, retry_day=args.retry_day,
                            run_id=args.run_id, cron=args.cron, fallback_for=args.fallback_for)
    print(f"GKG: {requests_sent} обращений к файловому архиву, журнал {args.state / 'status.json'}", flush=True)
