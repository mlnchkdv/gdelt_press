"""Reproduce a country-stratified review from already verified GDELT GKG archives."""

import argparse
import csv
import hashlib
import io
import json
import re
from collections import Counter, defaultdict
from datetime import date
from pathlib import Path
from urllib.parse import urlsplit
from zipfile import ZipFile

from analyze_extended import Lexicon, source_maps
from catalog import load_catalog
from cis_memory import title_hits
from dictionary_revision import new_rules
from dictionary_trial import additions
from exports import csv_bytes, json_bytes
from gdelt_http import utc_now, write_json
from gkg import read_gkg
from holdout_review import extra_alias, original_heading
from multiweek import LANGUAGE
from research import normalize_url
from research_audit import COUNTRIES, EVIDENCE, NEAR, read_member, table
from research_followup import DATA, ROOT, digest, freeze_rules
from review_second import RELEVANCE


PLAN = "expanded-fulltext-plan.json"
SAMPLE = "expanded-fulltext-sample.json"
BLIND = "expanded-fulltext-blind.csv"
PRIMARY = "expanded-fulltext-primary.csv"
SEED = "gdelt-memory-paired-fulltext-expanded-1"
MAX_PER_CELL = {"marked": 7, "near": 2, "background": 2}
SUPPLEMENTS = ("followup-archive-log.json", "multiweek-archive-log.json", "dictionary-trial-log.json",
               "dictionary-revision-log.json", "fulltext-holdout-log.json")
EXCLUDED_TABLES = ("research-blind-sample.csv", "selection-probability-review.csv", "holdout-review.csv",
                   "multiweek-frame.csv", "dictionary-validation-review.csv", "dictionary-revision-review.csv",
                   "fulltext-holdout-review.csv", "cis-fulltext-review.csv", "cis-memory-search.csv")
STRONG = (
    r"\b(?:память|памяти|памятью|памятная церемония|мемориал\w*|репресси\w*|депортаци\w*|"
    r"реставрац\w*|культурн\w* наследи\w*|историческ\w* наследи\w*|"
    r"commemorat\w*|remembrance|memorial\w*|deportat\w*|"
    r"archival exhibition|historical heritage|restoration of|cultural heritage|"
    r"comemor\w*|memoria istoric\w*|patrimoniul cultural|monumente istorice|"
    r"իրավահիշ\w*|հիշատակի\w*|հիշատակ\w*|ցեղասպան\w*|ժառանգություն\w*|"
    r"şəhid\w*|xatirəsinə|mədəni irs|tarixi irs|"
    r"еске алу|тарихи мұра|саяси қуғын\w*|tarixiy meros|xotira\w*|hatyra\w*|"
    r"muzeý\w*|kitaphana\w*|ýadygärlik\w*|таърих\w*|ёдгор\w*|эстелик\w*)\b",
    r"(?:\b(?:opened|unveiled|honored|exhibition|museum|concert|conference|откры\w*|выстав\w*|музей\w*|"
    r"памятник\w*|портрет\w*|бюст\w*|конференц\w*|sərgi\w*|sergi\w*|muzey\w*|muzeu\w*|"
    r"expoziți\w*)\b.{0,100}\b(?:anniversary|dedicated|founding|юбиле\w*|посвящ\w*|годовщин\w*|"
    r"архивн\w*|тарих\w*|anivers\w*|illiy\w*|ýyl\w*)\b|\b\d{2,3}[-– ]лети\w*)",
)


def key(value):
    return hashlib.sha256(f"{SEED}/{value}".encode()).hexdigest()


def previous(archive):
    seen = set()
    for member in EXCLUDED_TABLES:
        for row in table(archive, member):
            if row.get("id"):
                seen.add(row["id"])
            for name in ("url", "read_url", "original_url", "archive_url", "published_url"):
                if row.get(name):
                    seen.add(hashlib.sha256(normalize_url(row[name]).encode()).hexdigest()[:24])
    audits = read_member(archive, "research-audit.json")
    seen.update(row["id"] for name in ("audit_findings", "stance") for row in audits[name])
    supplemental = read_member(archive, "publisher-panel-result.json") if "publisher-panel-result.json" in archive.namelist() else None
    panel = supplemental["rows"] if supplemental else table(archive, "publisher-panel.csv")
    seen.update(hashlib.sha256(normalize_url(row["url"]).encode()).hexdigest()[:24] for row in panel if row.get("url"))
    return seen


def registration(folder):
    with ZipFile(folder / EVIDENCE) as archive:
        run = read_member(archive, "statistics.json")["run_id"]
        names = {row["filename"]: {"directory": "archives", "sha256": row["sha256"]}
                 for row in table(archive, "archive_audit.csv")}
        extra_tx = read_member(archive, "turkmenistan-gkg-audit.json")["archives"]
        seen = previous(archive)
    for log in SUPPLEMENTS:
        entries = json.loads((folder / log).read_bytes())["files"]
        merge(names, entries, "followup-archives")
    merge(names, extra_tx, "turkmenistan-gkg")
    paired = {name: info for name, info in names.items()
              if {f"{name[:14]}.gkg.csv.zip", f"{name[:14]}.translation.gkg.csv.zip"} <= names.keys()}
    plan = {"run_id": run, "seed": SEED, "archives": paired, "gkg_requests": 0,
            "frozen_exclusions": sorted(seen), "headline_signals": list(STRONG), "max_selected_per_country_cell": MAX_PER_CELL,
            "code_sha256": {file: digest(ROOT / file) for file in ("expanded_fulltext.py", "fulltext_memory_rules.py",
                                                                  "fetch_fulltext_holdout.py", "holdout_review.py",
                                                                  "dictionary_trial.py", "dictionary_revision.py")},
            "metadata_sha256": freeze_rules(folder), "publication_date_offsets": [-3, 1]}
    path = folder / PLAN
    if path.exists():
        old = json.loads(path.read_bytes())
        if {name: value for name, value in old.items() if name != "registered_utc"} != plan:
            raise ValueError("Исходные файлы или зарегистрированный план расширения изменились")
        return old
    plan["registered_utc"] = utc_now()
    write_json(path, plan)
    return plan


def merge(archive_map, entries, directory):
    for name, info in entries.items():
        if info.get("status") != "ok" or not info.get("sha256"):
            continue
        if not re.fullmatch(r"\d{14}(?:\.translation)?\.gkg\.csv\.zip", name):
            raise ValueError(f"Недопустимый архив в журнале: {name}")
        old = archive_map.setdefault(name, {"directory": directory, "sha256": info["sha256"]})
        if old["sha256"] != info["sha256"]:
            raise ValueError(f"Две копии архива различаются: {name}")


def make_frame(folder, plan):
    lookup, _, _ = source_maps(folder)
    lexicon = Lexicon(load_catalog()["topics"], json.loads((ROOT / "extended_aliases.json").read_bytes()))
    excluded = set(plan["frozen_exclusions"])
    units, skipped = {}, set()
    for i, (name, spec) in enumerate(sorted(plan["archives"].items()), 1):
        path = folder / spec["directory"] / name
        if digest(path) != spec["sha256"]:
            raise ValueError(f"Контрольный хеш не совпал: {name}")
        day = date(int(name[:4]), int(name[4:6]), int(name[6:8])).isoformat()
        for record in read_gkg(path):
            if len(record) != 27 or record[2] != "1":
                continue
            url = normalize_url(record[4])
            host = urlsplit(url).hostname or ""
            country, _, publisher, _ = lookup(host)
            if not url or country not in COUNTRIES:
                continue
            identifier = hashlib.sha256(url.encode()).hexdigest()[:24]
            if identifier in excluded:
                skipped.add(identifier)
                continue
            heading = original_heading(record[26])
            lang = LANGUAGE.search(record[25])
            row = units.setdefault(identifier, {"id": identifier, "url": record[4], "title": heading,
                "country": country, "host": host, "publisher": publisher, "day": day, "week": day[:7],
                "language": "", "current": set(), "experimental": set(), "title_fields": set()})
            row["title"] = row["title"] or heading
            row["language"] = row["language"] or (lang[1].lower() if lang else "")
            catalog, _ = lexicon.find(heading, record[11], record[13])
            for route, names in (("catalog", catalog), ("focused", title_hits(heading)),
                                 ("revision", extra_alias(country, day, heading))):
                row["current"].update(f"{route}:{value}" for value in names)
            row["experimental"].update(additions(heading) + new_rules(heading))
            if heading:
                row["title_fields"].add(heading)
        if i % 100 == 0:
            print(f"{i}/{len(plan['archives'])} архивов", flush=True)
    return units, skipped


def draw(folder, plan):
    units, skipped = make_frame(folder, plan)
    groups = defaultdict(list)
    marked = tuple(re.compile(value, re.I) for value in plan["headline_signals"])
    for row in units.values():
        for field in ("current", "experimental", "title_fields"):
            row[field] = sorted(row[field])
        if not row["title_fields"]:
            continue
        grade = "background"
        if any(pattern.search(title) for title in row["title_fields"] for pattern in marked):
            grade = "marked"
        elif any(NEAR.search(title) for title in row["title_fields"]):
            grade = "near"
        groups[(row["country"], grade)].append(row)
    strata, selected = {}, []
    for (country, grade), rows in sorted(groups.items()):
        label = f"{country}/{grade}"
        n = min(len(rows), MAX_PER_CELL[grade])
        strata[label] = {"population": len(rows), "selected": n}
        selected.extend(row | {"stratum": label, "grade": grade, "selection_probability": n / len(rows)}
                        for row in sorted(rows, key=lambda a: key(f"{label}/{a['id']}"))[:n])
    compact_plan = {name: value for name, value in plan.items() if name != "frozen_exclusions"}
    return {"run_id": plan["run_id"], "plan_sha256": hashlib.sha256(json_bytes(plan)).hexdigest(),
            "plan": compact_plan, "population": len(units), "previous_urls_excluded": len(skipped),
            "titled_population": sum(row["population"] for row in strata.values()), "strata": strata,
            "sample": selected, "countries": dict(sorted(Counter(row["country"] for row in units.values()).items()))}


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--data", type=Path, default=DATA)
    cli.add_argument("--draw", action="store_true")
    args = cli.parse_args()
    protocol = registration(args.data)
    print(f"Зафиксировано {len(protocol['archives'])} архивов", flush=True)
    if args.draw:
        result = draw(args.data, protocol)
        write_json(args.data / SAMPLE, result)
        (args.data / BLIND).write_bytes(csv_bytes(sorted(result["sample"], key=lambda a: key(f"review/{a['id']}")), RELEVANCE))
        print(f"Основа: {result['population']}; на разметку: {len(result['sample'])}", flush=True)
