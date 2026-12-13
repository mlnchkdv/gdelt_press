"""Collect a fresh paired archival frame for an offline full-text comparison."""

import argparse
import hashlib
import json
import re
from collections import Counter, defaultdict
from datetime import date, timedelta
from pathlib import Path
from urllib.parse import urlsplit
from zipfile import ZipFile

from analyze_extended import Lexicon, source_maps
from catalog import load_catalog
from cis_memory import title_hits
from dictionary_revision import new_rules, previous_urls
from dictionary_trial import additions
from exports import csv_bytes
from fulltext_memory_rules import RULES
from gdelt_http import utc_now, write_json
from gkg import read_gkg
from holdout_review import extra_alias, original_heading
from multiweek import LANGUAGE
from research import normalize_url
from research_audit import COUNTRIES, EVIDENCE, NEAR, read_member, table
from research_followup import ARCHIVE_ROOT, DATA, FOLDER, ROOT, digest, filenames, freeze_rules, resume, verified_files
from review_second import RELEVANCE


PLAN = "fulltext-holdout-plan.json"
LOG = "fulltext-holdout-log.json"
SAMPLE = "fulltext-holdout-sample.json"
BLIND = "fulltext-holdout-blind.csv"
PRIMARY = "fulltext-holdout-primary.csv"
DECISIONS = "fulltext-holdout-bodies.json"
SEED = "gdelt-memory-paired-fulltext-1"
WEEKS = ("2026-08-24", "2026-09-28")
SLOTS = ((1, "05:45"), (3, "08:00"), (5, "12:45"))
DEVELOPMENT = {
    "be11465f9adec651ae7de7e0": ("archive-research", "Изучение и каталогизация источников и памятников раскрыты в тексте. Заголовок указывает на наследие без архивных признаков."),
    "366868d03836c649d02d37fb": ("commemorative-practice", "Рабочий словарь пропустил форму «ко Дню памяти». Минута молчания и почтение погибших прямо названы в теле статьи."),
    "10cb538ddc7d8b8a3be9b1d6": ("independence-retrospective", "В заголовке юбилей обозначен числом. В тексте объясняется связь с независимостью и ранними годами суверенитета."),
}


def key(value):
    return hashlib.sha256(f"{SEED}/{value}".encode()).hexdigest()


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
        for offset, clock in SLOTS:
            point = first + timedelta(days=offset)
            if point.strftime("%Y%m%d") in used:
                raise ValueError(f"День уже использовался в других архивных проверках: {point}")
            names = filenames(point, clock)
            slots.append({"week": monday, "day": str(point), "clock": clock, "files": names})
            files.update({name: {"directory": FOLDER, "url": ARCHIVE_ROOT + name} for name in names})
    plan = {"run_id": run, "seed": SEED, "minimum_interval_seconds": 15, "periods": periods, "slots": slots,
            "files": files, "rules": {name: list(patterns) for name, patterns in RULES.items()},
            "design_sha256": digest(Path(__file__)), "fulltext_rules_sha256": digest(ROOT / "fulltext_memory_rules.py"),
            "metadata_rule_sha256": freeze_rules(folder),
            "comparison_code_sha256": {name: digest(ROOT / name) for name in
                                       ("holdout_review.py", "dictionary_revision.py", "dictionary_trial.py")},
            "development_labels_sha256": digest(folder / "dictionary-revision-primary.csv"),
            "development": {key: list(value) for key, value in DEVELOPMENT.items()},
            "review_design": {"retrieved_by_either_metadata_route": "census", "strata": ["week", "source_country", "group"],
                              "near_limit": 3, "other_limit": 2, "date_source": "publisher",
                              "fulltext_version": "headline_and_two_adjacent_editorial_body_paragraphs"}}
    path = folder / PLAN
    if path.exists():
        existing = json.loads(path.read_bytes())
        if {name: value for name, value in existing.items() if name != "registered_utc"} != plan:
            raise ValueError("Зафиксированный план проверки изменился")
        return existing
    plan["registered_utc"] = utc_now()
    write_json(path, plan)
    return plan


def draw(folder, plan):
    paths, log = verified_files(folder, plan, log_name=LOG)
    seen = previous_urls(folder) | DEVELOPMENT.keys()
    with ZipFile(folder / EVIDENCE) as archive:
        for row in table(archive, "dictionary-revision-review.csv"):
            seen.add(row["id"])
            if row["read_url"]:
                seen.add(hashlib.sha256(normalize_url(row["read_url"]).encode()).hexdigest()[:24])
    lookup, _, _ = source_maps(folder)
    lexicon = Lexicon(load_catalog()["topics"], json.loads((ROOT / "extended_aliases.json").read_bytes()))
    units, paired, overlaps = {}, [], set()
    for slot in plan["slots"]:
        if not set(slot["files"]) <= paths.keys():
            continue
        paired.append(slot["day"])
        for filename in slot["files"]:
            for record in read_gkg(paths[filename]):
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
                source_language = LANGUAGE.search(record[25])
                row = units.setdefault(identifier, {"id": identifier, "url": record[4], "title": heading,
                    "country": country, "host": host, "day": slot["day"], "week": slot["week"], "language": "",
                    "current": set(), "experimental": set(), "title_fields": set()})
                row["title"] = row["title"] or heading
                row["language"] = row["language"] or (source_language[1].lower() if source_language else "")
                catalog, _ = lexicon.find(heading, record[11], record[13])
                for route, names in (("catalog", catalog), ("focused", title_hits(heading)),
                                     ("revision", extra_alias(country, slot["day"], heading))):
                    row["current"].update(f"{route}:{value}" for value in names)
                row["experimental"].update(additions(heading) + new_rules(heading))
                if heading:
                    row["title_fields"].add(heading)
    strata, selected = {}, []
    grouped = defaultdict(list)
    for row in units.values():
        for field in ("current", "experimental", "title_fields"):
            row[field] = sorted(row[field])
        group = "retrieved" if row["current"] or row["experimental"] else "near" if NEAR.search(row["title"]) else "other"
        grouped[(row["week"], row["country"], group)].append(row)
    for (week, country, group), rows in sorted(grouped.items()):
        stratum = "/".join((week, country, group))
        limit = plan["review_design"].get(f"{group}_limit", len(rows))
        n = min(len(rows), limit)
        strata[stratum] = {"population": len(rows), "selected": n}
        selected.extend(row | {"stratum": stratum, "group": group, "selection_probability": n / len(rows)}
                        for row in sorted(rows, key=lambda a: key(f"sample/{stratum}/{a['id']}"))[:n])
    return {"run_id": plan["run_id"], "plan": plan, "population": len(units), "paired_days": paired,
            "previous_urls_excluded": len(overlaps), "strata": strata, "sample": selected,
            "archive_log": log["files"], "verified_archives": len(paths),
            "countries": dict(sorted(Counter(row["country"] for row in units.values()).items()))}


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--data", type=Path, default=DATA)
    cli.add_argument("--collect", type=int, default=0, choices=range(13), metavar="N")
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
