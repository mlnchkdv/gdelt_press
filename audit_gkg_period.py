"""Recompute a complete period from verified paired archives without network requests."""

import argparse
import json
from collections import Counter, defaultdict
from datetime import date, timedelta
from pathlib import Path
from statistics import fmean

from archive_ingest import checksum
from catalog import load_catalog
from daily_gkg import FIELDS, archive_plan, read_json
from gdelt_http import write_json
from gkg_analysis import REGIONS, calculate
from publication_lineage import AGGREGATOR, is_aggregator


def planned_files(days, source, state):
    if state:
        ledger = read_json(source / "ledger.json", {})["days"]
        for day in days:
            files = ledger.get(day.isoformat(), {}).get("files", {})
            yield from ((row["filename"], files.get(row["filename"])) for row in archive_plan(day))
    else:
        manifest = read_json(source, {})
        selected = {day.isoformat() for day in days}
        yield from ((row["filename"], manifest["files"].get(row["filename"]))
                    for row in manifest["plans"] if row["day"] in selected)


def verified_paths(days, source, state, archives):
    inventory = list(planned_files(days, source, state))
    names = {name for name, _ in inventory}
    expected = {row["filename"] for day in days for row in archive_plan(day)}
    if names != expected or len(names) != len(inventory):
        raise ValueError("Манифест не соответствует полному плану парных окон этого периода.")
    paths = defaultdict(list)
    for name, record in inventory:
        path = archives / name
        if not record or record["status"] != "ok" or not path.is_file() or checksum(path) != record.get("sha256"):
            raise ValueError(f"Отсутствует проверенный архив: {name}")
        stamp = date(int(name[:4]), int(name[4:6]), int(name[6:8]))
        paths[stamp.isoformat()].append(path)
    return paths


def unique(rows):
    return {row["normalized_url"]: row for row in rows}


def metrics(rows):
    count = len(rows)
    scores = [row["tone"] for row in rows if row["tone"] is not None]
    return {"candidates": count, "tone_n": len(scores), "tone_mean": fmean(scores) if scores else None}


def source_sensitivity(rows):
    domain_counts = Counter(row["domain"] for row in rows)
    leader = min(domain_counts, key=lambda name: (-domain_counts[name], name), default=None)
    without_domain = {domain: metrics([row for row in rows if row["domain"] != domain]) for domain in sorted(domain_counts)}
    return metrics(rows) | {
        "leading_domain": leader, "leading_domain_urls": domain_counts.get(leader, 0),
        "tied_leading_domains": sorted(domain for domain, n in domain_counts.items() if n == domain_counts[leader]),
        "without_leading_domain": without_domain[leader] if leader is not None else metrics([]),
        "excluded_domains": without_domain,
        "known_aggregator_domain": AGGREGATOR, "known_aggregator_urls": sum(is_aggregator(row["url"]) for row in rows),
        "without_known_aggregator": metrics([row for row in rows if not is_aggregator(row["url"])]),
    }


def audit(paths):
    days = sorted(paths)
    topics = [topic["id"] for topic in load_catalog()["topics"]]

    def run(files, start, end):
        return calculate(files, {"settings": {"topic_ids": topics, "start": start, "end": end}})

    pooled = run([path for day in days for path in paths[day]], days[0], days[-1])
    daily = {day: run(paths[day], day, day) for day in days}
    pooled_urls = unique(pooled["articles"])
    daily_urls = [unique(result["articles"]) for result in daily.values()]
    if set(pooled_urls) != set().union(*(rows.keys() for rows in daily_urls)):
        raise ValueError("Пул URL расходится с объединением ежедневных выборок.")

    region = REGIONS["CIS9"]
    by_card = defaultdict(list)
    for row in pooled["articles"]:
        if row["sourcecountry"] in region:
            by_card[row["topic_id"]].append(row)
    members_2018 = {url for url, row in pooled_urls.items() if row["sourcecountry"] in region}
    members_2021 = {url for url, row in pooled_urls.items() if row["country_2021"] in region}
    match_streams = defaultdict(set)
    for row in pooled["articles"]:
        for name in row["match_archives"].split():
            if name.endswith(".gkg.csv.zip"):
                match_streams[row["normalized_url"]].add("translated" if ".translation." in name else "main")
    panel = [{field: row[field] for field in FIELDS} for row in pooled["gkg_series"]
             if row["grain"] == "all" and row["country_fips"] in region | {"ALL", "CIS9"}]
    baseline = next(row["baseline_urls"] for row in panel if row["country_fips"] == "ALL")
    return {
        "source": "GDELT GKG 2.1, метаданные", "from_utc": days[0], "through_utc": days[-1],
        "inputs": [{"name": row["file"], "sha256": row["sha256"]} for row in pooled["archives"]],
        "coverage": pooled["archive_coverage"], "baseline_period_urls": baseline,
        "baseline_sum_of_daily_unique": sum(next(row["baseline_urls"] for row in result["gkg_series"]
            if row["country_fips"] == "ALL" and row["grain"] == "all") for result in daily.values()),
        "candidates_sum_of_daily_unique": sum(map(len, daily_urls)), "candidates_period_urls": len(pooled_urls),
        "candidates_matched_in_both_streams": sum(len(streams) == 2 for streams in match_streams.values()),
        "country_mapping": {"cis9_2018": len(members_2018), "cis9_2021": len(members_2021),
                            "left_under_2021": len(members_2018 - members_2021),
                            "entered_under_2021": len(members_2021 - members_2018)},
        "cis9_sources": source_sensitivity([pooled_urls[url] for url in sorted(members_2018)]),
        "cis9_source_countries": {code: source_sensitivity([row for row in pooled_urls.values() if row["sourcecountry"] == code])
                                  for code in sorted(region)},
        "cis9_cards": {topic: source_sensitivity(by_card[topic]) for topic in topics}, "panel": panel,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--manifest", type=Path)
    source.add_argument("--state", type=Path)
    parser.add_argument("--archives", type=Path, required=True)
    parser.add_argument("--start", type=date.fromisoformat, required=True)
    parser.add_argument("--end", type=date.fromisoformat, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if args.end < args.start:
        parser.error("Начало периода должно предшествовать концу.")
    days = [args.start + timedelta(days=index) for index in range((args.end - args.start).days + 1)]
    paths = verified_paths(days, args.manifest or args.state, args.state is not None, args.archives)
    write_json(args.output, audit(paths))
