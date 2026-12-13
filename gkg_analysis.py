"""Use the published GKG calculations for new archive requests."""

import hashlib
import json
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta
from functools import lru_cache

from analyze_extended import METRICS, UNKNOWN, Lexicon, aggregate, build_sample, scan, source_maps
from catalog import ROOT, load_catalog
from gdelt_http import utc_now
from gkg import archive_info, geography
from quality_summary import CIS_COUNTRIES
from research import COLUMNS, save_run

REFERENCE = ROOT / "data/extended"
REGIONS = {"CIS": set(CIS_COUNTRIES), "CIS9": set(CIS_COUNTRIES) - {"RS"}}
LABELS = {"CIS": "СНГ · все страны", "CIS9": "СНГ без России"}


@lru_cache(maxsize=1)
def reference():
    return source_maps(REFERENCE)


def calculate(paths, run):
    settings = run["settings"]
    registry = load_catalog()
    topics = [topic for topic in registry["topics"] if topic["id"] in settings["topic_ids"]]
    aliases = (ROOT / "extended_aliases.json").read_bytes()
    lexicon = Lexicon(registry["topics"], json.loads(aliases))
    start, end = (date.fromisoformat(settings[field]) for field in ("start", "end"))
    days = [(start + timedelta(days=index)).isoformat() for index in range((end - start).days + 1)]
    by_slot = defaultdict(dict)
    for path in paths:
        info = archive_info(path)
        by_slot[info["timestamp_utc"]][info["variant"]] = info, path
    counts = Counter(stamp[:10] for stamp, files in by_slot.items() if set(files) == {"main", "translated"})
    slots = {day: counts[day] for day in days}
    eligible, excluded = [], []
    for stamp, files in sorted(by_slot.items()):
        for variant, (info, path) in sorted(files.items()):
            if len(files) != 2:
                excluded.append(info | {"status": "unpaired"})
                continue
            with path.open("rb") as stream:
                checksum = hashlib.file_digest(stream, "sha256").hexdigest()
            # scan accepts an absolute source path. Keep only the basename in the export.
            eligible.append(info | {"filename": path.resolve(), "day": stamp[:10], "start_utc": stamp,
                                    "stream": "translation" if variant == "translated" else variant,
                                    "sha256": checksum, "bytes": path.stat().st_size})
    inputs = settings | {"modes": list(METRICS), "dictionary_sha256": hashlib.sha256(aliases).hexdigest(),
                         "dictionary_version": lexicon.source["version"], "registry_version": registry["version"],
                         "method": "paired-gkg-study-1"}
    coverage = [{"day": day, "paired_slots": slots[day], "unpaired_files": sum(
        arc["timestamp_utc"][:10] == day for arc in excluded)} for day in days]
    if not eligible:
        return run | {"settings": inputs, "status": "archive_unavailable", "finished_utc": utc_now(),
                      "archive_coverage": coverage, "excluded_archives": excluded}

    lookup, labels, maps = reference()
    first, candidates, archive_rows, qa = scan(REFERENCE, eligible, lexicon, lookup)
    for arc in archive_rows:
        arc["filename"] = arc["file"]
    # Keep dictionaries for all entities so rule competition is identical to the published study.
    # Output and geography use only the requested topics.
    entities = {topic["entity"] for topic in topics}
    relevant = {url: row for url, row in candidates.items() if entities & row["evidence"].keys()}
    _, pairs, records, _, _ = build_sample(first, relevant, archive_rows, topics)
    countries = {row[4] for row in first.values()} | set(CIS_COUNTRIES)
    dimensions = [topic | {"countries": sorted(set(topic["countries"]) | (countries - {UNKNOWN}))}
                  for topic in topics]
    cards, series, tone, _, _ = aggregate(first, pairs, dimensions, days, slots)
    for code, members in REGIONS.items():
        subset = {url: row for url, row in first.items() if row[4] in members}
        matched = [row for row in pairs if row["sourcecountry"] in members]
        _, local_series, local_tone, _, _ = aggregate(subset, matched, topics, days, slots)
        series.extend(row | {"country_fips": code} for row in local_series if row["country_fips"] == "ALL")
        tone.extend(row | {"country_fips": code} for row in local_tone if row["country_fips"] == "ALL")
    tone_by_key = {(row["topic_id"], row["grain"], row["period_start_utc"], row["country_fips"]): row for row in tone}
    panel = []
    for row in series:
        code = row["country_fips"]
        key = row["topic_id"], row["grain"], row["period_start_utc"], code
        score = tone_by_key.get(key, {})
        panel.append(row | {field: score.get(field) for field in
                            ("tone_mean", "tone_median", "tone_low", "tone_high")} | {
            "period_start_utc": start.isoformat() if row["grain"] == "all" else row["period_start_utc"],
            "tone_n": (score.get("tone_n", 0) if row["paired_slots"] else None),
        })
    labels = labels | LABELS
    timeline = []
    for row in panel:
        code = row["country_fips"]
        values = []
        if row["grain"] == "day" and code == "ALL":
            values.append(("GKGMetadata", "matched_urls", "baseline_urls"))
        if row["grain"] == "week":
            values.extend((("GKGCountryShare", "share_pct", "baseline_urls"), ("GKGTone", "tone_mean", "tone_n")))
        for mode, value, denominator in values:
            timeline.append({"topic_id": row["topic_id"], "mode": mode, "series": labels.get(code, code),
                             "country_fips": code, "time_utc": row["period_start_utc"] + "T00:00:00+00:00",
                             "value": row[value], "denominator": row[denominator], "paired_slots": row["paired_slots"],
                             "matched_urls": row["matched_urls"], "global_share_pct": None})
    articles = [{field: row.get(field, "") for field in COLUMNS} | {
        "seen_utc": row["first_slot_utc"], "evidence": "GKG-метаданные", "match_fields": row["match_fields"],
        "match_evidence": row["match_evidence"], "match_archives": row["match_archives"],
        "country_method": "GDELT Geog Lookup 2018" if row["sourcecountry"] else "",
        "tone": row["tone"], "country_2021": row["country_2021"],
    } for row in pairs]
    observations = []
    for arc in archive_rows + excluded:
        stamp = datetime.fromisoformat(arc["timestamp_utc"])
        observations.append({"topic_id": "", "mode": "GKGMetadata", "url": arc["url"], "origin": "archive",
                             "start_utc": stamp.isoformat(), "end_exclusive_utc": (stamp + timedelta(minutes=15)).isoformat(),
                             "status": arc.get("status", "ok"), "response_sha256": arc.get("sha256"),
                             "row_count": arc.get("matching_rows"), "archive_rows": arc.get("rows")})
    return run | {
        "settings": inputs | {"references": maps}, "status": "ok" if articles else "empty",
        "source": "GDELT GKG 2.1, парные архивы", "finished_utc": utc_now(),
        "results": {card["topic_id"]: {mode: {"status": "ok" if card[key] else "empty", "records": card[key]}
                     for mode, key in zip(METRICS, ("articles", "country_known", "tone_n"))} for card in cards},
        "topics": [topic | {"query": " / ".join(rule["phrase"] for rule in lexicon.rules[topic["entity"]]),
                           "rules": lexicon.rules[topic["entity"]]}
                   for topic in topics],
        "articles": articles, "timeline": timeline, "gkg_series": panel, "gkg_qa": dict(qa),
        "archives": archive_rows, "excluded_archives": excluded, "archive_coverage": coverage, "observations": observations,
        "country_groups": {code: sorted(members) for code, members in REGIONS.items()},
        "geography": geography(records, archive_rows, "GKG 2.1, упоминания", len(relevant)),
    }


def collect_paired(data_dir, paths, run):
    result = calculate(paths, run)
    save_run(data_dir, result)
    return result
