"""Recompute expanded anniversary and weekday-control slices from verified archives."""

import argparse
import json
from collections import defaultdict
from datetime import date, timedelta
from pathlib import Path

from analyze_extended import source_maps
from event_windows import EVENTS, metrics, profile
from gdelt_http import utc_now, write_json
from research_followup import ARCHIVE_ROOT, DATA, FOLDER, filenames, load_plan, resume, verified_files

BASELINE_PLAN = "anniversary-2024-plan.json"
BASELINE_LOG = "anniversary-2024-log.json"
BASELINE_REVIEW = "anniversary-2024-review.json"
DATES_2024 = {
    "holodomor": ("2024-11-23", "https://www.president.gov.ua/en/news/prezident-ta-persha-ledi-vshanuvali-pamyat-zhertv-golodomori-94629"),
    "spitak": ("2024-12-07", "https://www.primeminister.am/en/domestic-visits/item/2024/12/07/Nikol-Pashinyan-07-12/"),
}


def baseline_plan(plan):
    slots, files = [], {}
    for row in plan["anniversary"]:
        if "weekday_control" not in row["roles"]:
            continue
        day = date.fromisoformat(DATES_2024[row["event"]][0]) + timedelta(days=row["offset"])
        names = filenames(day, row["clock"])
        slots.append(row | {"days": row["days"] | {"2024": str(day)}, "files": row["files"] | {"2024": names}})
        files.update({name: {"directory": FOLDER, "url": ARCHIVE_ROOT + name} for name in names})
    return {"run_id": plan["run_id"], "rule_hashes": plan["rule_hashes"], "anniversary": slots,
            "events": {key: {"day": day, "source": source} for key, (day, source) in DATES_2024.items()},
            "files": files, "minimum_interval_seconds": 10}


def load_baseline(folder, expected):
    path = folder / BASELINE_PLAN
    if not path.is_file():
        return None
    saved = json.loads(path.read_bytes())
    if {key: value for key, value in saved.items() if key != "registered_utc"} != expected:
        raise ValueError("Сохранённый календарный план 2024 года отличается от исходного")
    return saved


def build(folder):
    plan = load_plan(folder)
    needed = {name for row in plan["anniversary"] for year in row["files"].values() for name in year}
    paths, _ = verified_files(folder, plan, needed)
    lookup, _, _ = source_maps(folder)
    extra = load_baseline(folder, baseline_plan(plan))
    added, extra_log = verified_files(folder, extra, log_name=BASELINE_LOG) if extra else ({}, {"files": {}})
    paths.update(added)
    triplets = {(r["event"], r["offset"], r["clock"]): r for r in extra["anniversary"]} if extra else {}
    triplet_coverage = {}
    evidence, bucket = [], defaultdict(list)
    for row in plan["anniversary"]:
        valid = all(name in paths for names in row["files"].values() for name in names)
        evidence.append(row | {"used": valid})
        if not valid:
            continue
        event = row["event"]
        kinds = []
        if row["offset"] in (-1, 0, 1):
            kinds.append("near")
        if "weekday_control" in row["roles"]:
            kinds.append("same_clock")
        if not kinds:
            continue
        for year, names in row["files"].items():
            ranges, hits = profile([paths[name] for name in names], EVENTS[event], lookup)
            for kind in kinds:
                bucket[event, year, kind, row["offset"]].append((ranges, hits))
        key = event, row["offset"], row["clock"]
        if key in triplets:
            additional = all(n in paths for n in triplets[key]["files"]["2024"])
            triplet_coverage[key] = additional
            if additional:
                ranges, hits = profile([paths[n] for n in triplets[key]["files"]["2024"]], EVENTS[event], lookup)
                bucket[event, "2024", "same_clock", row["offset"]].append((ranges, hits))
    out, all_hits = [], {}
    complete = triplets and len(triplet_coverage) == len(triplets) and all(triplet_coverage.values())
    for event in EVENTS:
        for year in ("2024", "2025", "2026") if complete else ("2025", "2026"):
            kinds = [("same_clock", (-14, -7, 0))]
            if year != "2024":
                kinds.insert(0, ("near", (-1, 0, 1)))
            for kind, offsets in kinds:
                slices = [(offset,) for offset in offsets]
                if kind == "near":
                    slices.append(offsets)
                for selected in slices:
                    windows = [window for offset in selected for window in bucket[event, year, kind, offset]]
                    archive_urls = set().union(*(value["all"] for value, _ in windows))
                    local = set().union(*(value["local"] for value, _ in windows))
                    hits = {url: row for _, group in windows for url, row in group.items()}
                    values = metrics(event, year, selected, len(windows), archive_urls, local, hits)
                    values["kind"] = kind
                    values["hits_per_10000_urls"] = 10000 * len(hits) / len(archive_urls) if archive_urls else None
                    values["local_per_10000"] = 10000 * values["local_hits"] / len(local) if local else None
                    out.append(values)
                    if len(selected) == 1:
                        for url, hit in hits.items():
                            all_hits[event, year, selected[0], url] = {"event": event, "year": year,
                                                                     "offset": selected[0], **hit}
    result = {"run_id": plan["run_id"], "events": EVENTS, "coverage": evidence,
              "series": out, "hits": list(all_hits.values())}
    if extra:
        result["baseline_2024"] = {"plan": extra, "archive_log": extra_log["files"],
                                   "coverage": [row | {"used": triplet_coverage.get(key, False)}
                                                for key, row in triplets.items()]}
        review_file = folder / BASELINE_REVIEW
        if complete and review_file.is_file():
            review = json.loads(review_file.read_bytes())
            expected = {row["url"] for row in all_hits.values() if row["year"] == "2024"}
            validated = [row["url"] for row in review["hits"]]
            if len(set(validated)) != len(validated) or set(validated) != expected:
                raise ValueError("Разметка контрольных совпадений 2024 года расходится с архивами")
            result["baseline_2024"]["fulltext"] = review
    return result


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--data", type=Path, default=DATA)
    cli.add_argument("--output", type=Path)
    cli.add_argument("--collect-2024", type=int, choices=range(1, 25), metavar="N")
    args = cli.parse_args()
    if args.collect_2024:
        expected = baseline_plan(load_plan(args.data))
        saved = load_baseline(args.data, expected)
        if not saved:
            saved = expected | {"registered_utc": utc_now()}
            write_json(args.data / BASELINE_PLAN, saved)
        resume(args.data, args.collect_2024, saved, BASELINE_LOG)
    if args.output:
        write_json(args.output, build(args.data))
    elif not args.collect_2024:
        cli.error("Укажите --output или --collect-2024")
