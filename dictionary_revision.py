"""Freeze and evaluate the search rules developed from the four second-round misses."""

import argparse
import csv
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
from dictionary_trial import PRIORITY, additions
from exports import csv_bytes
from gdelt_http import utc_now, write_json
from gkg import read_gkg
from holdout_review import extra_alias, original_heading
from multiweek import LANGUAGE, language_group
from research import normalize_url
from research_audit import COUNTRIES, EVIDENCE, NEAR, read_member, table
from research_followup import ARCHIVE_ROOT, DATA, FOLDER, ROOT, digest, filenames, freeze_rules, resume, verified_files
from review_second import RELEVANCE


PLAN = "dictionary-revision-plan.json"
LOG = "dictionary-revision-log.json"
SAMPLE = "dictionary-revision-sample.json"
BLIND = "dictionary-revision-blind.csv"
PRIMARY = "dictionary-revision-primary.csv"
SEED = "gdelt-memory-dictionary-round3-20261212"
WEEKS = ("2026-09-21", "2026-10-26")

RULES = {
    "civic-retrospective": (
        r"\b(?:on this day|a year ago today|this day \d+ years? ago|one year ago|anniversar\w*|год назад в этот день|в этот день.{0,28}лет назад|годовщин\w*|\d+[- ]лети\w*|մեկ տարի առաջ|տարի առաջ|տարեդարձ\w*|bir il əvvəl|ildönüm\w*|бір жыл бұрын|un an în urmă|aniversare\w*)",
        r"\b(?:peace (?:summit|declaration|agreement|was established)|independence|founding|деклараци\w*|мирн\w* (?:соглашен\w*|саммит\w*)|независимост\w*|խաղաղություն\w*|խաղաղության (?:գագաթնաժողով|հռչակագի\w*)|անկախությ\w*|müstəqill\w*|тәуелсізд\w*|independenț\w*|acord(?:ul)? de pace)",
    ),
    "cultural-retelling": (
        r"\b(?:premier\w*|screening\b|film festival|премьер\w*|кинопоказ\w*|показ\w*|презентаци\w*|ցուցադր\w*|պրեմիեր\w*|nümayiş\w*|көрсетіл\w*|proiecți\w*)",
        r"\b(?:historical (?:film|documentary|drama)|war documentary|historical novel|wartime (?:film|documentary)|"
        r"(?:film|book|documentary) (?:about|on) (?:the )?(?:war|deportation|occupation|genocide|famine)|"
        r"историческ\w* (?:фильм\w*|роман\w*|драм\w*)|(?:фильм\w*|книг\w*) о (?:войне|депортаци\w*|блокад\w*|репресси\w*)|"
        r"պատմական ֆիլմ\w*|tari[xh]i film\w*|тарихи фильм\w*|film istoric\w*|documentar despre (?:război|deportăr\w*|ocupați\w*))",
    ),
    "foundation-ceremony": (
        r"\b(?:national foundation day|(?:state |republic )?founding day|anniversary of (?:the )?(?:founding|independence)|"
        r"день основания (?:государства|республики)|годовщин\w* (?:основан\w*|провозглашен\w*|независимост\w*)|"
        r"անկախության օր\w*|müstəqillik günü|тәуелсіздік күні|ziua independenței|bağımsızlık günü|garaşsyzlyk güni)",
        r"\b(?:celebrat\w*|mark(?:s|ed|ing)\b|ceremon\w*|reception\b|commemorat\w*|"
        r"отмеча\w*|отмет\w*|церемон\w*|при[её]м\w*|торжеств\w*|տոն\w*|նշվ\w*|qeyd ol\w*|sărbător\w*|белгілен\w*)",
    ),
    "opaque-cultural-series": (r"\b(?:samizdat\s+club|клуб\s+самиздат\w*|самиздат\s+клуб\w*)\b",),
}
COMPILED = {rule: tuple(re.compile(signal) for signal in signals) for rule, signals in RULES.items()}


def new_rules(heading):
    text = unicodedata.normalize("NFKC", heading).casefold().replace("ё", "е")
    return [name for name, signals in COMPILED.items() if all(signal.search(text) for signal in signals)]


def key(value):
    return hashlib.sha256(f"{SEED}/{value}".encode()).hexdigest()


def development_cases(folder):
    sample = json.loads((folder / "dictionary-trial-sample.json").read_bytes())["sample"]
    dates = {row["id"]: row for row in sample}
    with (folder / "dictionary-trial-primary.csv").open(newline="", encoding="utf-8-sig") as file:
        rows = list(csv.DictReader(file))
    cases = []
    for row in rows:
        entry = dates[row["id"]]
        if row["label"] == "core" and not entry["baseline_rules"] and not entry["new_rules"]:
            cases.append({"id": row["id"], "title": entry["title"], "source": row["read_url"],
                          "matched_rules": new_rules(entry["title"])})
    if len(cases) != 4 or any(not row["matched_rules"] for row in cases):
        raise ValueError(f"Доработка не покрывает четыре известных учебных примера: {cases}")
    return cases


def register(folder):
    with ZipFile(folder / EVIDENCE) as archive:
        run = read_member(archive, "statistics.json")["run_id"]
        used = {row["filename"][:8] for row in table(archive, "archive_audit.csv")}
    for path in folder.glob("*log.json"):
        if path.name != LOG:
            log = json.loads(path.read_bytes())
            used.update(name[:8] for name in log.get("files", {}) if re.match(r"^\d{14}(?:\.translation)?\.gkg\.csv\.zip$", name))
    periods, slots, files = [], [], {}
    for monday in WEEKS:
        first = date.fromisoformat(monday)
        periods.append({"id": monday, "start": monday, "end": str(first + timedelta(days=6))})
        for weekday in range(7):
            point = first + timedelta(days=weekday)
            if point.strftime("%Y%m%d") in used:
                raise ValueError(f"Дата уже участвовала в архивной проверке: {point}")
            quarter = min(range(24), key=lambda slot: key(f"window/{weekday}/{slot}"))
            minute = 360 * (weekday % 4) + quarter * 15
            clock = f"{minute // 60:02d}:{minute % 60:02d}"
            names = filenames(point, clock)
            slots.append({"week": monday, "day": str(point), "clock": clock, "files": names})
            files.update({name: {"directory": FOLDER, "url": ARCHIVE_ROOT + name} for name in names})
    plan = {"run_id": run, "seed": SEED, "minimum_interval_seconds": 10, "periods": periods, "slots": slots,
            "files": files, "rules": {name: list(patterns) for name, patterns in RULES.items()},
            "design_sha256": digest(Path(__file__)), "previous_dictionary_sha256": digest(ROOT / "dictionary_trial.py"),
            "rule_hashes": freeze_rules(folder), "development_cases": development_cases(folder),
            "holdout_helper_sha256": digest(ROOT / "holdout_review.py"),
            "development_labels_sha256": digest(folder / "dictionary-trial-primary.csv"),
            "priority_countries": sorted(PRIORITY),
            "review_design": {"retrieved_by_either": "census", "strata": ["week", "source_country", "group"],
                              "near_limit": 2, "other_limit": 1, "priority_local_limit": 2}}
    path = folder / PLAN
    if path.exists():
        existing = json.loads(path.read_bytes())
        if {name: value for name, value in existing.items() if name != "registered_utc"} != plan:
            raise ValueError("Зафиксированный план проверки изменился")
        return existing
    plan["registered_utc"] = utc_now()
    write_json(path, plan)
    return plan


def previous_urls(folder):
    with ZipFile(folder / EVIDENCE) as archive:
        seen = {row["id"] for name in ("articles.csv", "holdout-review.csv", "multiweek-frame.csv",
                                      "dictionary-validation-review.csv", "selection-probability-review.csv")
                for row in table(archive, name)}
        for name in ("cis-fulltext-review.json", "cis-memory-search.json"):
            for row in read_member(archive, name)["rows"]:
                for field in ("url", "original_url", "read_url"):
                    if row.get(field):
                        seen.add(hashlib.sha256(normalize_url(row[field]).encode()).hexdigest()[:24])
                seen.add(row["id"])
        for name in ("multiweek-frame.csv", "dictionary-validation-review.csv"):
            for row in table(archive, name):
                if row.get("read_url"):
                    seen.add(hashlib.sha256(normalize_url(row["read_url"]).encode()).hexdigest()[:24])
    return seen


def draw(folder, plan):
    paths, log = verified_files(folder, plan, log_name=LOG)
    seen = previous_urls(folder)
    lookup, _, _ = source_maps(folder)
    lexicon = Lexicon(load_catalog()["topics"], json.loads((ROOT / "extended_aliases.json").read_bytes()))
    units, paired, overlaps = {}, [], set()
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
                if not url or country not in COUNTRIES:
                    continue
                identifier = hashlib.sha256(url.encode()).hexdigest()[:24]
                if identifier in seen:
                    overlaps.add(identifier)
                    continue
                heading = original_heading(record[26])
                lang = LANGUAGE.search(record[25])
                row = units.setdefault(identifier, {"id": identifier, "url": record[4], "title": heading,
                    "country": country, "host": host, "day": slot["day"], "week": slot["week"], "language": "",
                    "previous": set(), "added": set()})
                row["title"] = row["title"] or heading
                row["language"] = row["language"] or (lang[1].lower() if lang else "")
                catalog, _ = lexicon.find(heading, record[11], record[13])
                for route, names in (("catalog", catalog), ("focused", title_hits(heading)),
                                     ("revision", extra_alias(country, slot["day"], heading)),
                                     ("supplement", additions(heading))):
                    row["previous"].update(f"{route}:{value}" for value in names)
                row["added"].update(new_rules(heading))
    groups = defaultdict(list)
    for row in units.values():
        row["previous"] = sorted(row["previous"])
        row["added"] = sorted(row["added"])
        if row["previous"] or row["added"]:
            group = "retrieved"
        elif NEAR.search(row["title"]):
            group = "near"
        elif row["country"] in PRIORITY and language_group(row["language"]) == "other_known":
            group = "priority_local"
        else:
            group = "other"
        groups[(row["week"], row["country"], group)].append(row)
    strata, selected = {}, []
    for (week, country, group), rows in sorted(groups.items()):
        stratum = "/".join((week, country, group))
        limit = plan["review_design"].get(f"{group}_limit", len(rows))
        n = min(len(rows), limit)
        strata[stratum] = {"population": len(rows), "selected": n}
        selected.extend(row | {"stratum": stratum, "group": group, "selection_probability": n / len(rows)}
                        for row in sorted(rows, key=lambda a: key(f"row/{stratum}/{a['id']}"))[:n])
    return {"run_id": plan["run_id"], "plan": plan, "population": len(units), "paired_days": paired,
            "previous_urls_excluded": len(overlaps), "strata": strata, "sample": selected,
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
        (args.data / BLIND).write_bytes(csv_bytes(sorted(result["sample"], key=lambda a: key(f"blind/{a['id']}")), RELEVANCE))
        print(f"Парных окон: {len(result['paired_days'])}; основа: {result['population']}; на разметку: {len(result['sample'])}")
