"""Reconcile primary decisions and compare both search methods on identical URL sets."""

import csv
import hashlib
import json
from collections import Counter, defaultdict
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZIP_DEFLATED, ZipFile

from exports import csv_bytes, json_bytes
from fulltext_holdout_results import FIELDS as HOLDOUT_FIELDS, compare, example, receipt
from fulltext_memory_rules import signals
from review_second import LABELS


FILE = "expanded-fulltext-validation.json"
REVIEW = "expanded-fulltext-review.csv"
FILES = (FILE, REVIEW)
FIELDS = (*HOLDOUT_FIELDS, "day", "publisher", "grade", "story", "date_offset")


def paired_positives(rows):
    results = dict.fromkeys(("both", "only_current", "only_fulltext", "neither"), 0)
    for row in rows:
        if row["outcome"] != "yes":
            continue
        current, fulltext = row["current_match"], row["fulltext_match"]
        bucket = ("both" if fulltext else "only_current") if current else ("only_fulltext" if fulltext else "neither")
        results[bucket] += 1
    return results


def build(archive, folder, cache):
    from expanded_fulltext import PRIMARY, SAMPLE, registration

    sample = json.loads((folder / SAMPLE).read_bytes())
    plan = registration(folder)
    plan_hash = hashlib.sha256(json_bytes(plan)).hexdigest()
    if (sample["plan_sha256"] != plan_hash or sample["run_id"] != json.loads(archive.read("statistics.json"))["run_id"]
            or sample["plan"]["archives"] != plan["archives"]):
        raise ValueError("Рамка должна соответствовать зафиксированному плану")
    selected = sample.pop("sample")
    with (folder / PRIMARY).open(encoding="utf-8-sig", newline="") as stream:
        notes = list(csv.DictReader(stream))
    reviewed = {row["id"]: row for row in notes}
    if (len(reviewed) != len(notes) or reviewed.keys() != {row["id"] for row in selected}
            or reviewed.keys() & set(plan["frozen_exclusions"])
            or any(None in row or row["label"] not in LABELS or not (row["reason"] or "").strip() for row in notes)):
        raise ValueError("Нужна новая полная ведомость с одним решением на URL")
    min_offset, max_offset = plan["publication_date_offsets"]
    rows = []
    for entry in selected:
        note = reviewed[entry["id"]]
        stamp = note["published"]
        offset = (date.fromisoformat(stamp) - date.fromisoformat(entry["day"])).days if stamp else None
        outcome = "unknown" if note["label"] == "unavailable" else "no"
        if note["label"] == "core":
            if not note["story"].strip():
                raise ValueError(f"У основного сюжета нужен код группы: {entry['id']}")
            outcome = "unknown" if offset is None else "yes" if min_offset <= offset <= max_offset else "no"
        trace = receipt(note, cache, entry["title"])
        title_only = any(signals(title) for title in entry["title_fields"])
        full = title_only or bool(trace["matches"])
        rows.append(entry | note | {"outcome": outcome, "date_offset": offset,
                    "current_match": bool(entry["current"]), "last_revision_match": bool(entry["current"] or entry["experimental"]),
                    "title_only_match": title_only,
                    "fulltext_match": full if trace["paragraphs"] else None,
                    "combined_match": (full or bool(entry["current"])) if trace["paragraphs"] else None,
                    "title_body_rules": trace.pop("matches")} | trace)

    thematic_groups = defaultdict(list)
    for row in rows:
        if row["outcome"] == "yes":
            thematic_groups[row["story"]].append(row)
    story_comparison = paired_positives([
        {"outcome": "yes", "current_match": any(row["current_match"] for row in group),
         "fulltext_match": any(row["fulltext_match"] for row in group)}
        for group in thematic_groups.values()
    ])
    strata = sample["strata"]
    if sum(value["selected"] for value in strata.values()) != len(rows):
        raise ValueError("Страты не сходятся с числом проверенных адресов")
    paired = compare(rows)
    original = compare([row for row in rows if row["read_method"] == "original"])
    summary = {"run_id": sample["run_id"], "collection": sample, "reviewed": len(rows),
               "primary_counts": dict(Counter(row["label"] for row in rows)), "reviewer_count": 1,
               "body_available": sum(bool(row["paragraphs"]) for row in rows),
               "core_out_of_window": sum(row["label"] == "core" and row["outcome"] == "no" for row in rows),
               "match_overlap": paired_positives(rows), "story_count": len(thematic_groups), "story_overlap": story_comparison,
               "by_country": {code: compare([row for row in rows if row["country"] == code])
                              for code in sorted({row["country"] for row in rows})},
               "by_grade": {grade: compare([row for row in rows if row["grade"] == grade])
                            for grade in ("marked", "near", "background")},
               "added": [example(row) for row in rows if row["outcome"] == "yes" and not row["current_match"]
                         and row["fulltext_match"]],
               "current_only": [example(row) for row in rows if row["outcome"] == "yes" and row["current_match"]
                                and not row["fulltext_match"]],
               "gained_by_body": [example(row) for row in rows if row["outcome"] == "yes" and not row["current_match"]
                                  and not row["title_only_match"] and row["fulltext_match"]],
               "results": paired, "original_results": original}
    summary["id"] = hashlib.sha256(json_bytes(summary)).hexdigest()[:16]
    board = [row | {"title_body_rules": " / ".join(f"{key}:{value}" for key, value in row["title_body_rules"].items())}
             for row in rows]
    return {FILE: json_bytes(summary), REVIEW: csv_bytes(board, FIELDS)}


def write(evidence, folder, cache):
    with TemporaryDirectory(dir=evidence.parent) as temp:
        staged = Path(temp) / evidence.name
        with ZipFile(evidence) as old:
            data = build(old, folder, cache)
            with ZipFile(staged, "w", ZIP_DEFLATED) as new:
                for entry in old.infolist():
                    if entry.filename not in data:
                        new.writestr(entry, old.read(entry))
                for name, body in data.items():
                    new.writestr(name, body)
        staged.replace(evidence)
