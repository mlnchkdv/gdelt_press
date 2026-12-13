"""Verify and package the paired GKG metadata and publisher full-text comparison."""

import argparse
import csv
import hashlib
import json
from collections import Counter
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZIP_DEFLATED, ZipFile

from exports import csv_bytes, json_bytes
from fulltext_memory_rules import signals
from research import normalize_url
from review_second import LABELS


FILE = "fulltext-holdout-validation.json"
REVIEW = "fulltext-holdout-review.csv"
FILES = (FILE, REVIEW)
ROUTES = {"current": "Рабочий словарь GKG", "last_revision": "Последняя опытная версия",
          "title_only": "Новые правила по заголовку", "fulltext": "Новые правила по полному тексту",
          "combined": "Рабочий словарь и полный текст"}
FIELDS = ("id", "week", "country", "language", "host", "title", "url", "read_url", "read_method", "published",
          "label", "outcome", "reason", "stratum", "selection_probability", "current_match", "last_revision_match",
          "title_only_match", "fulltext_match", "combined_match", "title_body_rules", "body_sha256", "paragraphs",
          "checked_utc", "http_status")


def receipt(row, cache, reference_title):
    saved = cache / f"{row['id']}.json"
    payload = json.loads(saved.read_bytes()) if saved.is_file() else {}
    trace = {"checked_utc": payload.get("checked_utc"), "http_status": payload.get("http_status"),
             "paragraphs": 0, "body_sha256": None, "matches": {}}
    if row["label"] == "unavailable":
        return trace
    valid_urls = {normalize_url(payload.get(field, "")) for field in ("requested_url", "final_url") if payload.get(field)}
    if not payload.get("candidates") or normalize_url(row["read_url"]) not in valid_urls:
        raise ValueError(f"Нет сохранённого полного текста для {row['id']}")
    candidate, = (entry for entry in payload["candidates"] if entry["selector"] == row["selector"])
    first, last = int(row["first"]), int(row["last"])
    if not 1 <= first <= last <= len(candidate["paragraphs"]):
        raise ValueError(f"Проверьте границы текста {row['id']}")
    paragraphs = candidate["paragraphs"][first-1:last]
    return trace | {"paragraphs": len(paragraphs), "body_sha256": hashlib.sha256(json_bytes(paragraphs)).hexdigest(),
                    "matches": signals(reference_title, paragraphs)}


def compare(rows):
    usable = [row for row in rows if row["outcome"] != "unknown"]
    positive = sum(row["outcome"] == "yes" for row in usable)
    stats = {}
    for route in ROUTES:
        results = Counter(row["outcome"] for row in usable if row[f"{route}_match"])
        found, other = results["yes"], results["no"]
        stats[route] = {"retrieved": found + other, "true_positive": found, "false_positive": other,
                        "missed_known": positive - found,
                        "precision_reviewed": found / (found + other) if found + other else None,
                        "recall_reviewed": found / positive if positive else None}
    return {"paired_readable": len(usable), "confirmed": positive, "routes": stats}


def build(archive, folder, cache):
    from fulltext_holdout import DEVELOPMENT, LOG, PRIMARY, SAMPLE, register

    sample = json.loads((folder / SAMPLE).read_bytes())
    plan = register(folder)
    prior = {row["id"]: row for row in csv.DictReader(
        archive.read("dictionary-revision-review.csv").decode("utf-8-sig").splitlines())}
    development = json.loads((folder / "fulltext-holdout-development.json").read_bytes())
    if (sample["plan"] != plan or len(sample["paired_days"]) != len(plan["slots"])
            or sample["archive_log"] != json.loads((folder / LOG).read_bytes())["files"]
            or sample["run_id"] != json.loads(archive.read("statistics.json"))["run_id"]):
        raise ValueError("Для выпуска нужны все контрольные окна и исходный протокол")
    if DEVELOPMENT.keys() != development.keys() or any(
        development[id]["expected"] != rule or
        development[id]["fulltext_match"] not in {"title", "body"} or
        normalize_url(development[id]["read_url"]) != normalize_url(prior[id]["read_url"])
        for id, (rule, _) in DEVELOPMENT.items()
    ):
        raise ValueError("Проверка трёх учебных примеров отсутствует или не совпадает с источниками")
    with (folder / PRIMARY).open(encoding="utf-8-sig", newline="") as stream:
        decisions = list(csv.DictReader(stream))
    reviewed = {row["id"]: row for row in decisions}
    selected = sample.pop("sample")
    if (len(reviewed) != len(decisions) or reviewed.keys() != {row["id"] for row in selected}
            or any(None in row or row["label"] not in LABELS or not (row["reason"] or "").strip() for row in decisions)
            or DEVELOPMENT.keys() & reviewed.keys()):
        raise ValueError("Ведомость должна содержать одно решение по каждому новому URL")

    periods = {row["id"]: row for row in plan["periods"]}
    rows = []
    for entry in selected:
        note = reviewed[entry["id"]]
        period = periods[entry["week"]]
        stamp = note["published"]
        if stamp:
            date.fromisoformat(stamp)
        outcome = "unknown" if note["label"] == "unavailable" else "no"
        if note["label"] == "core":
            outcome = "unknown" if not stamp else "yes" if period["start"] <= stamp <= period["end"] else "no"
        title = entry["title"]
        trace = receipt(note, cache, title)
        title_match = any(signals(title_field) for title_field in entry["title_fields"])
        full = title_match or bool(trace["matches"])
        rows.append(entry | note | {"outcome": outcome, "current_match": bool(entry["current"]),
                    "last_revision_match": bool(entry["current"] or entry["experimental"]),
                    "title_only_match": title_match,
                    "fulltext_match": full if trace["paragraphs"] else None,
                    "combined_match": (full or bool(entry["current"])) if trace["paragraphs"] else None,
                    "title_body_rules": trace.pop("matches")} | trace)

    paired = compare(rows)
    summary = {"run_id": sample["run_id"], "collection": sample, "reviewed": len(rows),
               "primary_counts": dict(Counter(row["label"] for row in rows)),
               "body_available": sum(bool(row["paragraphs"]) for row in rows), "reviewer_count": 1,
               "baseline_hits_all": sum(row["current_match"] for row in rows),
               "results": paired, "by_week": {week: compare([row for row in rows if row["week"] == week])
                                              for week in periods},
               "added": [example(row) for row in rows if row["outcome"] == "yes" and not row["current_match"]
                         and row["fulltext_match"]],
               "body_only": [example(row) for row in rows if row["outcome"] == "yes" and row["fulltext_match"]
                             and not row["title_only_match"]],
               "still_missed": [example(row) for row in rows if row["outcome"] == "yes" and not row["combined_match"]],
               "false_fulltext": [example(row) for row in rows if row["outcome"] == "no" and row["fulltext_match"]],
               "development": [example(prior[id]) | development[id] | {"rule": rule, "cause": cause}
                               for id, (rule, cause) in DEVELOPMENT.items()]}
    summary["id"] = hashlib.sha256(json_bytes(summary)).hexdigest()[:16]
    board = [row | {"title_body_rules": " / ".join(f"{key}:{value}" for key, value in row["title_body_rules"].items())}
             for row in rows]
    return {FILE: json_bytes(summary), REVIEW: csv_bytes(board, FIELDS)}


def example(row):
    return {key: row.get(key) for key in ("id", "title", "country", "read_url", "published", "reason")}


def write(evidence, folder, cache):
    with TemporaryDirectory(dir=evidence.parent) as temp:
        staged = Path(temp) / evidence.name
        with ZipFile(evidence) as old:
            data = build(old, folder, cache)
            with ZipFile(staged, "w", ZIP_DEFLATED) as new:
                for entry in old.infolist():
                    if entry.filename not in data:
                        new.writestr(entry, old.read(entry))
                for filename, body in data.items():
                    new.writestr(filename, body)
        staged.replace(evidence)


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--evidence", type=Path, required=True)
    cli.add_argument("--data", type=Path, required=True)
    cli.add_argument("--cache", type=Path, required=True)
    cli.add_argument("--out", type=Path, required=True)
    args = cli.parse_args()
    with ZipFile(args.evidence) as archive:
        results = build(archive, args.data, args.cache)
    args.out.mkdir(parents=True, exist_ok=True)
    for name, body in results.items():
        (args.out / name).write_bytes(body)
