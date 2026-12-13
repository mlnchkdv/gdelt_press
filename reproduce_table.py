"""Reproduce the published CIS without Russia table using Python's standard library."""

import argparse
import csv
import hashlib
import io
import json
import math
import statistics
import sys
from pathlib import Path
from zipfile import ZipFile

TABLE = "cis9_reproduced.csv"
FIELDS = ("country_fips", "country", "matched_urls", "baseline_urls", "share_pct", "tone_n", "tone_mean")


def rows(archive, name):
    return list(csv.DictReader(io.StringIO(archive.read(name).decode("utf-8-sig"), newline="")))


def reproduce(archive):
    quality = json.loads(archive.read("quality-summary.json"))
    stats = json.loads(archive.read("statistics.json"))
    cis = quality["cis"]
    members = [row for row in cis["countries"] if row["code"] != "RS"]
    article_rows = rows(archive, "articles.csv")
    if len({row["normalized_url"] for row in article_rows}) != len(article_rows):
        raise ValueError("Тематическая таблица содержит повторяющиеся нормализованные URL")
    denominators = {row["country_fips"]: int(row["baseline_2018"])
                    for row in rows(archive, "country_baselines_2018_2021.csv") if row["grain"] == "all"}
    result = []
    regions = [("CIS9", "СНГ без России", {row["code"] for row in members}, cis["without_russia"])]
    regions.extend((row["code"], row["label"], {row["code"]}, row) for row in members)
    for code, label, countries, published in regions:
        selected = [row for row in article_rows if row["sourcecountry"] in countries]
        tone = [float(row["tone"]) for row in selected if row["tone"] != ""]
        matched = len(selected)
        total = sum(denominators.get(key, 0) for key in countries)
        if matched > total or not all(math.isfinite(value) for value in tone):
            raise ValueError(f"Некорректный знаменатель или тональность: {code}")
        share = 100 * matched / total if total else None
        mean = statistics.fmean(tone) if tone else None
        source = (matched, total, len(tone))
        target = (published["candidates"], published["baseline"], published["tone_n"])
        if source != target or not same(share, published["share_pct"]) or not same(mean, published["tone"]):
            raise ValueError(f"Независимый пересчёт расходится с опубликованной таблицей: {code}")
        result.append(dict(zip(FIELDS, (code, label, matched, total, share, len(tone), mean), strict=True)))
    return stats["run_id"], result


def same(actual, expected):
    return actual is expected if actual is None or expected is None else math.isclose(actual, expected, abs_tol=0.00000001)


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--evidence", required=True, type=Path)
    cli.add_argument("--manifest", required=True, type=Path)
    cli.add_argument("--output", type=Path, default=Path(TABLE))
    args = cli.parse_args()
    manifest = json.loads(args.manifest.read_bytes())
    with args.evidence.open("rb") as stream:
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
    if digest != manifest["sha256"]["downloads/GDELT_Extended_Evidence.zip"]:
        cli.error("Хеш пакета доказательств не совпадает с манифестом")
    with ZipFile(args.evidence) as archive:
        run_id, result = reproduce(archive)
    if manifest["study"] != run_id:
        cli.error("Манифест относится к другому исследованию")
    with args.output.open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.DictWriter(stream, FIELDS)
        writer.writeheader()
        writer.writerows(result)
    totals = result[0]
    sys.stdout.write(f"{run_id} CIS9 {totals['matched_urls']} / {totals['baseline_urls']} URL; "
                     f"V2Tone n={totals['tone_n']}, mean={totals['tone_mean']:.8f}\n")
