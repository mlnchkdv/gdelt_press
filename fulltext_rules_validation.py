"""Freeze and draw a new paired control using only local GKG archives."""

import argparse
import hashlib
import json
import re
import unicodedata
from collections import Counter, defaultdict
from pathlib import Path

from expanded_fulltext import BLIND as PREVIOUS_BLIND, DATA, NEAR, PRIMARY as PREVIOUS_PRIMARY
from expanded_fulltext import SAMPLE as PREVIOUS_SAMPLE, make_frame, registration
from exports import csv_bytes, json_bytes
from gdelt_http import utc_now, write_json
from research import normalize_url
from research_followup import ROOT, digest
from review_second import RELEVANCE


PLAN = "fulltext-rules-validation-plan.json"
SAMPLE = "fulltext-rules-validation-sample.json"
BLIND = "fulltext-rules-validation-blind.csv"
PRIMARY = "fulltext-rules-validation-primary.csv"
MAX_PER_CELL = {"marked": 8, "near": 3, "background": 2}
MAX_PER_PUBLISHER_CELL = 3
SEED = "gdelt-cis-new-fulltext-rules-control-v1"


def title_key(value):
    cleaned = unicodedata.normalize("NFKC", value).casefold().replace("ё", "е")
    cleaned = re.split(r"\s+(?:[|»]|-\s+(?:news|новости)\b)", cleaned, maxsplit=1)[0]
    return " ".join(re.findall(r"[^\W_]+", cleaned))


def url_id(value):
    return hashlib.sha256(normalize_url(value).encode()).hexdigest()[:24]


def rank(value):
    return hashlib.sha256(f"{SEED}/{value}".encode()).hexdigest()


def register(folder):
    import csv

    parent = registration(folder)
    previous = json.loads((folder / PREVIOUS_SAMPLE).read_bytes())
    with (folder / PREVIOUS_PRIMARY).open(encoding="utf-8-sig", newline="") as stream:
        notes = list(csv.DictReader(stream))
    exclusions = set(parent["frozen_exclusions"])
    exclusions.update(row["id"] for row in previous["sample"])
    exclusions.update(url_id(row["read_url"]) for row in notes if row["read_url"])
    titles = sorted({title_key(title) for row in previous["sample"] for title in row["title_fields"]
                     if len(title_key(title)) >= 25})
    plan = {"run_id": parent["run_id"], "seed": SEED, "archives": parent["archives"], "gkg_requests": 0,
            "frozen_exclusions": sorted(exclusions), "frozen_headings": titles,
            "max_per_cell": MAX_PER_CELL, "max_per_publisher_cell": MAX_PER_PUBLISHER_CELL,
            "publication_date_offsets": parent["publication_date_offsets"],
            "parent_plan_sha256": hashlib.sha256(json_bytes(parent)).hexdigest(),
            "development_files": {name: digest(folder / name) for name in
                                  (PREVIOUS_SAMPLE, PREVIOUS_BLIND, PREVIOUS_PRIMARY)},
            "code_sha256": {name: digest(ROOT / name) for name in
                            ("fulltext_memory_rules.py", "fulltext_memory_v2.py", "fulltext_rules_validation.py")},
            "headline_signals": parent["headline_signals"], "near_headline_signal": NEAR.pattern,
            "reading": "Read without search matches. Keep prior story variants outside the paired holdout."}
    path = folder / PLAN
    if path.exists():
        old = json.loads(path.read_bytes())
        if {name: value for name, value in old.items() if name != "registered_utc"} != plan:
            raise ValueError("Исходные файлы или зарегистрированный протокол проверки изменились")
        return old
    plan["registered_utc"] = utc_now()
    write_json(path, plan)
    return plan


def draw(units, plan):
    groups = defaultdict(list)
    excluded = set(plan["frozen_exclusions"])
    excluded_headings = set(plan["frozen_headings"])
    marked = tuple(re.compile(value, re.I) for value in plan["headline_signals"])
    near = re.compile(plan["near_headline_signal"], NEAR.flags)
    omitted = Counter()
    for row in units.values():
        headings = sorted(row["title_fields"])
        if row["id"] in excluded or any(title_key(title) in excluded_headings for title in headings):
            omitted["previous"] += 1
            continue
        if not headings:
            omitted["no_title"] += 1
            continue
        if any(pattern.search(title) for title in headings for pattern in marked):
            grade = "marked"
        elif any(near.search(title) for title in headings):
            grade = "near"
        else:
            grade = "background"
        groups[(row["country"], grade)].append(row | {"title_fields": headings, "current": sorted(row["current"]),
                                                     "experimental": sorted(row["experimental"])})
    strata, selected = {}, []
    seen = set(excluded_headings)
    for (country, grade), rows in sorted(groups.items(), key=lambda pair: (pair[0][0], tuple(MAX_PER_CELL).index(pair[0][1]))):
        label = f"{country}/{grade}"
        picked = []
        by_publisher = Counter()
        for row in sorted(rows, key=lambda a: rank(f"{label}/{a['id']}")):
            publisher = row["publisher"] or row["host"]
            names = {title_key(title) for title in row["title_fields"] if len(title_key(title)) >= 25}
            if names & seen or by_publisher[publisher] >= plan["max_per_publisher_cell"]:
                continue
            picked.append(row | {"stratum": label, "grade": grade})
            by_publisher[publisher] += 1
            seen.update(names)
            if len(picked) >= plan["max_per_cell"][grade]:
                break
        strata[label] = {"population": len(rows), "selected": len(picked)}
        selected.extend(picked)
    compact = {key: value for key, value in plan.items() if key not in {"frozen_exclusions", "frozen_headings"}}
    return {"run_id": plan["run_id"], "plan_sha256": hashlib.sha256(json_bytes(plan)).hexdigest(), "plan": compact,
            "population": sum(val["population"] for val in strata.values()), "omitted_from_parent": dict(omitted),
            "strata": strata, "sample": selected}


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--data", type=Path, default=DATA)
    cli.add_argument("--draw", action="store_true")
    cli.add_argument("--cached-frame", type=Path, help="Reuse a frame from make_frame for the same verified archives")
    args = cli.parse_args()
    protocol = register(args.data)
    print(f"Зафиксировано {len(protocol['archives'])} архивов и версия правил", flush=True)
    if args.draw:
        if args.cached_frame:
            cached = json.loads(args.cached_frame.read_bytes())
            if cached["archives"] != protocol["archives"]:
                raise ValueError("Повторно используемая рамка относится к другому набору архивов")
            units = cached["units"]
        else:
            units, _ = make_frame(args.data, registration(args.data))
        result = draw(units, protocol)
        write_json(args.data / SAMPLE, result)
        (args.data / BLIND).write_bytes(csv_bytes(sorted(result["sample"], key=lambda a: rank(f"review/{a['id']}")), RELEVANCE))
        print(f"Рамка: {result['population']}, отобрано: {len(result['sample'])}", flush=True)
