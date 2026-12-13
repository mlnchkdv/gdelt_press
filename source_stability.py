"""Recompute weekly and country findings after outlet and story exclusions."""

import argparse
import json
from collections import Counter, defaultdict
from datetime import date, timedelta
from pathlib import Path
from statistics import fmean
from zipfile import ZipFile

from analyze_extended import tokens
from gdelt_http import write_json
from gkg import archive_scan
from research_audit import AUDIT_FILE, EVIDENCE, read_member, table
from research import normalize_url

VERSION = "source-stability-1"


def story_groups(rows):
    """Keep clusters anchored to the first article, within two calendar days."""
    groups, assignments = defaultdict(list), {}
    for row in sorted(rows, key=lambda a: (a["first_day_utc"], a["id"])):
        ordered_words = tokens(row["title"])
        words = frozenset(ordered_words)
        day = date.fromisoformat(row["first_day_utc"])
        chosen = None
        if len(words) >= 5:
            for offset in range(3):
                for anchor_text, anchor_words, anchor_id in groups[day - timedelta(days=offset)]:
                    same = ordered_words == anchor_text or (
                        len(words & anchor_words) >= 6 and len(words & anchor_words) / len(words | anchor_words) >= .82)
                    if same:
                        chosen = anchor_id
                        break
                if chosen:
                    break
        if not chosen:
            chosen = row["id"]
            if len(words) >= 5:
                groups[day].append((ordered_words, words, chosen))
        assignments[row["id"]] = chosen
    return assignments


def numeric(rows, eligible, story, removed=None):
    known = [float(row["tone"]) for row in rows if row["tone"] != ""]
    grouped = defaultdict(list)
    for row in rows:
        if row["tone"] != "":
            grouped[story[row["id"]]].append(float(row["tone"]))
    return {"baseline": eligible, "matched_urls": len(rows), "stories": len({story[row["id"]] for row in rows}),
            "per_10000_urls": 10000 * len(rows) / eligible if eligible else None,
            "tone_n": len(known), "tone_url": fmean(known) if known else None,
            "tone_story": fmean(fmean(v) for v in grouped.values()) if grouped else None, "excluded": removed}


def build(archive, index, quality):
    stats = read_member(archive, "statistics.json")
    if {stats["run_id"], index["run_id"], quality["run_id"]} != {stats["run_id"]}:
        raise ValueError("Проверки относятся к разным архивным запускам")
    records = table(archive, "articles.csv")
    candidates = {row["id"]: row for row in records}
    aliases = story_groups(records)
    base = table(archive, "country_baselines_2018_2021.csv")
    start = date.fromisoformat(stats["period_start_utc"])
    days = [(start + timedelta(days=7 * i)).isoformat() for i in range(4)]
    groups = []
    for offset, low in enumerate(days):
        high = (date.fromisoformat(low) + timedelta(days=7)).isoformat()
        all_rows = [r for r in records if low <= r["first_day_utc"] < high]
        all_urls = next(int(r["baseline_2018"]) for r in base if
                        r["grain"] == "week" and r["period_utc"] == low and r["country_fips"] == "ALL")
        for region in ("ALL", "CIS9"):
            b = [r for r in index["rows"] if low <= r["day"] < high]
            row_ids = {r["id"] for r in b}
            found = all_rows if region == "ALL" else [r for r in all_rows if r["id"] in row_ids]
            row = numeric(found, all_urls if region == "ALL" else len(b), aliases)
            groups.append({"region": region, "week": offset + 1, "start": low, "end_exclusive": high, **row})
    countries = []
    for scope in ("CIS9", *sorted({r["country"] for r in index["rows"]})):
        baseline = [r for r in index["rows"] if scope == "CIS9" or r["country"] == scope]
        publishers = Counter(r["publisher"] for r in baseline)
        leading, leading_n = sorted(publishers.items(), key=lambda a: (-a[1], a[0]))[0]
        full = [candidates[r["id"]] for r in baseline if r["id"] in candidates]
        retained = [candidates[r["id"]] for r in baseline if r["publisher"] != leading and r["id"] in candidates]
        countries.append({"region": scope, "dominant_in_baseline": leading,
                          "with_all": numeric(full, len(baseline), aliases),
                          "without_leader": numeric(retained, len(baseline) - leading_n, aliases, leading)})
    checks = read_member(archive, AUDIT_FILE)
    focused = read_member(archive, "cis-memory-search.json")
    old = read_member(archive, "cis-fulltext-review.json")
    baseline_reviewed = []
    for row in focused["rows"] + old["rows"] + checks["audit_findings"]:
        chosen = row.get("included", row.get("category") == "memory_core" and row.get("in_publication_window"))
        if chosen or row in checks["audit_findings"]:
            group = row.get("case_group") or row["id"]
            baseline_reviewed.append({"id": row["id"], "country": row["country"],
                                      "published": row["published"], "group": group,
                                      "title": row["label"], "url": row.get("read_url") or row["url"]})
    new_misses = [r for r in quality["rows"] if r["review_origin"] == "new" and not r["focused"] and r["outcome"] == "yes"]
    named_cases = baseline_reviewed + [{"id": r["id"], "country": r["country"], "published": r["published"],
                                       "group": r["id"], "title": r["title"], "url": r["read_url"]} for r in new_misses]
    return {"version": VERSION, "run_id": stats["run_id"], "week": groups, "country": countries,
            "story_assignment": aliases, "archive_story_count": len(set(aliases.values())),
            "text_cases": named_cases, "text_story_count": len({r["group"] for r in named_cases}),
            "catalog_url_count": len(records)}


def source_controls(folder, archive):
    examples = read_member(archive, "cis-memory-search.json")["turkmen_diversity"]["external_cases"]
    dates = {date.fromisoformat(row["published"]) + timedelta(days=shift)
             for row in examples for shift in (-1, 0, 1, 2)}
    manifest = [r for r in table(archive, "archive_audit.csv") if date.fromisoformat(r["day"]) in dates]
    paths = [folder / "archives" / r["filename"] for r in manifest]
    archive_stats, matches = archive_scan(paths, restrict_urls={normalize_url(r["url"]) for r in examples})
    expected = {r["filename"]: r["sha256"] for r in manifest}
    if any(expected[r["file"]] != r["sha256"] for r in archive_stats):
        raise ValueError("Исходные архивы контрольных изданий не прошли сверку SHA-256")
    return {"days": sorted({r["day"] for r in manifest}), "archives": len(paths), "rows": [
        row | {"matched_archives": sorted({r["archive"] for r in matches
                                          if normalize_url(r["url"]) == normalize_url(row["url"])})}
        for row in examples]}


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--data", type=Path, default=Path("data/extended"))
    cli.add_argument("--index", type=Path, required=True)
    cli.add_argument("--quality", type=Path, required=True)
    cli.add_argument("--output", type=Path, required=True)
    cli.add_argument("--controls", type=Path)
    args = cli.parse_args()
    with ZipFile(args.data / EVIDENCE) as archive:
        write_json(args.output, build(archive, json.loads(args.index.read_bytes()), json.loads(args.quality.read_bytes())))
        if args.controls:
            write_json(args.controls, source_controls(args.data, archive))
