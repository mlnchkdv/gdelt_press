"""Compare frozen archive rules with a multilingual cultural-memory supplement."""

import argparse
import hashlib
import json
import re
import unicodedata
from collections import Counter, defaultdict
from datetime import date, timedelta
from pathlib import Path
from urllib.parse import urlsplit
from zipfile import ZipFile

from analyze_extended import Lexicon, source_maps
from catalog import load_catalog
from cis_memory import title_hits
from exports import csv_bytes
from gdelt_http import utc_now, write_json
from gkg import read_gkg
from holdout_review import extra_alias, original_heading
from multiweek import LANGUAGE, language_group
from research import normalize_url
from research_audit import COUNTRIES, EVIDENCE, NEAR, read_member, table
from research_followup import ARCHIVE_ROOT, DATA, FOLDER, ROOT, digest, filenames, freeze_rules, resume, verified_files
from review_second import RELEVANCE


PLAN = "dictionary-trial-plan.json"
LOG = "dictionary-trial-log.json"
SAMPLE = "dictionary-trial-sample.json"
BLIND = "dictionary-trial-blind.csv"
PRIMARY = "dictionary-trial-primary.csv"
WEEKS = ("2026-08-03", "2026-10-12")
SEED = "gdelt-memory-dictionary-prospective-1"
PRIORITY = {"BO", "KG", "MD", "TI", "TX", "UZ"}
RULES = {
    "exhibition-anniversary": (
        r"\b(?:exhibiti\w*|выстав\w*|экспози\w*|sərgi\w*|көрме\w*|sergi\w*|expoziți\w*|ko[‘’ʻ'\-]?rgazma\w*)",
        r"\b(?:anniversar\w*|jubile\w*|лети\w*|юбиле\w*|годовщин\w*|тарихи\w*|illiy\w*|ýyllyg\w*|anivers\w*|yillig\w*)",
    ),
    "heritage-restoration": (
        r"\b(?:реставрац\w*|restorat\w*|bərpa\w*|restavr\w*|վերականգն\w*|dikeld\w*|refac\w*|қалпына келтір\w*)",
        r"\b(?:монастыр\w*|monaster\w*|manast[ıi]r\w*|կ(?:ոթող|ամուրջ)|վանք\w*|heritage\b|памятник\w*|церк\w*|historical\b|историческ\w*|ýadygärlik\w*|ескерткіш\w*)",
    ),
    "archive-republication": (
        r"\b(?:архив\w*|archive\w*|arxiv\w*|արխիվ\w*|arhiv\w*|мұрағат\w*)",
        r"\b(?:републикац\w*|перепечат\w*|republish\w*|газет\w*|newspaper\w*|не горят\b|\d{2,3} лет назад\b)",
    ),
    "historical-collection": (
        r"\b(?:музе[йеяю]\w*|museum\w*|museu\w*|muzey\w*|museum\w*|muzeu\w*|թանգարան\w*|мұражай\w*)",
        r"\b(?:нумизмат\w*|numisma\w*|древн\w*|ancient\b|ancient coins\b|рукопис\w*|manuscript\w*|əlyazma\w*|қолжазба\w*|խոր[ը]? ժամանակ)",
    ),
    "institutional-anniversary": (
        r"\b(?:конференц\w*|conference\w*|konferens\w*|конференци\w*|conferinț\w*|համաժողով\w*)",
        r"(?:\b\d{1,3}(?:st|nd|rd|th)?\s+anniversary\s+of\b|\b\d{1,3}[-‑– ]лети\w*\s+(?:институт\w*|университет\w*|академи\w*)|\b\d{1,3}\s+(?:ýyllyg\w*|жылдық\w*|yillig\w*))",
    ),
}


def additions(heading):
    text = unicodedata.normalize("NFKC", heading).casefold().replace("ё", "е")
    return [rule for rule, signals in RULES.items() if all(re.search(signal, text) for signal in signals)]


def key(value):
    return hashlib.sha256(f"{SEED}/{value}".encode()).hexdigest()


def register(folder):
    with ZipFile(folder / EVIDENCE) as archive:
        run = read_member(archive, "statistics.json")["run_id"]
        main_days = {row["day"] for row in table(archive, "archive_audit.csv")}
    explored_days = set(main_days)
    for path in folder.glob("*log.json"):
        if path.name == LOG:
            continue
        log = json.loads(path.read_bytes())
        explored_days.update(f"{name[:4]}-{name[4:6]}-{name[6:8]}" for name in log.get("files", {})
                             if re.match(r"^\d{14}(?:\.translation)?\.gkg\.csv\.zip$", name))
    periods, slots, files = [], [], {}
    for monday in WEEKS:
        start = date.fromisoformat(monday)
        periods.append({"id": monday, "start": monday, "end": str(start + timedelta(days=6))})
        for weekday in range(7):
            point = str(start + timedelta(days=weekday))
            if point in explored_days:
                raise ValueError(f"День уже использовался при разработке: {point}")
            hour_stratum = weekday % 4
            quarter = min(range(24), key=lambda slot: key(f"window/{weekday}/{slot}"))
            minute = 360 * hour_stratum + quarter * 15
            clock = f"{minute // 60:02d}:{minute % 60:02d}"
            names = filenames(point, clock)
            slots.append({"week": monday, "day": point, "clock": clock, "files": names})
            files.update({name: {"directory": FOLDER, "url": ARCHIVE_ROOT + name} for name in names})
    plan = {"run_id": run, "seed": SEED, "minimum_interval_seconds": 10, "periods": periods, "slots": slots,
            "files": files, "rule_hashes": freeze_rules(folder), "design_sha256": digest(Path(__file__)),
            "baseline_extra_code_sha256": digest(ROOT / "holdout_review.py"),
            "addition_rules": {name: list(patterns) for name, patterns in RULES.items()},
            "development_labels_sha256": digest(folder / "multiweek-primary-review.csv"),
            "priority_countries": sorted(PRIORITY),
            "review_design": {"retrieved_by_either": "census", "strata": ["week", "source_country", "group"],
                              "near_limit": 1, "other_limit": 1, "priority_local_limit": 2}}
    path = folder / PLAN
    if path.exists():
        existing = json.loads(path.read_bytes())
        if {name: value for name, value in existing.items() if name != "registered_utc"} != plan:
            raise ValueError("Зафиксированный план проверки словаря изменился")
        return existing
    plan["registered_utc"] = utc_now()
    write_json(path, plan)
    return plan


def draw(folder, plan):
    paths, log = verified_files(folder, plan, log_name=LOG)
    with ZipFile(folder / EVIDENCE) as archive:
        previous = {row["id"] for name in ("articles.csv", "holdout-review.csv", "multiweek-frame.csv")
                    for row in table(archive, name)}
        for extra in ("cis-fulltext-review.json", "cis-memory-search.json"):
            previous.update(row["id"] for row in read_member(archive, extra)["rows"])
    lookup, _, _ = source_maps(folder)
    lexicon = Lexicon(load_catalog()["topics"], json.loads((ROOT / "extended_aliases.json").read_bytes()))
    units, paired, shared = {}, [], set()
    for slot in plan["slots"]:
        if not set(slot["files"]) <= paths.keys():
            continue
        paired.append(slot["day"])
        for name in slot["files"]:
            for record in read_gkg(paths[name]):
                if len(record) != 27 or record[2] != "1":
                    continue
                url = normalize_url(record[4])
                host = urlsplit(url).hostname or ""
                country, _, _, _ = lookup(host)
                if country not in COUNTRIES:
                    continue
                identifier = hashlib.sha256(url.encode()).hexdigest()[:24]
                if identifier in previous:
                    shared.add(identifier)
                    continue
                heading = original_heading(record[26])
                lang = LANGUAGE.search(record[25])
                row = units.setdefault(identifier, {"id": identifier, "url": record[4], "title": heading,
                    "country": country, "host": host, "day": slot["day"], "week": slot["week"], "language": "",
                    "baseline_rules": set(), "new_rules": set()})
                row["title"] = row["title"] or heading
                row["language"] = row["language"] or (lang[1].lower() if lang else "")
                catalog, _ = lexicon.find(heading, record[11], record[13])
                for route, found in (("catalog", catalog), ("focused", title_hits(heading)),
                                     ("revision", extra_alias(country, slot["day"], heading))):
                    row["baseline_rules"].update(f"{route}:{value}" for value in found)
                row["new_rules"].update(additions(heading))
    groups = defaultdict(list)
    for row in units.values():
        row["baseline_rules"] = sorted(row["baseline_rules"])
        row["new_rules"] = sorted(row["new_rules"])
        language = language_group(row["language"])
        if row["baseline_rules"] or row["new_rules"]:
            group = "retrieved"
        elif row["country"] in PRIORITY and language == "other_known":
            group = "priority_local"
        else:
            group = "near" if NEAR.search(row["title"]) else "other"
        groups[(row["week"], row["country"], group)].append(row)
    strata, selected = {}, []
    for (week, country, group), rows in sorted(groups.items()):
        stratum = "/".join((week, country, group))
        n = len(rows) if group == "retrieved" else min(len(rows), 2 if group == "priority_local" else 1)
        strata[stratum] = {"population": len(rows), "selected": n}
        selected.extend(row | {"stratum": stratum, "group": group, "selection_probability": n / len(rows)}
                        for row in sorted(rows, key=lambda a: key(f"row/{stratum}/{a['id']}"))[:n])
    return {"run_id": plan["run_id"], "plan": plan, "population": len(units), "paired_days": paired,
            "previous_urls_excluded": len(shared), "strata": strata, "sample": selected,
            "archive_log": log["files"], "verified_archives": len(paths),
            "countries": dict(sorted(Counter(row["country"] for row in units.values()).items()))}


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--data", type=Path, default=DATA)
    cli.add_argument("--collect", type=int, default=0, choices=range(29), metavar="N")
    cli.add_argument("--draw", action="store_true")
    args = cli.parse_args()
    plan = register(args.data)
    if args.collect:
        resume(args.data, args.collect, plan=plan, log_name=LOG)
    if args.draw:
        result = draw(args.data, plan)
        write_json(args.data / SAMPLE, result)
        (args.data / BLIND).write_bytes(csv_bytes(sorted(result["sample"], key=lambda a: key(f"blind/{a['id']}")),
                                                RELEVANCE))
        print(f"Парных окон: {len(result['paired_days'])}; основа: {result['population']}; на разметку: {len(result['sample'])}")
