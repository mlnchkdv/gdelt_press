"""Compute and freeze local semantic scores from manually delimited full text."""

import argparse
import csv
import hashlib
import json
from pathlib import Path
from zipfile import ZipFile

from exports import json_bytes
from fulltext_holdout_results import receipt
from fulltext_rules_results import REVIEW as PREV_REVIEW
from gdelt_http import utc_now, write_json
from research_audit import EVIDENCE, table
from semantic_control import (CALIBRATION, DATA, PREV_NOTES, PREV_SAMPLE, PREV_SUPPLEMENT,
                              PRIMARY, SAMPLE, register)
from semantic_memory import Encoder, selected_body, threshold_for_budget


SCORES = "semantic-control-scores.json"


def decisions(path):
    with path.open(encoding="utf-8-sig", newline="") as stream:
        return {row["id"]: row for row in csv.DictReader(stream)}


def units(folder, filenames):
    return {row["id"]: row for filename in filenames
            for row in json.loads((folder / filename).read_bytes())["sample"]}


def inputs(entries, notes, identifiers, cache):
    result, hashes = [], {}
    for identifier in sorted(identifiers):
        entry, note = entries[identifier], notes[identifier]
        trace = receipt(note, cache, entry["title"])
        if not trace["body_sha256"]:
            raise ValueError(f"Нет тела статьи {identifier}")
        result.append((identifier, entry["title"], selected_body(cache, note)))
        hashes[identifier] = trace["body_sha256"]
    return result, hashes


def calibrate(folder, cache, encoder):
    with ZipFile(folder / EVIDENCE) as archive:
        board = {row["id"]: row for row in table(archive, PREV_REVIEW) if row["outcome"] in {"yes", "no"}}
    old, hashes = inputs(units(folder, (PREV_SAMPLE, PREV_SUPPLEMENT)), decisions(folder / PREV_NOTES), board.keys(), cache)
    if any(row["body_sha256"] != hashes[key] for key, row in board.items()):
        raise ValueError("Кэш калибровки расходится с предыдущим выпуском")
    budget = sum(row["new_union_match"] == "True" for row in board.values())
    values = encoder.score(old)
    threshold = threshold_for_budget(values, budget)
    return {"size": len(board), "rule_yield": budget, "threshold": threshold, "model": encoder.provenance,
            "scores": values, "body_hashes": hashes, "rule": "frozen by yield, without relevance labels"}


def evaluate(folder, cache, encoder):
    previous = json.loads((folder / CALIBRATION).read_bytes())
    if previous["model"] != encoder.provenance:
        raise ValueError("Модель калибровки отличается от модели контрольной выборки")
    entries, notes = units(folder, (SAMPLE,)), decisions(folder / PRIMARY)
    items = {key for key, note in notes.items() if note["label"] not in {"unavailable", "prior_story"}}
    if entries.keys() != notes.keys():
        raise ValueError("Для каждого URL нужно отдельное решение")
    material, hashes = inputs(entries, notes, items, cache)
    return {"model": encoder.provenance, "scores": encoder.score(material), "body_hashes": hashes,
            "calibration_sha256": hashlib.sha256((folder / CALIBRATION).read_bytes()).hexdigest()}


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("mode", choices=("calibrate", "evaluate"))
    cli.add_argument("--data", type=Path, default=DATA)
    cli.add_argument("--model", type=Path, required=True)
    cli.add_argument("--cache", type=Path, required=True)
    args = cli.parse_args()
    plan = register(args.data)
    target = args.data / (CALIBRATION if args.mode == "calibrate" else SCORES)
    if target.exists():
        raise FileExistsError(target)
    encoder = Encoder(args.model)
    result = (calibrate if args.mode == "calibrate" else evaluate)(args.data, args.cache, encoder)
    write_json(target, result | {"plan_sha256": hashlib.sha256(json_bytes(plan)).hexdigest(), "utc": utc_now()})
    print(f"{args.mode}: {len(result['scores'])} URL, {target}", flush=True)
