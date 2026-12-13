"""Audit retrieval with a reproducible probability sample of archived URLs."""

import argparse
import hashlib
import json
import math
from collections import Counter, defaultdict
from datetime import date
from pathlib import Path
from zipfile import ZipFile

from gdelt_http import write_json
from research_audit import AUDIT_FILE, EVIDENCE, NEAR, agreements, import_review, read_member, table

VERSION = "cis-probability-1"
QUOTAS = {"near": 18, "other": 22, "no_title": 4}
LABELS = {"core", "context", "other", "unavailable"}


def compare_coders(coders):
    results = agreements(coders)
    for result in results:
        first, second = (coders[name] for name in result["coders"])
        pairs = Counter((first[key]["label"], second[key]["label"]) for key in first.keys() & second.keys())
        result["cross_tab"] = [{"first": a, "second": b, "n": count} for (a, b), count in sorted(pairs.items())]
        result["totals_by_coder"] = [len(first), len(second)]
    return results


def prior_review(archive):
    results = {}
    for member in ("cis-fulltext-review.json", "cis-memory-search.json"):
        for row in read_member(archive, member)["rows"]:
            category = row["category"]
            if category == "duplicate":
                # The article's subject is independent of editorial deduplication.
                continue
            category = {"memory_core": "core", "memory_context": "context", "unavailable": "unavailable"}.get(category, "other")
            results[row["id"]] = {"label": category, "published": row["published"] or ""}
    audit = read_member(archive, AUDIT_FILE)
    for row in audit["misses"]:
        notes = row["reviews"]
        if notes:
            results[row["id"]] = notes.get("Codex", next(iter(notes.values())))
    for row in audit["followup"]["rows"]:
        if row.get("reason"):
            results[row["id"]] = {key: row[key] for key in ("decision", "published", "reason")} | {"label": row["decision"]}
    return results


def design(archive, index):
    stats = read_member(archive, "statistics.json")
    if stats["run_id"] != index["run_id"]:
        raise ValueError("Исследовательская рамка принадлежит другому запуску")
    previous = prior_review(archive)
    catalog = {row["id"] for row in table(archive, "articles.csv")}
    focused = {row["id"] for row in table(archive, "cis-memory-candidates.csv")}
    revision = {row["id"] for row in read_member(archive, AUDIT_FILE)["followup"]["rows"] if not row["in_prior_search"]}
    groups = defaultdict(list)
    for row in index["rows"]:
        key = row["id"]
        if key in catalog:
            stratum = "catalog"
        elif key in focused:
            stratum = "focused"
        elif key in revision:
            stratum = "revision"
        elif key in previous:
            stratum = "prior_outside"
        else:
            title = row["title"]
            stratum = ("near" if NEAR.search(title) else "other") if title else "no_title"
        groups[stratum].append(row)
    result, metadata = [], {}
    for stratum, population in sorted(groups.items()):
        count = min(len(population), QUOTAS.get(stratum, len(population)))
        ordered = sorted(population, key=lambda row: hashlib.sha256(
            f"{VERSION}/{stats['run_id']}/{stratum}/{row['id']}".encode()).hexdigest())
        metadata[stratum] = {"population": len(population), "sampled": count}
        result.extend({**row, "stratum": stratum, "catalog": row["id"] in catalog,
                       "focused": row["id"] in focused, "revision": row["id"] in revision,
                       "weight": len(population) / count,
                       "probability": count / len(population)} for row in ordered[:count])
    return {"run_id": stats["run_id"], "start": stats["period_start_utc"], "end": stats["period_end_utc"],
            "version": VERSION, "strata": metadata, "rows": result,
            "selection": [row for row in result if row["id"] not in previous]}


def tail(total, true_count, draw, observed, upper):
    low, high = max(0, draw - total + true_count), min(draw, true_count)
    limit = range(max(low, observed), high + 1) if upper else range(low, min(high, observed) + 1)
    return sum(math.comb(true_count, k) * math.comb(total - true_count, draw - k) for k in limit) / math.comb(total, draw)


def count_interval(population, observed_n, observed_yes, alpha, upper):
    """Invert a one-sided hypergeometric test for finite-population totals."""
    if observed_n == population:
        return observed_yes
    low, high = observed_yes, population - observed_n + observed_yes
    while low < high:
        middle = (low + high + int(upper)) // 2
        if upper:
            if tail(population, middle, observed_n, observed_yes, False) >= alpha:
                low = middle
            else:
                high = middle - 1
        elif tail(population, middle, observed_n, observed_yes, True) >= alpha:
            high = middle
        else:
            low = middle + 1
    return low


def ratio(num, denom):
    return num / denom if denom else None


def score_group(rows, strata, alpha):
    output = {"population": 0, "core_known": 0.0, "core_possible": 0.0,
              "bound_low": 0, "bound_high": 0, "reviewed": len(rows),
              "confirmed_sample": 0, "unresolved_sample": 0}
    for key in {r["stratum"] for r in rows}:
        items = [r for r in rows if r["stratum"] == key]
        population = strata[key]["population"]
        n = len(items)
        definite = sum(r["outcome"] == "yes" for r in items)
        unknown = sum(r["outcome"] == "unknown" for r in items)
        output["population"] += population
        output["confirmed_sample"] += definite
        output["unresolved_sample"] += unknown
        output["core_known"] += population * definite / n
        output["core_possible"] += population * (definite + unknown) / n
        output["bound_low"] += count_interval(population, n, definite, alpha, False)
        output["bound_high"] += count_interval(population, n, definite + unknown, alpha, True)
    return output


def summarize(archive, plan, notes, second_review=None):
    previous = prior_review(archive)
    notes = notes["reviews"]
    expected = {r["id"] for r in plan["selection"]}
    if notes.keys() != expected:
        raise ValueError(f"Ведомость не совпадает с выборкой: пропущено {len(expected-notes.keys())}")
    rows = []
    for row in plan["rows"]:
        key = row["id"]
        review = notes.get(key) or previous[key]
        label = review["label"]
        published = review.get("published") or ""
        if label not in LABELS or (key in notes and not review.get("reason", "").strip()):
            raise ValueError(f"Проверьте решение {key}")
        if published:
            date.fromisoformat(published)
        if label == "unavailable" or (label == "core" and not published):
            outcome = "unknown"
        else:
            outcome = "yes" if label == "core" and plan["start"] <= published <= plan["end"] else "no"
        rows.append(row | {"label": label, "published": published, "outcome": outcome,
                           "reason": review.get("reason", ""), "read_url": review.get("read_url") or row["url"],
                           "review_origin": "new" if key in notes else "prior"})
    random_strata = sum(st["population"] > st["sampled"] for st in plan["strata"].values())
    alpha = .05 / max(1, 2 * random_strata)
    selected = {}
    for name in ("catalog", "combined", "revised"):
        found = [r for r in rows if r["catalog"] or (name != "catalog" and r["focused"])
                 or (name == "revised" and r["revision"])]
        found_strata = {r["stratum"] for r in found}
        outside = [r for r in rows if r["stratum"] not in found_strata]
        a = score_group(found, plan["strata"], alpha)
        b = score_group(outside, plan["strata"], alpha)
        selected[name] = {
            "inside": a, "outside": b,
            "precision": [ratio(a["core_known"], a["population"]), ratio(a["core_possible"], a["population"])],
            "recall_95": [ratio(a["bound_low"], a["bound_low"] + b["bound_high"]),
                          ratio(a["bound_high"], a["bound_high"] + b["bound_low"])],
            "recall_scenario": [ratio(a["core_known"], a["core_known"] + b["core_possible"]),
                                ratio(a["core_possible"], a["core_possible"] + b["core_known"])],
        }
    coders = {"primary": {row["id"]: {"label": row["label"]} for row in rows}}
    if second_review:
        import_review({"reviews": coders}, "second", second_review, rows)
    return {key: value for key, value in plan.items() if key not in {"rows", "selection"}} | {
        "routes": selected, "rows": rows, "new_review_counts": dict(Counter(r["label"] for r in rows if r["review_origin"] == "new")),
        "review_coders": len(coders), "agreement": compare_coders(coders), "alpha_one_sided": alpha,
    }


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--data", type=Path, default=Path("data/extended"))
    cli.add_argument("--index", type=Path, required=True)
    cli.add_argument("--output", type=Path, required=True)
    cli.add_argument("--decisions", type=Path)
    cli.add_argument("--second-review", type=Path, help="Completed blind CSV from a separate reviewer")
    args = cli.parse_args()
    with ZipFile(args.data / EVIDENCE) as source:
        plan = design(source, json.loads(args.index.read_bytes()))
        write_json(args.output, summarize(source, plan, json.loads(args.decisions.read_bytes()), args.second_review)
                   if args.decisions else plan)
