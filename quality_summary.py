"""Reproduce the selection, geographic and tone sensitivity checks from the evidence ZIP."""

import argparse
import csv
import io
import json
import statistics
import tempfile
import zipfile
from collections import Counter, defaultdict
from datetime import date, timedelta
from pathlib import Path
from urllib.parse import urlsplit

from exports import csv_bytes

CIS_COUNTRIES = {
    "AJ": "Азербайджан", "AM": "Армения", "BO": "Беларусь", "KZ": "Казахстан", "KG": "Кыргызстан",
    "MD": "Молдова", "RS": "Россия", "TI": "Таджикистан", "TX": "Туркменистан", "UZ": "Узбекистан",
}
CIS_SOURCES = [
    {"label": "Исполком СНГ. Состав Содружества", "url": "https://today.e-cis.info/index.php?id=78"},
    {"label": "МИД Туркменистана. Ассоциированное членство", "url": "https://mfa.gov.tm/ru/news/6386"},
    {"label": "Парламентский комитет ЕС — Молдова. Срок выхода", "url":
     "https://www.moldpres.md/uploads/0/images/large/990a848f8f3e33210195d64d3ffc574d_final-statement-17th-eu-moldova-pac-05-05-2026_69facec8322ec.pdf#page=7"},
]
FULLTEXT_REVIEW = "cis-fulltext-review.json"
FULLTEXT_CATEGORIES = {
    "memory_core": ("Историческая память — основная тема",
                    "В центре текста коммеморация, сохранение наследия или публичный спор о трактовке прошлого."),
    "memory_context": ("Сопутствующий контекст памяти",
                       "Памятная рамка, мемориал или правовое ограничение прославления режима входят в текст о другом событии."),
    "political_reference": ("Политическая отсылка",
                            "Прошлое служит аналогией или историческим аргументом в обсуждении современной политики."),
    "historical_background": ("Исторический фон",
                              "Биографические или ретроспективные сведения поясняют основное событие."),
    "routine": ("Обычное упоминание",
                "Имя входит в программу, название, адрес или биографический факт без работы с памятью."),
    "unmatched": ("Совпадение в тексте не подтверждено",
                  "В основном тексте публикации указанное GDELT совпадение не найдено."),
}


def mean(values):
    return statistics.fmean(values) if values else None


def cis_summary(articles, baselines):
    candidates = defaultdict(list)
    for row in articles:
        if row["sourcecountry"] in CIS_COUNTRIES:
            candidates[row["sourcecountry"]].append(row)
    totals = {row["country_fips"]: int(row["baseline_2018"]) for row in baselines if row["grain"] == "all"}

    def summary(rows, denominator):
        scores = [float(row["tone"]) for row in rows if row["tone"] not in (None, "")]
        assert len(rows) <= denominator
        return {"candidates": len(rows), "baseline": denominator, "tone_n": len(scores), "tone": mean(scores),
                "share_pct": 100 * len(rows) / denominator if denominator else None}

    countries = [{"code": code, "label": name} | summary(candidates[code], totals.get(code, 0))
                 for code, name in CIS_COUNTRIES.items()]
    regional_rows = [row for rows in candidates.values() for row in rows]
    focused = [row for row in regional_rows if row["sourcecountry"] != "RS"]
    focused_codes = set(CIS_COUNTRIES) - {"RS"}
    alternative = [row for row in articles if row["country_2021"] in focused_codes]
    alternative_base = sum(int(row["baseline_2021"]) for row in baselines
                           if row["grain"] == "all" and row["country_fips"] in focused_codes)
    weekly_denominators = Counter()
    for row in baselines:
        if row["grain"] == "week" and row["country_fips"] in CIS_COUNTRIES and row["country_fips"] != "RS":
            weekly_denominators[row["period_utc"]] += int(row["baseline_2018"])
    weeks = sorted(row["period_utc"] for row in baselines
                   if row["grain"] == "week" and row["country_fips"] == "ALL")
    weekly = []
    for stamp in weeks:
        end = (date.fromisoformat(stamp) + timedelta(days=6)).isoformat()
        subset = [row for row in focused if stamp <= row["first_day_utc"] <= end]
        weekly.append({"from": stamp, "to": end} | summary(subset, weekly_denominators[stamp]))
    return {
        "code": "CIS", "label": "СНГ · все страны", "members": list(CIS_COUNTRIES), "sources": CIS_SOURCES,
        "definition": ("Состав зафиксирован для периода исследования. Включены Молдова, для которой срок выхода "
                       "наступает в апреле 2027 года, и Туркменистан как ассоциированный участник."),
        "countries": countries,
        "total": summary(regional_rows, sum(row["baseline"] for row in countries)),
        "without_russia": summary(focused, sum(row["baseline"] for row in countries if row["code"] != "RS")),
        "without_russia_weekly": weekly,
        "without_russia_affinity_2021": summary(alternative, alternative_base),
    }


def summarize(stats, articles, matches, cards, baselines, review):
    sections = {row["topic_id"]: int(row["section"]) for row in cards}
    headline_matches = [row for row in matches if "title" in row["match_fields"].split(",")]
    headline_ids = {row["id"] for row in headline_matches}
    headline_cards = {row["topic_id"] for row in headline_matches}
    pairs = Counter((row["entity_id"], row["id"]) for row in matches)
    sample = [row for row in review if row["decision"]]
    memory = [row for row in sample if row["decision"] == "memory"]
    weekly = defaultdict(list)
    clusters = defaultdict(list)
    by_headline = defaultdict(list)
    start = date.fromisoformat(stats["period_start_utc"])
    for row in articles:
        if row["tone"] in ("", None):
            continue
        score = float(row["tone"])
        week = (date.fromisoformat(row["first_day_utc"]) - start).days // 7 + 1
        weekly[week].append(score)
        key = ("title", row["story_candidate"]) if row["story_candidate"] else ("url", row["id"])
        clusters[key].append(score)
        by_headline[row["id"] in headline_ids].append(score)
    scores = [score for values in weekly.values() for score in values]
    omitted = [mean([score for week, values in weekly.items() if week != omit for score in values]) for omit in weekly]
    omitted = [value for value in omitted if value is not None]

    primary = Counter(row["sourcecountry"] or "??" for row in articles)
    alternative = Counter(row["country_2021"] or "??" for row in articles)
    baseline = {row["country_fips"]: row for row in baselines if row["grain"] == "all"}
    geographic_rows = []
    for code in sorted(primary.keys() | alternative.keys(), key=lambda key: (-primary[key], key)):
        base = baseline[code]
        a, b = int(base["baseline_2018"]), int(base["baseline_2021"])
        assert primary[code] <= a and alternative[code] <= b
        geographic_rows.append({"code": code, "n_2018": primary[code], "base_2018": a, "n_2021": alternative[code],
                                "base_2021": b, "share_2018": 100 * primary[code] / a if a else None,
                                "share_2021": 100 * alternative[code] / b if b else None})
    cis = cis_summary(articles, baselines)
    focus_rows = [row for row in articles if row["sourcecountry"] in CIS_COUNTRIES and row["sourcecountry"] != "RS"]
    focus_ids = {row["id"] for row in focus_rows}
    focus_topics = {row["topic_id"] for row in matches if row["id"] in focus_ids}
    cis["without_russia"].update(
        headline_matches=len(focus_ids & headline_ids), positive_cards=len(focus_topics),
        positive_event_cards=sum(sections[key] >= 3 for key in focus_topics),
        positive_countries=len({row["sourcecountry"] for row in focus_rows}),
        domains=len({row["domain"] for row in focus_rows}),
    )
    if reference := stats.get("reference_release"):
        old = reference["cis"]
        cis["reference"] = {key: reference[key] for key in ("run_id", "paired_slots", "evidence_sha256")} | {
            "total": old["total"], "without_russia": old["without_russia"], "countries": old["countries"],
        }
    return {
        "run_id": stats["run_id"],
        "coverage": {"paired_slots": stats["paired_slots"], "calendar_slots": len(stats["by_day"]) * 96,
                     "zero_cards": sum(int(row["articles"]) == 0 for row in cards),
                     "positive_event_cards": sum(int(row["articles"]) > 0 and sections[row["topic_id"]] >= 3 for row in cards),
                     "event_cards": sum(section >= 3 for section in sections.values())},
        "selection": {"headline_urls": len(headline_ids), "metadata_only_urls": len(articles) - len(headline_ids),
                      "headline_cards": len(headline_cards), "entity_url_pairs": len(pairs),
                      "reviewed": len(sample), "reviewed_memory": len(memory),
                      "reviewed_memory_with_title_cue": sum(str(row["title_cue"]).lower() == "true" for row in memory)},
        "countries": {"different_both": sum(bool(row["sourcecountry"] and row["country_2021"])
                                             and row["sourcecountry"] != row["country_2021"] for row in articles),
                      "unknown_2018": primary["??"], "unknown_2021": alternative["??"], "rows": geographic_rows},
        "cis": cis,
        "tone": {"url_count": len(scores), "url_mean": mean(scores), "title_groups": len(clusters),
                 "repeated_title_groups": sum(len(values) > 1 for values in clusters.values()),
                 "title_weighted_mean": mean([mean(values) for values in clusters.values()]),
                 "headline_mean": mean(by_headline[True]), "metadata_only_mean": mean(by_headline[False]),
                 "leave_week_out_min": min(omitted, default=None), "leave_week_out_max": max(omitted, default=None),
                 "weekly": [{"week": key, "n": len(values), "mean": mean(values)} for key, values in sorted(weekly.items())]},
    }


def fulltext_snapshot(config, stats, articles, matches):
    eligible = {row["id"]: row for row in articles
                if row["sourcecountry"] in CIS_COUNTRIES and row["sourcecountry"] != "RS"}
    if config["run_id"] != stats["run_id"] or set(config["notes"]) != set(eligible):
        raise ValueError("Полнотекстовая разметка должна однозначно покрывать текущий срез СНГ без России.")
    reviewed_on = date.fromisoformat(config["reviewed_on"]).isoformat()
    if not config["reviewer"].strip():
        raise ValueError("Укажите исполнителя и дату проверки.")
    topics = defaultdict(set)
    for row in matches:
        topics[row["id"]].add(row["topic_id"])
    rows = []
    for article in sorted(eligible.values(), key=lambda row: (row["sourcecountry"], row["url"])):
        note = config["notes"][article["id"]]
        published = date.fromisoformat(note["published"]).isoformat()
        category = note["category"]
        read_url = note.get("read_url", article["url"])
        parsed = urlsplit(read_url)
        if category not in FULLTEXT_CATEGORIES or not note["reason"].strip() or not note["label"].strip():
            raise ValueError(f"Неполная разметка публикации {article['id']}.")
        if parsed.scheme not in {"https", "http"} or not parsed.hostname:
            raise ValueError(f"Адрес проверки не соответствует URL публикации {article['id']}.")
        rows.append({
            "id": article["id"], "country": article["sourcecountry"], "country_label": CIS_COUNTRIES[article["sourcecountry"]],
            "title": article["title"], "label": note["label"], "original_url": article["url"], "read_url": read_url,
            "first_observed_utc": article["first_day_utc"], "published": published,
            "in_publication_window": stats["period_start_utc"] <= published <= stats["period_end_utc"],
            "topic_ids": ", ".join(sorted(topics[article["id"]])), "category": category,
            "classification": FULLTEXT_CATEGORIES[category][0], "reason": note["reason"],
        })
    counts = Counter(row["category"] for row in rows)
    current = Counter(row["category"] for row in rows if row["in_publication_window"])
    summary = {
        "reviewed": len(rows), "reviewer": config["reviewer"], "reviewed_on": reviewed_on,
        "published_in_period": sum(current.values()),
        "categories": [{"code": key, "label": label, "rule": rule, "count": counts[key], "in_period": current[key]}
                       for key, (label, rule) in FULLTEXT_CATEGORIES.items()],
    }
    return config | {"summary": summary, "rows": rows}


def archive_analysis(archive, config=None):
    def rows(name):
        return list(csv.DictReader(io.StringIO(archive.read(name).decode("utf-8-sig"), newline="")))

    stats, articles, matches = json.loads(archive.read("statistics.json")), rows("articles.csv"), rows("matches.csv")
    quality = summarize(stats, articles, matches, rows("cards.csv"), rows("country_baselines_2018_2021.csv"), rows("review.csv"))
    if config is None and FULLTEXT_REVIEW in archive.namelist():
        config = json.loads(archive.read(FULLTEXT_REVIEW))
    audit = fulltext_snapshot(config, stats, articles, matches) if config is not None else None
    if audit:
        quality["cis"]["fulltext"] = audit["summary"]
    return quality, audit


def from_archive(archive):
    return archive_analysis(archive)[0]


def embed(evidence, quality, checks, audit=None):
    verification = json.loads(checks.read_text(encoding="utf-8"))
    if verification["run_id"] != quality["run_id"] or verification["candidate_raw_tones_verified"] != quality["tone"]["url_count"]:
        raise ValueError("Проверка исходных файлов относится к другому корпусу.")
    payloads = {"quality-summary.json": quality, "independent-checks.json": verification}
    if audit:
        payloads[FULLTEXT_REVIEW] = audit
    replacements = {name: json.dumps(value, ensure_ascii=False, indent=2).encode("utf-8") + b"\n"
                    for name, value in payloads.items()}
    if audit:
        replacements["cis-fulltext-review.csv"] = csv_bytes(audit["rows"], tuple(audit["rows"][0]))
    with tempfile.TemporaryDirectory(dir=evidence.parent) as temp:
        output = Path(temp) / evidence.name
        with zipfile.ZipFile(evidence) as source, zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED) as target:
            for name in source.namelist():
                if name not in replacements:
                    target.writestr(name, source.read(name))
            for name, value in replacements.items():
                target.writestr(name, value)
        output.replace(evidence)


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("evidence", nargs="?", type=Path, default=Path(__file__).resolve().parent
                     / "data/extended/GDELT_Extended_Evidence.zip")
    cli.add_argument("--embed", action="store_true", help="Update the derived quality and verification records in the evidence ZIP.")
    args = cli.parse_args()
    notes = args.evidence.with_name(FULLTEXT_REVIEW)
    config = json.loads(notes.read_text(encoding="utf-8")) if args.embed and notes.is_file() else None
    with zipfile.ZipFile(args.evidence) as evidence:
        quality, audit = archive_analysis(evidence, config)
    if args.embed:
        embed(args.evidence, quality, args.evidence.with_name("independent-checks.json"), audit)
    else:
        print(json.dumps(quality, ensure_ascii=True, indent=2))
