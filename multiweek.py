"""Register and collect three GKG control weeks and draw the blinded review."""

import argparse
import hashlib
import json
import re
from collections import Counter, defaultdict
from datetime import date, timedelta
from pathlib import Path
from urllib.parse import urlsplit
from zipfile import ZipFile

from analyze_extended import Lexicon, source_maps
from catalog import load_catalog
from cis_memory import title_hits
from gdelt_http import utc_now, write_json
from gkg import read_gkg
from holdout_review import extra_alias, original_heading
from research import normalize_url
from research_audit import COUNTRIES, EVIDENCE, NEAR, read_member, table
from research_followup import ARCHIVE_ROOT, DATA, FOLDER, ROOT, digest, filenames, freeze_rules, resume, verified_files

PLAN = "multiweek-plan.json"
LOG = "multiweek-archive-log.json"
OUT = "multiweek-sample.json"
SEED = "gdelt-memory-three-weeks/v1"
WEEKS = (("control-september", "2026-09-07"), ("control-october", "2026-10-05"),
         ("republic-day-kazakhstan", "2026-10-19"))
HOLIDAY_SOURCE = "https://www.gov.kz/article/33969?lang=en"
LANGUAGE = re.compile(r"(?:^|;)srclc:([a-z]{2,3})(?:;|$)", re.I)


def key(value):
    return hashlib.sha256(f"{SEED}/{value}".encode()).hexdigest()


def registration(folder):
    with ZipFile(folder / EVIDENCE) as archive:
        stats = read_member(archive, "statistics.json")
    slots, files, periods = [], {}, []
    for label, monday in WEEKS:
        start = date.fromisoformat(monday)
        periods.append({"id": label, "start": monday, "end": str(start + timedelta(days=6))})
        for weekday in range(7):
            point = start + timedelta(days=weekday)
            stratum = weekday % 4
            quarter = min(range(24), key=lambda slot: key(f"window/{weekday}/{slot}"))
            minute = 360 * stratum + quarter * 15
            clock = f"{minute // 60:02d}:{minute % 60:02d}"
            names = filenames(point, clock)
            slots.append({"week": label, "day": str(point), "clock": clock, "files": names})
            files.update({name: {"directory": FOLDER, "url": ARCHIVE_ROOT + name} for name in names})
    return {"run_id": stats["run_id"], "seed": SEED, "minimum_interval_seconds": 10,
            "rule_hashes": freeze_rules(folder), "design_sha256": digest(Path(__file__)),
            "periods": periods, "anniversary": {"date": "2026-10-25", "source": HOLIDAY_SOURCE},
            "review_design": {"retrieved": "census", "near_per_stratum": 2, "other_per_stratum": 1,
                              "strata": ["week", "source_country", "language_group", "retrieval_group"]},
            "slots": slots, "files": files}


def load_registration(folder):
    path = folder / PLAN
    expected = registration(folder)
    if path.exists():
        current = json.loads(path.read_bytes())
        if {name: value for name, value in current.items() if name != "registered_utc"} != expected:
            raise ValueError("Зафиксированный многонедельный план или код расчёта изменился")
        return current
    result = expected | {"registered_utc": utc_now()}
    write_json(path, result)
    return result


def language_group(language):
    if language in {"ru", "rus"}:
        return "russian"
    if language in {"en", "eng"}:
        return "english"
    return "other_known" if language else "unknown"


def draw(folder, plan):
    paths, log = verified_files(folder, plan, log_name=LOG)
    with ZipFile(folder / EVIDENCE) as archive:
        previous = {row["id"] for row in table(archive, "articles.csv")}
        previous |= {row["id"] for row in table(archive, "holdout-review.csv")}
    lookup, _, _ = source_maps(folder)
    lexicon = Lexicon(load_catalog()["topics"], json.loads((ROOT / "extended_aliases.json").read_bytes()))
    units, covered, shared = {}, [], set()
    for slot in sorted(plan["slots"], key=lambda row: row["day"]):
        if not set(slot["files"]) <= paths.keys():
            continue
        covered.append(slot["day"])
        for name in slot["files"]:
            for record in read_gkg(paths[name]):
                if len(record) != 27 or record[2] != "1":
                    continue
                url = normalize_url(record[4])
                host = urlsplit(url).hostname or ""
                country, _, _, _ = lookup(host)
                if country not in COUNTRIES:
                    continue
                identifier = hashlib.sha256(url.encode()).hexdigest()[:24]
                if identifier in previous:
                    shared.add(identifier)
                    continue
                heading = original_heading(record[26])
                lang = LANGUAGE.search(record[25])
                row = units.setdefault(identifier, {"id": identifier, "url": record[4], "title": heading,
                    "country": country, "host": host, "day": slot["day"], "week": slot["week"], "language": "",
                    "rules": set()})
                row["title"] = row["title"] or heading
                row["language"] = row["language"] or (lang[1].lower() if lang else "")
                catalog, _ = lexicon.find(heading, record[11], record[13])
                focused = title_hits(heading)
                additions = extra_alias(country, slot["day"], heading)
                row["rules"].update(f"{route}:{value}" for route, found in
                                    (("catalog", catalog), ("focused", focused), ("revision", additions))
                                    for value in found)
    stratified = defaultdict(list)
    for row in units.values():
        row["rules"] = sorted(row["rules"])
        row["language_group"] = language_group(row["language"])
        bucket = "retrieved" if row["rules"] else "near" if NEAR.search(row["title"]) else "other"
        row["retrieval_group"] = bucket
        stratum = "/".join([row["week"], row["country"], row["language_group"], bucket])
        stratified[stratum].append(row)
    strata, selected = {}, []
    for label, rows in sorted(stratified.items()):
        group = rows[0]["retrieval_group"]
        n = len(rows) if group == "retrieved" else min(len(rows), 2 if group == "near" else 1)
        strata[label] = {"population": len(rows), "selected": n}
        selected.extend(row | {"stratum": label, "selection_probability": n / len(rows), "weight": len(rows) / n}
                        for row in sorted(rows, key=lambda a: key(f"row/{label}/{a['id']}"))[:n])
    summary = []
    for period in plan["periods"]:
        rows = [r for r in units.values() if r["week"] == period["id"]]
        summary.append(period | {"windows": sum(period["start"] <= day <= period["end"] for day in covered),
            "country_urls": dict(sorted(Counter(row["country"] for row in rows).items())),
            "population": len(rows), "retrieved": sum(bool(r["rules"]) for r in rows),
            "selected": sum(row["week"] == period["id"] for row in selected)})
    return {"run_id": plan["run_id"], "plan": plan, "summary": summary, "sample": selected,
            "population": len(units), "prior_urls_excluded": len(shared), "strata": strata,
            "archive_log": log["files"], "verified_archives": len(paths)}


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--data", type=Path, default=DATA)
    cli.add_argument("--collect", type=int, default=0, choices=range(43), metavar="N")
    cli.add_argument("--draw", action="store_true")
    args = cli.parse_args()
    plan = load_registration(args.data)
    if args.collect:
        resume(args.data, args.collect, plan=plan, log_name=LOG)
    if args.draw:
        result = draw(args.data, plan)
        write_json(args.data / OUT, result)
        print([(row["id"], row["windows"], row["population"], row["selected"]) for row in result["summary"]])
