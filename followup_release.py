"""Publish the follow-up calculations and blinding files as one evidence revision."""

import argparse
import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZIP_DEFLATED, ZipFile

from exports import csv_bytes, json_bytes
from research_audit import EVIDENCE

FILE = "research-followup.json"
BLIND = "holdout-blind-review.csv"
REVIEW = "holdout-review.csv"
LINEAGE = "publication-lineage.csv"
BY_COUNTRY = "publication-lineage-country.csv"
CALENDAR = "anniversary-weekday-windows.csv"
LOCAL = "turkmen-local-controls.csv"
FILES = (FILE, BLIND, REVIEW, LINEAGE, BY_COUNTRY, CALENDAR, LOCAL)
EVENT_LABELS = {"holodomor": "Голодомор", "spitak": "Спитакское землетрясение"}


def anniversary_totals(calendar):
    results = {}
    for event in EVENT_LABELS:
        rows = [row for row in calendar["series"] if row["event"] == event and row["kind"] == "same_clock"]
        event_day = [row for row in rows if row["offsets"] == [0]]
        controls = [row for row in rows if row["offsets"] != [0]]
        results[event] = (
            ", ".join(str(row["year"]) for row in event_day),
            ", ".join(str(row["matched_urls"]) for row in event_day),
            sum(row["matched_urls"] for row in controls),
        )
    return results


def build(holdout, lineage, calendar, controls, plan, log):
    base = plan["run_id"]
    if any(item["run_id"] != base for item in (holdout, lineage, calendar, controls)):
        raise ValueError("Компоненты проверки относятся к разным исследованиям")
    if holdout["rule_hashes"] != plan["rule_hashes"]:
        raise ValueError("В выборке использован другой словарь")
    result = {"run_id": base, "holdout": holdout, "lineage": lineage, "calendar": calendar, "controls": controls,
              "plan": plan, "archive_log": log["files"]}
    result["followup_id"] = hashlib.sha256(json_bytes(result)).hexdigest()[:16]
    return result


def write(evidence, result):
    holdout = result["holdout"]
    by_country = result["lineage"]["summary"]
    linked = result["lineage"]["rows"]
    calendar = result["calendar"]["series"]
    controls = result["controls"]["rows"]
    blind = [{"id": a["id"], "title": a["title"], "url": a["read_url"]} for a in sorted(holdout["rows"], key=lambda a: a["id"])]
    files = {
        FILE: json_bytes(result),
        BLIND: csv_bytes(blind, ("id", "title", "url", "label", "published", "reason")),
        REVIEW: csv_bytes(holdout["rows"], ("id", "title", "url", "read_url", "day", "published", "country", "publisher",
                                            "stratum", "probability", "weight", "label", "outcome", "reason",
                                            "catalog_rules", "focus_rules", "extra_rules")),
        LINEAGE: csv_bytes(linked, ("id", "day", "country", "archive_url", "archive_publisher", "original_url",
                                    "canonical_url", "original_publisher", "method", "story", "catalog", "revised")),
        BY_COUNTRY: csv_bytes(by_country, tuple(by_country[0])),
        CALENDAR: csv_bytes(calendar, tuple(calendar[0])),
        LOCAL: csv_bytes([row | {"observations": len(row["observations"])} for row in controls],
                         ("title", "label", "outlet", "lang", "published", "event_date", "url", "decision", "reason",
                          "frozen_title_rules", "turkmen_title_rules", "observations")),
    }
    with TemporaryDirectory(dir=evidence.parent) as temp:
        staged = Path(temp) / evidence.name
        with ZipFile(evidence) as previous, ZipFile(staged, "w", ZIP_DEFLATED) as out:
            for name in previous.namelist():
                if name not in files:
                    out.writestr(name, previous.read(name))
            for name, body in files.items():
                out.writestr(name, body)
        staged.replace(evidence)


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    for name in ("holdout", "lineage", "calendar", "controls", "plan", "log"):
        cli.add_argument("--" + name, type=Path, required=True)
    cli.add_argument("--out", type=Path, required=True)
    args = cli.parse_args()
    result = build(*(json.loads(getattr(args, name).read_bytes())
                     for name in ("holdout", "lineage", "calendar", "controls", "plan", "log")))
    args.out.write_bytes(json_bytes(result))
