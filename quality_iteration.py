"""Publish the paired dictionary trial, sensitivity scenarios and offline replay."""

import csv
import hashlib
import json
from collections import Counter
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZIP_DEFLATED, ZipFile

from exports import csv_bytes, json_bytes
from reproduce_report import SERIES_FIELDS, chart, core_tables, sensitivity
from review_second import LABELS, STANCES
from study_addendum import small_zip


FILE = "dictionary-validation.json"
DECISIONS = "dictionary-validation-review.csv"
SCENARIOS = "cis9-sensitivity.csv"
REPRODUCE = "reproduce-report.zip"
CHART = "weekly-candidates.svg"
FILES = (FILE, DECISIONS, SCENARIOS, REPRODUCE, CHART)
REVIEW_FIELDS = ("id", "week", "country", "language", "title", "url", "label", "published", "read_url", "read_method",
                 "practice_place", "reason", "baseline_rules", "new_rules", "stratum", "selection_probability")
SCENARIO_LABELS = {"domain_2018": "Привязка домена 2018", "affinity_2021": "Географический фокус 2015–2021",
                   "without_leading_outlet": "Без ведущего домена"}
STANCE_LABELS = {"affirming": "Поддержка или сохранение", "critical": "Критическая оценка",
                 "mixed": "Смешанная оценка", "descriptive": "Описание"}


def build(archive, folder, root):
    collection = json.loads((folder / "dictionary-trial-sample.json").read_bytes())
    plan = collection["plan"]
    plan_amendment = json.loads((folder / "dictionary-trial-plan-amendment.json").read_bytes())
    if hashlib.sha256((root / "dictionary_trial.py").read_bytes()).hexdigest() != plan["design_sha256"]:
        raise ValueError("Код проверки словаря отличается от зафиксированного")
    if len(collection["paired_days"]) != len(plan["slots"]):
        raise ValueError("Не все запланированные пары доступны для сравнения")
    if collection["run_id"] != json.loads(archive.read("statistics.json"))["run_id"]:
        raise ValueError("Проверка словаря относится к другому выпуску")
    with (folder / "dictionary-trial-primary.csv").open(newline="", encoding="utf-8-sig") as file:
        primary = list(csv.DictReader(file))
    with (folder / "stance-primary.csv").open(newline="", encoding="utf-8-sig") as file:
        stance = list(csv.DictReader(file))
    if len({row["id"] for row in stance}) != len(stance) or any(row["stance"] not in STANCES for row in stance):
        raise ValueError("Сводка позиции требует уникальных записей с допустимыми кодами")
    sample = collection.pop("sample")
    indexed = {row["id"]: row for row in primary}
    if (len(indexed) != len(primary) or indexed.keys() != {row["id"] for row in sample}
            or any(row["label"] not in LABELS or not row["reason"].strip() for row in primary)):
        raise ValueError("Первичная ведомость не покрывает контрольную выборку")
    periods = {period["id"]: period for period in plan["periods"]}
    reviewed = [row | indexed[row["id"]] for row in sample]
    confirmed = [row for row in reviewed if (row["label"] == "core" and
                 periods[row["week"]]["start"] <= row["published"] <= periods[row["week"]]["end"])]
    if any(row["label"] == "core" and not row["published"] for row in reviewed):
        raise ValueError("Дата тематической публикации должна быть подтверждена")
    results = {}
    for version in ("baseline", "supplement"):
        hits = [row for row in reviewed if row["baseline_rules"] or version == "supplement" and row["new_rules"]]
        found = [row for row in hits if row in confirmed]
        unknown = sum(row["label"] == "unavailable" for row in hits)
        results[version] = {"retrieved": len(hits), "confirmed": len(found), "unavailable": unknown,
                            "other_retrieved": len(hits) - len(found) - unknown,
                            "known_missed": len(confirmed) - len(found)}
    added = [row for row in reviewed if row["new_rules"] and not row["baseline_rules"]]
    week_rows, _, check = core_tables(archive)
    scenarios = sensitivity(archive)
    report = {"run_id": collection["run_id"], "collection": collection, "plan_amendment": plan_amendment,
              "primary_counts": dict(Counter(row["label"] for row in reviewed)),
              "primary_reviewed": len(reviewed), "primary_confirmed": len(confirmed),
              "versions": results, "added": len(added), "stance_primary_counts": dict(Counter(r["stance"] for r in stance)),
              "languages": dict(Counter(row["language"] or "unknown" for row in sample)),
              "second_review": "pending", "sensitivity": [row for row in scenarios if row["country"] == "CIS9"],
              "sensitivity_rows": len(scenarios), "verified_series_rows": check}
    report["id"] = hashlib.sha256(json_bytes(report)).hexdigest()[:16]
    board = [row | {name: " / ".join(row[name]) for name in ("baseline_rules", "new_rules")} for row in reviewed]
    return {
        FILE: json_bytes(report),
        DECISIONS: csv_bytes(board, REVIEW_FIELDS),
        SCENARIOS: csv_bytes(scenarios, SERIES_FIELDS),
        CHART: chart(week_rows).encode("utf-8"),
        REPRODUCE: small_zip({
            "reproduce_report.py": (root / "reproduce_report.py").read_bytes(),
            "reproduce_table.py": (root / "reproduce_table.py").read_bytes(),
            "README.txt": (root / "public/reproduce-report.txt").read_bytes(),
        }),
    }


def write(evidence, folder, root):
    with TemporaryDirectory(dir=evidence.parent) as temp:
        staged = Path(temp) / evidence.name
        with ZipFile(evidence) as old:
            data = build(old, folder, root)
            with ZipFile(staged, "w", ZIP_DEFLATED) as new:
                for entry in old.infolist():
                    if entry.filename not in data:
                        new.writestr(entry, old.read(entry))
                for filename, body in data.items():
                    new.writestr(filename, body)
        staged.replace(evidence)
