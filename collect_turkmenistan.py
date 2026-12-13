"""Check targeted quarter-hours in official GKG archives for Turkmen publications."""

import argparse
import hashlib
import html
import json
import re
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlsplit

from analyze_extended import DATA, source_maps, verified_tone
from cis_memory import title_hits
from collect_extended import fetch
from gdelt_http import utc_now, write_json
from gkg import ARCHIVE_ROOT, TITLE, read_gkg
from research import normalize_url

FOLDER = DATA / "turkmenistan-gkg"
INTERVAL = 4
CUE = re.compile(
    r"cradle|lullab|kolybel|museum|memorial|archaeolog|historical memory|historical heritage|"
    r"annamuradov|аннамурадов|музе|мемориал|археолог|историческ\w* памят|памяти|архив|колыбел|наследи|hüwdi|mirasy",
    re.I,
)
MEMORY_CUE = re.compile(
    r"commemorat|exhibit|memorial|archaeolog|historic|manuscript|aitmatov|korean|"
    r"выстав|памят|археолог|истори|рукопис|айтматов|корей|музе|наслед|реставр|"
    r"sergi|muzeý|ýadygär|taryh|mirasy",
    re.I,
)


def locate(path, lookup, other_topics=False):
    rows = []
    for row in read_gkg(path):
        if len(row) != 27 or row[2] != "1":
            continue
        url = normalize_url(row[4])
        if not url:
            continue
        host = urlsplit(url).hostname or ""
        country, affinity, _, _ = lookup(host)
        if other_topics and host.endswith("newscentralasia.net"):
            continue
        method = "geog_2018"
        if country == "??" and other_topics and affinity == "TX":
            country, method = "TX", "affinity_2021"
        if country == "??" and other_topics and host.endswith(".gov.tm"):
            country, method = "TX", "official_gov_tm"
        if country != "TX":
            continue
        hit = TITLE.search(row[26])
        title = html.unescape(hit[1]).strip() if hit else ""
        terms = MEMORY_CUE if other_topics else CUE
        if terms.search(title + " " + url) or title_hits(title):
            rows.append({"url": row[4], "normalized_url": url, "title": title, "record_id": row[0],
                         "record_time": row[1], "archive": path.name, "country": country,
                         "country_method": method, "tone": verified_tone(row[15])[0]})
    return rows


def collect(blocks, streams, other_topics):
    FOLDER.mkdir(parents=True, exist_ok=True)
    file = FOLDER / "ledger.json"
    ledger = json.loads(file.read_text(encoding="utf-8")) if file.exists() else {"archives": {}, "next_request": 0}
    lookup, _, _ = source_maps(DATA)
    for block in blocks:
        start, minutes = block.split("/")
        stamp = datetime.strptime(start, "%Y%m%d%H%M").replace(tzinfo=timezone.utc)
        for offset, stream in ((offset, stream) for offset in range(0, int(minutes), 15) for stream in streams):
            slot = stamp + timedelta(minutes=offset)
            if slot.minute % 15 or not datetime(2026, 11, 13, tzinfo=timezone.utc) <= slot < datetime(2026, 12, 11, tzinfo=timezone.utc):
                raise ValueError(f"Вне периодов исследования: {slot.isoformat()}")
            name = slot.strftime("%Y%m%d%H%M%S") + stream + ".gkg.csv.zip"
            url = ARCHIVE_ROOT + name
            target = FOLDER / name
            baseline = DATA / "archives" / name
            previous = ledger["archives"].get(name, {})
            if previous.get("status") == "ok" and (target.is_file() or baseline.is_file()):
                continue
            if baseline.is_file() or target.is_file():
                target = baseline if baseline.is_file() else target
                with target.open("rb") as stream:
                    digest = hashlib.file_digest(stream, "sha256").hexdigest()
                outcome = {"status": "ok", "http_status": None, "sha256": digest, "bytes": target.stat().st_size,
                           "origin": "baseline" if target == baseline else "local"}
            else:
                wait = ledger["next_request"] - time.time()
                if wait > 60:
                    return
                if wait > 0:
                    time.sleep(wait)
                started = time.time()
                outcome, postpone = fetch({"url": url}, target)
                outcome["origin"] = "download"
                ledger["next_request"] = max(started + INTERVAL, time.time() + postpone)
            outcome["checked_utc"] = utc_now()
            outcome["url"] = url
            if outcome["status"] == "ok":
                outcome["records"] = locate(target, lookup, other_topics)
                outcome["search"] = "other_publishers" if other_topics else "initial"
            ledger["archives"][name] = outcome
            write_json(file, ledger)
            print(name, outcome["status"], len(outcome.get("records", ())), flush=True)
            for record in outcome.get("records", ()):
                print(" ", record["title"], record["url"], flush=True)
            if outcome["http_status"] in (429, 503):
                return


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("blocks", nargs="+", help="UTC block in YYYYMMDDHHMM/minutes format")
    streams = cli.add_mutually_exclusive_group()
    streams.add_argument("--translation", action="store_true")
    streams.add_argument("--both", action="store_true")
    cli.add_argument("--other-topics", action="store_true")
    args = cli.parse_args()
    suffixes = ("", ".translation") if args.both else (".translation",) if args.translation else ("",)
    collect(args.blocks, suffixes, args.other_topics)
