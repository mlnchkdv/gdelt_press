"""Evaluate the frozen search on a fresh GKG week, with probability sampling outside retrieval."""

import argparse
import hashlib
import html
import json
import re
from collections import Counter, defaultdict
from datetime import date
from pathlib import Path
from urllib.parse import urlsplit

from analyze_extended import Lexicon, source_maps
from catalog import load_catalog
from cis_memory import title_hits
from gdelt_http import write_json
from gkg import TITLE, read_gkg
from research import normalize_url
from research_audit import COUNTRIES, FOLLOWUP_RULES, NEAR, import_review
from research_followup import DATA, ROOT, load_plan, order, verified_files
from selection_quality import LABELS, compare_coders, ratio, score_group

QUOTAS = {"near": 14, "other": 52, "no_title": 4}


def original_heading(raw):
    match = TITLE.search(raw)
    return html.unescape(match[1]).strip() if match else ""


def extra_alias(country, day, heading):
    return [label for scope, label, start, end, pattern in FOLLOWUP_RULES
            if country == scope and (not start or start <= day <= end) and re.search(pattern, heading, re.I)]


def draw(folder, baseline):
    plan = load_plan(folder)
    if plan["run_id"] != baseline["run_id"]:
        raise ValueError("Исходная рамка относится к другому выпуску")
    names = {name for slot in plan["holdout"] for name in slot["files"]}
    paths, _ = verified_files(folder, plan, names)
    lexicon = Lexicon(load_catalog()["topics"], json.loads((ROOT / "extended_aliases.json").read_bytes()))
    lookup, _, _ = source_maps(folder)
    initial = {row["id"] for row in baseline["rows"]}
    shared = set()
    units = {}
    covered = []
    for slot in plan["holdout"]:
        if not set(slot["files"]) <= paths.keys():
            continue
        covered.append(slot)
        day = slot["day"]
        for name in slot["files"]:
            for record in read_gkg(paths[name]):
                if len(record) != 27 or record[2] != "1":
                    continue
                url = normalize_url(record[4])
                if not url:
                    continue
                country, _, publisher, _ = lookup(urlsplit(url).hostname or "")
                if country not in COUNTRIES:
                    continue
                key = hashlib.sha256(url.encode()).hexdigest()[:24]
                if key in initial:
                    shared.add(key)
                    continue
                heading = original_heading(record[26])
                record_data = units.setdefault(key, {"id": key, "url": record[4], "country": country,
                                                      "publisher": publisher, "day": day, "title": heading,
                                                      "catalog_rules": [], "focus_rules": [], "extra_rules": []})
                record_data["title"] = record_data["title"] or heading
                found, _ = lexicon.find(heading, record[11], record[13])
                for field, matches in (("catalog_rules", found), ("focus_rules", title_hits(heading)),
                                       ("extra_rules", extra_alias(country, day, heading))):
                    record_data[field] = sorted(set(record_data[field]) | set(matches))
    strata = defaultdict(list)
    for row in units.values():
        if row["catalog_rules"]:
            group = "catalog"
        elif row["focus_rules"]:
            group = "focused"
        elif row["extra_rules"]:
            group = "revision"
        else:
            group = ("near" if NEAR.search(row["title"]) else "other") if row["title"] else "no_title"
        strata[group].append(row)
    metadata, rows = {}, []
    for group, values in sorted(strata.items()):
        universe = len(values)
        n = min(universe, QUOTAS.get(group, universe))
        ordered = sorted(values, key=lambda a: order(f"holdout-sample/{group}", a["id"]))
        metadata[group] = {"population": universe, "sampled": n}
        rows.extend(item | {"stratum": group, "weight": universe / n, "probability": n / universe}
                    for item in ordered[:n])
    return {"start": plan["holdout_start"], "end": plan["holdout_end"], "run_id": plan["run_id"],
            "registered_utc": plan["registered_utc"], "rule_hashes": plan["rule_hashes"], "selection": rows,
            "available_slots": len(covered), "planned_slots": len(plan["holdout"]), "shared_urls_excluded": len(shared),
            "population": len(units), "countries": dict(Counter(r["country"] for r in units.values())), "strata": metadata}


def score(sample, notes, second=None):
    labels = notes["reviews"]
    if labels.keys() != {r["id"] for r in sample["selection"]}:
        raise ValueError("Решения должны покрывать весь зафиксированный отбор")
    rows = []
    for item in sample["selection"]:
        note = labels[item["id"]]
        label, published = note["label"], note.get("published", "")
        if label not in LABELS or not note["reason"].strip():
            raise ValueError(f"Недопустимое решение {item['id']}")
        if published:
            date.fromisoformat(published)
        unknown = label == "unavailable" or (label == "core" and not published)
        outcome = "unknown" if unknown else ("yes" if label == "core" and sample["start"] <= published <= sample["end"] else "no")
        rows.append(item | note | {"outcome": outcome, "read_url": note.get("read_url") or item["url"]})
    strata = sample["strata"]
    alpha = .05 / max(1, 2 * sum(r["population"] > r["sampled"] for r in strata.values()))
    routes = {}
    for title, groups in (("catalog", ("catalog",)), ("combined", ("catalog", "focused")),
                          ("revised", ("catalog", "focused", "revision"))):
        found = score_group([r for r in rows if r["stratum"] in groups], strata, alpha)
        outside = score_group([r for r in rows if r["stratum"] not in groups], strata, alpha)
        routes[title] = {"found": found, "outside": outside,
                         "precision": [ratio(found[k], found["population"]) for k in ("core_known", "core_possible")],
                         "recall_95": [ratio(found["bound_low"], found["bound_low"] + outside["bound_high"]),
                                       ratio(found["bound_high"], found["bound_high"] + outside["bound_low"])]}
    coders = {"primary": labels}
    if second:
        import_review({"reviews": coders}, "second", second, rows)
    return {key: value for key, value in sample.items() if key != "selection"} | {
        "routes": routes, "rows": rows, "review_coders": len(coders), "agreement": compare_coders(coders),
        "decisions": dict(Counter(r["label"] for r in rows)),
    }


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--data", type=Path, default=DATA)
    cli.add_argument("--index", type=Path, required=True)
    cli.add_argument("--output", type=Path, required=True)
    cli.add_argument("--decisions", type=Path)
    cli.add_argument("--second-review", type=Path)
    args = cli.parse_args()
    planned = draw(args.data, json.loads(args.index.read_bytes()))
    outcome = score(planned, json.loads(args.decisions.read_bytes()), args.second_review) if args.decisions else planned
    write_json(args.output, outcome)
    print(planned["population"], planned["available_slots"], planned["strata"], flush=True)
