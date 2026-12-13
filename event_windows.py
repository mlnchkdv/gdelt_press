"""Compare matched GKG clock windows around two official remembrance days."""

import argparse
import hashlib
import html
import json
import re
import time
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zipfile import ZipFile

from analyze_extended import source_maps
from collect_extended import DATA, fetch
from gdelt_http import utc_now, write_json
from gkg import ARCHIVE_ROOT, TITLE, read_gkg
from research import normalize_url
from research_audit import EVIDENCE, read_member, table
from urllib.parse import urlsplit

VERSION = "anniversary-windows-1"
INTERVAL = 5
OFFSETS = (-7, -2, -1, 0, 1, 2)
EVENTS = {
    "holodomor": {
        "title": "День памяти жертв Голодомора", "country": "UP", "2025": "2025-11-22", "2026": "2026-11-28",
        "source": "https://dn.gov.ua/en/news/28-lystopada-2026-roku-den-pamiati-zhertv-holodomoriv",
        "pattern": r"(?<!\w)(?:holodomor\w*|golodomor\w*|голодомор\w*)(?!\w)",
    },
    "spitak": {
        "title": "День памяти жертв Спитакского землетрясения", "country": "AM", "2025": "2025-12-07", "2026": "2026-12-07",
        "source": "https://www.gov.am/en/news/item/10022/",
        "pattern": r"(?:спитакск\w*\s+землетрясен\w*|spitak\s+earthquake|Սպիտակի\s+երկրաշարժ\w*|"
                   r"(?:землетрясен\w*|earthquake|երկրաշարժ\w*)[^.]{0,40}(?:спитак\w*|spitak\w*|Սպիտակ\w*))",
    },
}


def plan(folder):
    with ZipFile(folder / EVIDENCE) as archive:
        manifest = read_member(archive, "archive_manifest.json")
    current = defaultdict(dict)
    for row in manifest["plans"]:
        if manifest["files"].get(row["filename"], {}).get("status") == "ok":
            current[row["day"]].setdefault(row["start_utc"][11:16], {})[row["stream"]] = row["filename"]
    result = []
    for event, meta in EVENTS.items():
        for offset in OFFSETS:
            dates = {year: (date.fromisoformat(meta[year]) + timedelta(days=offset)).isoformat() for year in ("2025", "2026")}
            pairs = [(clock, streams) for clock, streams in current[dates["2026"]].items() if len(streams) == 2]
            ranked = sorted(pairs, key=lambda a: hashlib.sha256(f"{VERSION}/{event}/{offset}/{a[0]}".encode()).hexdigest())
            chosen = [ranked[0], next(a for a in ranked[1:] if int(a[0][:2]) // 6 != int(ranked[0][0][:2]) // 6)]
            for clock, current_files in sorted(chosen):
                stem = dates["2025"].replace("-", "") + clock.replace(":", "") + "00"
                files = {"2025": {"main": stem + ".gkg.csv.zip", "translation": stem + ".translation.gkg.csv.zip"},
                         "2026": current_files}
                result.append({"event": event, "offset": offset, "clock": clock, "days": dates, "files": files})
    return result


def collect(folder, limit):
    destination = folder / "comparison-archives"
    destination.mkdir(parents=True, exist_ok=True)
    manifest_path = folder / "comparison-archive-log.json"
    ledger = json.loads(manifest_path.read_bytes()) if manifest_path.exists() else {"files": {}, "next_request": 0}
    schedule = plan(folder)
    if "plan" in ledger and ledger["plan"] != schedule:
        raise ValueError("Новый календарный план расходится с журналом")
    ledger.update(plan=schedule, version=VERSION, interval_seconds=INTERVAL)
    write_json(manifest_path, ledger)
    sent = 0
    for slot in schedule:
        for name in slot["files"]["2025"].values():
            path = destination / name
            previous = ledger["files"].get(name, {})
            if previous.get("status") == "ok" and path.is_file() and path.stat().st_size == previous["bytes"]:
                continue
            if sent >= limit:
                return
            pause = ledger["next_request"] - time.time()
            if pause > 120:
                print("Активна пауза источника. Журнал сохранён.", flush=True)
                return
            if pause > 0:
                time.sleep(pause)
            started = time.time()
            outcome, delay = fetch({"url": ARCHIVE_ROOT + name}, path)
            sent += 1
            ledger["files"][name] = outcome | {"url": ARCHIVE_ROOT + name, "fetched_utc": utc_now()}
            ledger["next_request"] = max(started + INTERVAL, time.time() + delay)
            write_json(manifest_path, ledger)
            if sent % 8 == 1 or outcome["status"] != "ok":
                print(f"{sent}: {name} {outcome['status']} {outcome.get('http_status')}", flush=True)
            if outcome.get("http_status") in (429, 503):
                print("Пауза ответа GDELT соблюдена. Сбор остановлен на сохранённой точке.", flush=True)
                return
    print(f"{sent} обращений, {sum(item['status'] == 'ok' for item in ledger['files'].values())} архивов", flush=True)


def profile(paths, definition, lookup):
    counts = {"all": set(), "local": set()}
    hits = {}
    pattern = re.compile(definition["pattern"], re.I)
    for path in paths:
        for row in read_gkg(path):
            if len(row) != 27 or row[2] != "1":
                continue
            url = normalize_url(row[4])
            if not url:
                continue
            counts["all"].add(url)
            host = urlsplit(url).hostname or ""
            country, _, publisher, _ = lookup(host)
            if country == definition["country"]:
                counts["local"].add(url)
            title_match = TITLE.search(row[26])
            if title_match and (title := html.unescape(title_match[1]).strip()) and pattern.search(title):
                hits.setdefault(url, {"url": row[4], "title": title, "country": country, "publisher": publisher})
    return counts, hits


def analyze(folder):
    log = json.loads((folder / "comparison-archive-log.json").read_bytes())
    with ZipFile(folder / EVIDENCE) as archive:
        original = {row["filename"]: row["sha256"] for row in table(archive, "archive_audit.csv")}
    lookup, _, _ = source_maps(folder)
    daily = defaultdict(lambda: {"pairs": 0, "all": set(), "local": set(), "hits": {}})
    coverage = []
    for slot in log["plan"]:
        verified = True
        by_year = {}
        for year, streams in slot["files"].items():
            directory = "archives" if year == "2026" else "comparison-archives"
            by_year[year] = []
            for name in streams.values():
                digest = original.get(name) if year == "2026" else log["files"].get(name, {}).get("sha256")
                path = folder / directory / name
                if not digest or not path.is_file():
                    verified = False
                    continue
                with path.open("rb") as stream:
                    if hashlib.file_digest(stream, "sha256").hexdigest() != digest:
                        raise ValueError(f"Контрольный хеш не совпал: {name}")
                by_year[year].append(path)
        coverage.append(slot | {"paired_years": verified})
        if not verified:
            continue
        for year, paths in by_year.items():
            counts, hits = profile(paths, EVENTS[slot["event"]], lookup)
            row = daily[slot["event"], year, slot["offset"]]
            row["pairs"] += 1
            for key, values in counts.items():
                row[key].update(values)
            row["hits"].update(hits)
    daily_rows, event_rows, hits = [], [], []
    for event, definition in EVENTS.items():
        for year in ("2025", "2026"):
            for offsets in ((-7,), (-2, 2), (-1, 0, 1), OFFSETS):
                entries = [daily[event, year, offset] for offset in offsets]
                all_urls = set().union(*(row["all"] for row in entries))
                local = set().union(*(row["local"] for row in entries))
                found = {key: value for row in entries for key, value in row["hits"].items()}
                event_rows.append(metrics(event, year, offsets, sum(row["pairs"] for row in entries),
                                          all_urls, local, found))
            for offset in OFFSETS:
                row = daily[event, year, offset]
                daily_rows.append(metrics(event, year, (offset,), row["pairs"], row["all"], row["local"], row["hits"]))
                hits.extend({"event": event, "year": year, "offset": offset, **hit} for hit in row["hits"].values())
    return {"version": VERSION, "events": EVENTS, "coverage": coverage, "daily": daily_rows, "comparison": event_rows,
            "archive_log": log["files"], "interval_seconds": log["interval_seconds"], "hits": hits}


def metrics(event, year, offsets, pairs, urls, local, found):
    return {"event": event, "year": year, "offsets": list(offsets), "pairs": pairs, "baseline_urls": len(urls),
            "local_baseline": len(local), "matched_urls": len(found), "local_hits": sum(uri in local for uri in found)}


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--data", type=Path, default=DATA)
    cli.add_argument("--limit", type=int, default=48)
    cli.add_argument("--output", type=Path)
    args = cli.parse_args()
    if args.output:
        write_json(args.output, analyze(args.data))
    else:
        collect(args.data, args.limit)
