"""Publish comparative search counts against the held-out full-text decisions."""

import csv
import hashlib
import json
from collections import Counter
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZIP_DEFLATED, ZipFile

from exports import csv_bytes, json_bytes
from review_second import LABELS
from selection_quality import ratio, score_group


FILE = "dictionary-revision-validation.json"
DECISIONS = "dictionary-revision-review.csv"
FILES = (FILE, DECISIONS)
FIELDS = ("id", "week", "country", "host", "language", "title", "url", "label", "published", "read_url",
          "read_method", "practice_place", "reason", "outcome", "previous", "added", "stratum", "selection_probability")
RULE_LABELS = {"civic-retrospective": "Годовщинное осмысление политического события",
               "cultural-retelling": "Кино и книги как работа с прошлым",
               "foundation-ceremony": "Церемонии основания и независимости",
               "opaque-cultural-series": "Серии культурных встреч с непрозрачным заголовком"}


def compare(rows, strata):
    """All candidates are reviewed. Sampling takes place only outside the union."""
    neither = [row for row in rows if not row["previous"] and not row["added"]]
    random_strata = {row["stratum"] for row in neither if
                     strata[row["stratum"]]["population"] > strata[row["stratum"]]["selected"]}
    outside = score_group(neither, strata, .05 / max(1, 2 * len(random_strata)))
    results = {}
    for version in ("previous", "revised"):
        hits = [row for row in rows if row["previous"] or (version == "revised" and row["added"])]
        counts = Counter(row["outcome"] for row in hits)
        missed_at_census = [row for row in rows if version == "previous" and row["added"] and not row["previous"]]
        missed = Counter(row["outcome"] for row in missed_at_census)
        lower = missed["yes"] + outside["bound_low"]
        upper = missed["yes"] + missed["unknown"] + outside["bound_high"]
        confirmed, possible = counts["yes"], counts["yes"] + counts["unknown"]
        results[version] = {"retrieved": len(hits), "confirmed": confirmed, "not_confirmed": counts["no"],
                            "unresolved": counts["unknown"], "known_missed": missed["yes"] + outside["confirmed_sample"],
                            "precision_range": [ratio(confirmed, len(hits)), ratio(possible, len(hits))],
                            "recall_95": [ratio(confirmed, confirmed + upper), ratio(possible, possible + lower)]}
    return results


def prepare(folder, key):
    from dictionary_revision import LOG, PLAN, PRIMARY, SAMPLE, register

    sample = json.loads((folder / SAMPLE).read_bytes())
    plan = register(folder)
    if sample["plan"] != plan or key != sample["run_id"] or len(sample["paired_days"]) != len(plan["slots"]):
        raise ValueError("Для выпуска нужны все контрольные окна и исходный протокол")
    if sample["archive_log"] != json.loads((folder / LOG).read_bytes())["files"]:
        raise ValueError("Журнал архивов изменился. Повторите построение ведомости.")
    if json.loads((folder / PLAN).read_bytes()) != plan:
        raise ValueError("План сбора не совпадает с зарегистрированным")
    with (folder / PRIMARY).open(encoding="utf-8-sig", newline="") as stream:
        lines = list(csv.DictReader(stream))
    reviewed = {row["id"]: row for row in lines}
    selected = sample.pop("sample")
    periods = {row["id"]: row for row in plan["periods"]}
    if (len(reviewed) != len(lines) or reviewed.keys() != {row["id"] for row in selected}
            or any(None in row or row["label"] not in LABELS or not (row["reason"] or "").strip() for row in lines)):
        raise ValueError("Ведомость должна содержать одно решение по каждому отобранному URL")
    rows = []
    for entry in selected:
        note = reviewed[entry["id"]]
        day = note["published"]
        if day:
            date.fromisoformat(day)
        period = periods[entry["week"]]
        outcome = "unknown" if note["label"] == "unavailable" else "no"
        if note["label"] == "core":
            outcome = "unknown" if not day else "yes" if period["start"] <= day <= period["end"] else "no"
        rows.append(entry | note | {"outcome": outcome})

    results = compare(rows, sample["strata"])
    added = [row for row in rows if row["added"] and not row["previous"]]
    types = {name: dict(Counter(row["outcome"] for row in added if name in row["added"])) for name in RULE_LABELS}
    summary = {"run_id": key, "collection": sample, "versions": results, "added_by_rule": types,
               "reviewed": len(rows), "reviewer_count": 1, "primary_counts": dict(Counter(row["label"] for row in rows)),
               "recovered": [row for row in added if row["outcome"] == "yes"],
               "other_additions": [row for row in added if row["outcome"] == "no"],
               "still_missed": [row for row in rows if not row["previous"] and not row["added"] and row["outcome"] == "yes"],
               "by_week": {week: compare([row for row in rows if row["week"] == week], sample["strata"])
                           for week in periods},
               "added_urls": len(added)}
    summary["id"] = hashlib.sha256(json_bytes(summary)).hexdigest()[:16]
    board = [row | {name: " / ".join(row[name]) for name in ("previous", "added")} for row in rows]
    return {FILE: json_bytes(summary), DECISIONS: csv_bytes(board, FIELDS)}


def write(evidence, folder):
    with TemporaryDirectory(dir=evidence.parent) as temp:
        staged = Path(temp) / evidence.name
        with ZipFile(evidence) as old:
            key = json.loads(old.read("statistics.json"))["run_id"]
            data = prepare(folder, key)
            with ZipFile(staged, "w", ZIP_DEFLATED) as new:
                for entry in old.infolist():
                    if entry.filename not in data:
                        new.writestr(entry, old.read(entry))
                for filename, body in data.items():
                    new.writestr(filename, body)
        staged.replace(evidence)
