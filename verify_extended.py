"""Reconcile the archived records and exported country and tone results independently."""

import argparse
import csv
import hashlib
import io
import json
import math
import statistics
import zipfile
from collections import Counter, defaultdict
from datetime import date, timedelta
from functools import lru_cache
from pathlib import Path
from urllib.parse import urlsplit

from collect_extended import DATA, DAYS, START, plan
from gdelt_http import utc_now, write_json
from research import normalize_url


def periods_for(value):
    observed = date.fromisoformat(value)
    elapsed = (observed - START.date()).days
    monday = START.date() + timedelta(days=elapsed - elapsed % 7)
    return (("day", value), ("week", monday.isoformat()), ("all", START.date().isoformat()))


def table_rows(archive, name):
    return list(csv.DictReader(io.StringIO(archive.read(name).decode("utf-8-sig"), newline="")))


def read_country(path):
    codes = defaultdict(set)
    with path.open(encoding="utf-8-sig", errors="replace", newline="") as stream:
        for row in csv.reader(stream, delimiter="\t"):
            if len(row) == 3 and row[1].isupper() and len(row[1]) == 2:
                codes[row[0].strip().lower()].add(row[1])

    return {domain: next(iter(values)) for domain, values in codes.items() if len(values) == 1}


def read_affinity(path):
    leaders = {}
    with path.open(encoding="utf-8-sig", errors="replace", newline="") as stream:
        for row in csv.DictReader(stream):
            domain, code = row["domain"], row["countrycode"]
            if len(code) != 2 or not code.isupper() or not row["cnt"].isdigit():
                continue
            weight = int(row["cnt"])
            best, codes = leaders.setdefault(domain, (weight, {code}))
            if weight > best:
                leaders[domain] = (weight, {code})
            elif weight == best:
                codes.add(code)
    return {domain: next(iter(codes)) for domain, (_, codes) in leaders.items() if len(codes) == 1}


def rebuild_baseline(folder, archives, articles, matches):
    country = read_country(folder / "reference" / "sources-2018.txt")
    affinity = read_affinity(folder / "reference" / "affinity-2021.csv")

    @lru_cache(maxsize=60000)
    def country_codes(host):
        labels = host.strip(".").split(".")
        chain = [".".join(labels[i:]) for i in range(len(labels) - 1)]
        return tuple(next((mapping[key] for key in chain if key in mapping), "??")
                     for mapping in (country, affinity))

    seen = set()
    totals = Counter()
    alternative = Counter()
    candidate = {row["normalized_url"]: row for row in articles}
    expected_links = {(row["normalized_url"], name) for row in matches for name in row["match_archives"].split()}
    traced_links = set()
    traced_tones = set()
    raw_urls = input_rows = completed = 0
    for metadata in sorted(archives, key=lambda a: a["filename"]):
        path = folder / "archives" / metadata["filename"]
        with path.open("rb") as stream:
            assert hashlib.file_digest(stream, "sha256").hexdigest() == metadata["sha256"]
        records = eligible = 0
        applicable_periods = periods_for(metadata["day"])
        with zipfile.ZipFile(path) as archive, archive.open(archive.namelist()[0]) as stream:
            for entry in io.TextIOWrapper(stream, encoding="utf-8", errors="replace", newline="\n"):
                records += 1
                cols = entry.rstrip("\r\n").split("\t")
                if len(cols) != 27 or cols[2] != "1":
                    continue
                normalized = normalize_url(cols[4])
                if not normalized:
                    continue
                eligible += 1
                article = candidate.get(normalized)
                if article:
                    link = normalized, path.name
                    if link in expected_links:
                        traced_links.add(link)
                    if path.name == article["first_match_archive"] and article["tone"]:
                        try:
                            value, positive, negative = map(float, cols[15].split(",")[:3])
                        except ValueError:
                            pass
                        else:
                            if math.isclose(value, positive - negative, abs_tol=0.000002) and value == float(article["tone"]):
                                traced_tones.add(normalized)
                if normalized in seen:
                    continue
                seen.add(normalized)
                code, geographic_focus = country_codes(urlsplit(normalized).hostname or "")
                if article:
                    assert (article["first_day_utc"], article["first_slot_utc"], article["first_stream"]) == (
                        metadata["day"], metadata["start_utc"], metadata["stream"]), normalized
                    assert (article["sourcecountry"] or "??", article["country_2021"] or "??") == (
                        code, geographic_focus), normalized
                for kind, start in applicable_periods:
                    totals[kind, start, "ALL"] += 1
                    totals[kind, start, code] += 1
                    alternative[kind, start, "ALL"] += 1
                    alternative[kind, start, geographic_focus] += 1
        assert records == int(metadata["rows"]) and eligible == int(metadata["eligible_rows"]), path.name
        completed += 1
        input_rows += records
        raw_urls += eligible
        if completed % 40 == 0:
            print(f"Checked {completed}/{len(archives)} archives", flush=True)
    assert expected_links == traced_links, expected_links - traced_links
    assert traced_tones == {row["normalized_url"] for row in articles if row["tone"]}
    return seen, totals, alternative, raw_urls, input_rows, len(traced_tones)


def build(folder):
    with zipfile.ZipFile(folder / "GDELT_Extended_Evidence.zip") as archive:
        assert archive.testzip() is None
        stats = json.loads(archive.read("statistics.json"))
        archives = table_rows(archive, "archive_audit.csv")
        manifest = json.loads(archive.read("archive_manifest.json"))
        cards = table_rows(archive, "cards.csv")
        pairs = table_rows(archive, "matches.csv")
        articles = table_rows(archive, "articles.csv")
        series = table_rows(archive, "country_series.csv")
        tones = table_rows(archive, "tone_series.csv")
        baselines = table_rows(archive, "country_baselines_2018_2021.csv")
    expected_plan = {row["filename"]: row for row in plan(manifest.get("windows_per_stratum", 1))}
    assert {row["filename"]: row for row in manifest["plans"]} == expected_plan
    assert len(archives) == len({row["filename"] for row in archives}) == len(expected_plan)
    for row in archives:
        expected = expected_plan[row["filename"]]
        assert all(row[field] == str(expected[field]) for field in ("day", "start_utc", "stream", "stratum_utc"))
    for reference in stats["national_sources"]:
        with (folder / "reference" / reference["file"]).open("rb") as stream:
            assert hashlib.file_digest(stream, "sha256").hexdigest() == reference["sha256"]
    all_urls, rebuilt, alternate, raw_urls, input_rows, raw_tones = rebuild_baseline(folder, archives, articles, pairs)
    assert len(archives) == stats["used_archives"]
    assert len(all_urls) == stats["baseline_urls"] and raw_urls == stats["eligible_row_occurrences"]
    assert input_rows == stats["input_rows"]
    assert len(articles) == len({row["normalized_url"] for row in articles}) == stats["candidate_urls"]
    assert {row["normalized_url"] for row in articles} <= all_urls
    assert len(pairs) == len({(row["topic_id"], row["normalized_url"]) for row in pairs}) == stats["pairs"]
    assert {row["normalized_url"] for row in pairs} == {row["normalized_url"] for row in articles}
    assert len(cards) == len({r["topic_id"] for r in cards}) == 96
    kept = None
    if reference := stats.get("reference_release"):
        older = folder / "baseline" / "GDELT_Extended_Evidence.zip"
        with older.open("rb") as stream:
            assert hashlib.file_digest(stream, "sha256").hexdigest() == reference["evidence_sha256"]
        with zipfile.ZipFile(older) as previous:
            original_files = {row["filename"]: row["sha256"] for row in table_rows(previous, "archive_audit.csv")}
            original_urls = {row["normalized_url"] for row in table_rows(previous, "articles.csv")}
            original_pairs = {(row["topic_id"], row["normalized_url"]) for row in table_rows(previous, "matches.csv")}
        assert original_files.items() <= {row["filename"]: row["sha256"] for row in archives}.items()
        assert original_urls <= {row["normalized_url"] for row in articles}
        assert original_pairs <= {(row["topic_id"], row["normalized_url"]) for row in pairs}
        kept = len(original_urls)
    for row in baselines:
        key = (row["grain"], row["period_utc"], row["country_fips"])
        assert int(row["baseline_2018"]) == rebuilt[key], key
        assert int(row["baseline_2021"]) == alternate[key], key
    baseline_keys = {(r["grain"], r["period_utc"], r["country_fips"]) for r in baselines}
    assert len(baselines) == len(baseline_keys)
    assert {key for totals in (rebuilt, alternate) for key, value in totals.items() if value} <= baseline_keys

    by_card = defaultdict(list)
    matched, scores = Counter(), defaultdict(list)
    for row in pairs:
        topic, stamp = row["topic_id"], row["first_day_utc"]
        assert 0 <= (date.fromisoformat(stamp) - START.date()).days < DAYS
        by_card[topic].append(row)
        for grain, period in periods_for(stamp):
            for country in ("ALL", row["sourcecountry"] or "??"):
                key = (topic, grain, period, country)
                matched[key] += 1
                if row["tone"]:
                    scores[key].append(float(row["tone"]))
    for row in cards:
        subset = by_card[row["topic_id"]]
        assert len(subset) == int(row["articles"])
        assert sum(bool(a["sourcecountry"]) for a in subset) == int(row["country_known"])
        assert sum(bool(a["tone"]) for a in subset) == int(row["tone_n"])
    series_keys, tone_keys = set(), set()
    for row in series:
        grain, start, country = row["grain"], row["period_start_utc"], row["country_fips"]
        wanted = rebuilt[grain, start, country]
        key = row["topic_id"], grain, start, country
        assert key not in series_keys, key
        series_keys.add(key)
        expected = matched[key]
        if not int(row["paired_slots"]):
            assert row["baseline_urls"] == row["matched_urls"] == row["share_pct"] == ""
            continue
        assert int(row["baseline_urls"]) == wanted and int(row["matched_urls"]) == expected <= wanted
        if wanted:
            assert math.isclose(float(row["share_pct"]), expected / wanted * 100, abs_tol=0.00000000006)
        else:
            assert row["share_pct"] == ""
    for row in tones:
        key = row["topic_id"], row["grain"], row["period_start_utc"], row["country_fips"]
        assert key not in tone_keys, key
        tone_keys.add(key)
        sample = scores.get(key, [])
        assert int(row["tone_n"]) == len(sample)
        if sample:
            assert math.isclose(float(row["tone_mean"]), statistics.mean(sample), abs_tol=0.000000006)
            assert math.isclose(float(row["tone_median"]), statistics.median(sample), abs_tol=0.000000006)
            assert min(sample) == float(row["tone_low"]) and max(sample) == float(row["tone_high"])
        else:
            assert row["tone_mean"] == row["tone_median"] == ""
    assert matched.keys() <= series_keys
    assert scores.keys() <= tone_keys
    result = {"run_id": stats["run_id"], "checked_utc": utc_now(), "archives_verified": len(archives), "baseline_urls": len(all_urls),
              "candidate_urls": len(articles), "cards": len(cards), "country_rows": len(series),
              "tone_rows": len(tones), "candidate_raw_tones_verified": raw_tones, "lookup_baseline_rows": len(baselines),
              "prior_candidate_urls_retained": kept}
    write_json(folder / "independent-checks.json", result)
    print(result, flush=True)


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--data", type=Path, default=DATA)
    args = cli.parse_args()
    build(args.data)
