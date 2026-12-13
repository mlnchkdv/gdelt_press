"""Reproduce the core report tables and chart from a hashed release, offline."""

import argparse
import csv
import hashlib
import html
import json
import statistics
from collections import Counter, defaultdict
from datetime import date, timedelta
from pathlib import Path
from zipfile import ZipFile

from reproduce_table import FIELDS as CIS_FIELDS, TABLE as CIS_TABLE, reproduce, rows, same


SERIES_FIELDS = ("scope", "country", "scenario", "start", "end", "excluded_publisher", "baseline_urls",
                 "matched_urls", "story_groups", "per_10000_urls", "tone_n", "tone_url", "tone_story")


def require(condition, label):
    if not condition:
        raise ValueError(f"Данные выпуска не прошли сверку: {label}")


def num(value):
    return float(value) if value != "" else None


def tone(values):
    if not values:
        return (0, None, None, None, None)
    return len(values), statistics.fmean(values), statistics.median(values), min(values), max(values)


def weekly_start(day, start):
    point = date.fromisoformat(day)
    return str(start + timedelta(days=7 * ((point - start).days // 7)))


def measures(items, baseline, stories):
    grouped = defaultdict(list)
    for row in items:
        group = grouped[stories[row["id"]]]
        if row["tone"]:
            group.append(float(row["tone"]))
    values = [value for values in grouped.values() for value in values]
    means = [statistics.fmean(values) for values in grouped.values() if values]
    return {"baseline_urls": baseline, "matched_urls": len(items), "story_groups": len(grouped),
            "per_10000_urls": 10000 * len(items) / baseline if baseline else None, "tone_n": len(values),
            "tone_url": statistics.fmean(values) if values else None,
            "tone_story": statistics.fmean(means) if means else None}


def sensitivity(archive):
    article_rows = rows(archive, "articles.csv")
    articles = {row["id"]: row for row in article_rows}
    validation = json.loads(archive.read("research-validation.json"))
    stories = validation["stability"]["story_assignment"]
    require(stories.keys() == articles.keys(), "идентификаторы сюжетной группировки")
    evidence = rows(archive, "publication-lineage.csv")
    require(len(evidence) == len({row["id"] for row in evidence}), "уникальность исходных наблюдений СНГ")
    quality = json.loads(archive.read("quality-summary.json"))["cis"]
    codes = [row["code"] for row in quality["countries"] if row["code"] != "RS"]
    bases = {(row["grain"], row["period_utc"], row["country_fips"]):
             (int(row["baseline_2018"]), int(row["baseline_2021"]))
             for row in rows(archive, "country_baselines_2018_2021.csv")}
    stats = json.loads(archive.read("statistics.json"))
    start, end = stats["period_start_utc"], stats["period_end_utc"]
    output = []
    for country in ("CIS9", *codes):
        members = set(codes) if country == "CIS9" else {country}
        base = [row for row in evidence if row["country"] in members]
        found = [articles[row["id"]] for row in base if row["id"] in articles]
        require({row["id"] for row in found} == {row["id"] for row in article_rows if row["sourcecountry"] in members},
                f"URL в страновой привязке {country}")
        require(len(base) == sum(bases.get(("all", start, key), (0, 0))[0] for key in members),
                f"знаменатель по доменам {country}")
        common = {"scope": "period", "country": country, "start": start, "end": end}
        output.append(common | {"scenario": "domain_2018"} | measures(found, len(base), stories))
        publishers = Counter(row["archive_publisher"] for row in base if row["archive_publisher"])
        if publishers:
            leader = min(publishers, key=lambda key: (-publishers[key], key))
            eligible = [row for row in base if row["archive_publisher"] != leader]
            remaining = [articles[row["id"]] for row in eligible if row["id"] in articles]
            output.append(common | {"scenario": "without_leading_outlet", "excluded_publisher": leader}
                          | measures(remaining, len(eligible), stories))
        alternate = [row for row in article_rows if row["country_2021"] in members]
        alternate_total = sum(bases.get(("all", start, key), (0, 0))[1] for key in members)
        output.append(common | {"scenario": "affinity_2021"} | measures(alternate, alternate_total, stories))
        for period in quality["without_russia_weekly"]:
            start_week, end_week = period["from"], period["to"]
            base_week = [row for row in base if start_week <= row["day"] <= end_week]
            found_week = [articles[row["id"]] for row in base_week if row["id"] in articles]
            computed = measures(found_week, len(base_week), stories)
            if country == "CIS9":
                require((computed["baseline_urls"], computed["matched_urls"], computed["tone_n"]) ==
                        (period["baseline"], period["candidates"], period["tone_n"])
                        and same(computed["tone_url"], period["tone"]), f"сводка СНГ {start_week}")
            output.append({"scope": "week", "country": country, "start": start_week, "end": end_week,
                           "scenario": "domain_2018"} | computed)
    return output


def core_tables(archive):
    stats = json.loads(archive.read("statistics.json"))
    first = date.fromisoformat(stats["period_start_utc"])
    articles = rows(archive, "articles.csv")
    article_by_id = {row["id"]: row for row in articles}
    pairs = rows(archive, "matches.csv")
    cards = rows(archive, "cards.csv")
    require(len(articles) == len(article_by_id) == stats["candidate_urls"], "тематические URL")
    require(len(pairs) == len({(row["topic_id"], row["id"]) for row in pairs}) == stats["pairs"], "связи карточек")
    require({row["id"] for row in pairs} == article_by_id.keys(), "связь статьи и карточек")
    base = {(row["grain"], row["period_utc"], row["country_fips"]): int(row["baseline_2018"])
            for row in rows(archive, "country_baselines_2018_2021.csv")}
    daily = Counter(row["first_day_utc"] for row in articles)
    require(daily == Counter({row["day"]: row["candidate_urls"] for row in stats["by_day"]}), "дневные объёмы")
    weekly = defaultdict(lambda: {"baseline_urls": 0, "matched_urls": 0, "paired_slots": 0})
    for row in stats["by_day"]:
        day = row["day"]
        start = weekly_start(day, first)
        require(base.get(("day", day, "ALL"), 0) == row["baseline_urls"], f"дневной знаменатель {day}")
        weekly[start]["baseline_urls"] += base.get(("day", day, "ALL"), 0)
        weekly[start]["matched_urls"] += daily[day]
        weekly[start]["paired_slots"] += row["paired_slots"]
    week_rows = [{"start": start, **record,
                  "share_pct": 100 * record["matched_urls"] / record["baseline_urls"] if record["baseline_urls"] else None}
                 for start, record in sorted(weekly.items())]
    require(sum(record["baseline_urls"] for record in week_rows) == stats["baseline_urls"], "общий знаменатель")
    counts, estimates, per_card = Counter(), defaultdict(list), defaultdict(list)
    for pair in pairs:
        record = article_by_id[pair["id"]]
        topic, day, country = pair["topic_id"], record["first_day_utc"], record["sourcecountry"] or "??"
        per_card[topic].append(record)
        for grain, period in (("day", day), ("week", weekly_start(day, first)), ("all", str(first))):
            for label in ("ALL", country):
                key = topic, grain, period, label
                counts[key] += 1
                if record["tone"]:
                    estimates[key].append(float(record["tone"]))
    top = []
    for card in cards:
        topic = card["topic_id"]
        data = per_card[topic]
        result = len(data), sum(bool(row["sourcecountry"]) for row in data), sum(bool(row["tone"]) for row in data)
        require(result == tuple(int(card[field]) for field in ("articles", "country_known", "tone_n")), topic)
        top.append(dict(zip(("topic_id", "title", "matched_urls", "known_country", "tone_n"),
                            (topic, card["title"], *result), strict=True)))
    top.sort(key=lambda row: (-row["matched_urls"], row["topic_id"]))
    checked = {}
    for name in ("country_series.csv", "tone_series.csv"):
        observed = set()
        for row in rows(archive, name):
            topic, grain, period, country = key = tuple(row[field] for field in
                ("topic_id", "grain", "period_start_utc", "country_fips"))
            require(key not in observed, f"повтор в {name}: {key}")
            observed.add(key)
            has_slots = bool(int(row["paired_slots"]))
            require(num(row["matched_urls"]) == (counts[key] if has_slots else None), f"числитель {name} {key}")
            if name == "country_series.csv":
                baseline = base.get((grain, period, country), 0)
                require(num(row["baseline_urls"]) == (baseline if has_slots else None), f"знаменатель {key}")
                require(same(num(row["share_pct"]), 100 * counts[key] / baseline if baseline else None), f"доля {key}")
            else:
                target = ("tone_n", "tone_mean", "tone_median", "tone_low", "tone_high")
                require(all(same(num(row[field]), value) for field, value in zip(target, tone(estimates.get(key, [])))),
                        f"V2Tone {key}")
        require(counts.keys() <= observed, f"пропуски в {name}")
        checked[name] = len(observed)
    return week_rows, top, checked


def chart(rows):
    max_value = max(1, *(row["matched_urls"] for row in rows))
    body = []
    for index, row in enumerate(rows):
        x = 70 + index * 149
        h = round(200 * row["matched_urls"] / max_value)
        body.extend([f'<rect x="{x}" y="{247-h}" width="98" height="{h}" fill="#236178"/>',
                     f'<text x="{x+49}" y="{239-h}" text-anchor="middle">{row["matched_urls"]}</text>',
                     f'<text x="{x+49}" y="270" text-anchor="middle">{html.escape(row["start"])}</text>'])
    alt = ", ".join(f"{row['start']} — {row['matched_urls']}" for row in rows)
    return ('<svg xmlns="http://www.w3.org/2000/svg" width="680" height="292" viewBox="0 0 680 292" '
            'font-family="sans-serif" font-size="15" role="img" aria-labelledby="title description">'
            '<title id="title">Уникальные тематические URL по неделям UTC</title>'
            f'<desc id="description">{html.escape(alt)}</desc><rect width="100%" height="100%" fill="white"/>'
            '<line x1="52" x2="648" y1="248" y2="248" stroke="#424c51"/>' + "".join(body) + "</svg>\n")


def write_table(path, fields, records):
    with path.open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=fields)
        writer.writeheader()
        writer.writerows(records)


def main(evidence, manifest_path, output):
    manifest = json.loads(manifest_path.read_bytes())
    with evidence.open("rb") as stream:
        expected = manifest["sha256"]["downloads/GDELT_Extended_Evidence.zip"]
        require(hashlib.file_digest(stream, "sha256").hexdigest() == expected, "SHA-256 пакета")
    with ZipFile(evidence) as archive:
        key, cis = reproduce(archive)
        require(manifest["study"] == key, "идентификатор исследования")
        weeks, cards, checked = core_tables(archive)
        scenarios = sensitivity(archive)
        published = rows(archive, "cis9-sensitivity.csv")
        require(len(scenarios) == len(published), "число сценариев")
        for row, prior in zip(scenarios, published):
            require(all(str(row.get(field, "")) == prior[field] for field in SERIES_FIELDS
                        if field not in {"per_10000_urls", "tone_url", "tone_story"})
                    and all(same(row[field], num(prior[field])) for field in ("per_10000_urls", "tone_url", "tone_story")),
                    f"сценарий {row['country']}/{row['scenario']}/{row['start']}")
    output.mkdir(parents=True, exist_ok=True)
    write_table(output / CIS_TABLE, CIS_FIELDS, cis)
    write_table(output / "weekly-coverage.csv", tuple(weeks[0]), weeks)
    write_table(output / "catalog-cards.csv", tuple(cards[0]), cards)
    write_table(output / "cis9-sensitivity.csv", SERIES_FIELDS, scenarios)
    (output / "weekly-candidates.svg").write_text(chart(weeks), encoding="utf-8")
    result = {"study": key, "edition": manifest["edition"], "series_rows": checked, "sensitivity_rows": len(scenarios)}
    (output / "verification.json").write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(result))


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--evidence", required=True, type=Path)
    cli.add_argument("--manifest", required=True, type=Path)
    cli.add_argument("--out", required=True, type=Path)
    args = cli.parse_args()
    main(args.evidence, args.manifest, args.out)
