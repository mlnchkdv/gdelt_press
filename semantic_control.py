"""Freeze a paired semantic control distinct from all earlier annotated URLs."""

import argparse
import csv
import hashlib
import json
import re
from pathlib import Path

from exports import csv_bytes, json_bytes
from fulltext_rules_supplement import FILE as PREV_SUPPLEMENT, SIGNAL
from fulltext_rules_validation import DATA, PRIMARY as PREV_NOTES, SAMPLE as PREV_SAMPLE
from fulltext_rules_validation import draw, make_frame, register as previous, registration, title_key, url_id
from gdelt_http import utc_now, write_json
from research_followup import ROOT, digest
from review_second import RELEVANCE
from semantic_memory import MODEL, NEGATIVE, POSITIVE, REVISION


PLAN = "semantic-control-plan.json"
SAMPLE = "semantic-control-sample.json"
BLIND = "semantic-control-blind.csv"
PRIMARY = "semantic-control-primary.csv"
CALIBRATION = "semantic-control-calibration.json"
SEED = "cis-historical-memory-semantic-control-2026"
EXTRA_SCREEN = (
    r"\b(?:помин\w*|партизан\w*|древн\w*|народн\w* искусств\w*|прошл\w* страны|семейн\w* традици\w*|"
    r"ветеран\w*|поколен\w*|документальн\w* фильм\w*|возрожден\w*|"
    r"ancient\w*|folk(?:lore)?|heritage site|generation\w*|tradition\w*|ancestral|"
    r"arheolog\w*|meșteșug\w*|tradiți\w*|ctitor\w*|colecți\w*|"
    r"qədim\w*|abidə\w*|xatirə\w*|folklor\w*|"
    r"պատմությ\w*|հինավուրց\w*|հուշ\w*|բանահյուս\w*|սերունդ\w*|"
    r"дәстүр\w*|ежелгі\w*|ардагер\w*|поколени\w*|мероси?\w*|miras\w*|gadymy\w*|asyr\w*)\b"
)


def rank(value):
    return hashlib.sha256(f"{SEED}/{value}".encode()).hexdigest()


def register(folder):
    parent = previous(folder)
    data = [json.loads((folder / f).read_bytes()) for f in (PREV_SAMPLE, PREV_SUPPLEMENT)]
    with (folder / PREV_NOTES).open(encoding="utf-8-sig", newline="") as stream:
        notes = list(csv.DictReader(stream))
    rows = [row for item in data for row in item["sample"]]
    ids = set(parent["frozen_exclusions"])
    ids.update(row["id"] for row in rows)
    ids.update(url_id(row["read_url"]) for row in notes if row["read_url"])
    titles = set(parent["frozen_headings"])
    titles.update(title_key(title) for row in rows for title in row["title_fields"] if len(title_key(title)) >= 25)
    plan = {"run_id": parent["run_id"], "seed": SEED, "archives": parent["archives"], "gkg_requests": 0,
            "frozen_exclusions": sorted(ids), "frozen_headings": sorted(titles),
            "max_per_cell": {"marked": 8, "near": 2, "background": 2}, "max_per_publisher_cell": 2,
            "publication_date_offsets": parent["publication_date_offsets"],
            "headline_signals": [*parent["headline_signals"], SIGNAL, EXTRA_SCREEN],
            "near_headline_signal": parent["near_headline_signal"], "model": MODEL, "revision": REVISION,
            "queries": POSITIVE, "contrast_queries": NEGATIVE,
            "threshold": "Midpoint at current-union yield on the most recent prior comparable control. Break matched-budget ties by URL ID.",
            "method": "Best passage margin: highest thematic cosine minus highest contrast cosine in each passage.",
            "code_sha256": {name: digest(ROOT / name) for name in ("semantic_control.py", "semantic_memory.py",
                                                                  "fulltext_memory_rules.py", "fulltext_memory_v2.py")},
            "calibration_sha256": {name: digest(folder / name) for name in (PREV_SAMPLE, PREV_SUPPLEMENT, PREV_NOTES)}}
    path = folder / PLAN
    if path.exists():
        old = json.loads(path.read_bytes())
        if {key: value for key, value in old.items() if key != "registered_utc"} != plan:
            raise ValueError("Зафиксированные план или код проверки изменились")
        return old
    plan["registered_utc"] = utc_now()
    write_json(path, plan)
    return plan


def select(units, plan):
    # The existing stratified sampler orders keys with its own seed. Add a fixed
    # deterministic rank to each key to give this holdout an independent order.
    excluded = set(plan["frozen_exclusions"])
    indexed = {key: row | {"id": key, "original_id": row["id"]}
               for key, row in ((rank(f"draw/{identifier}"), row) for identifier, row in units.items()
                                if identifier not in excluded)}
    outcome = draw(indexed, plan)
    outcome["sample"] = [row | {"id": row.pop("original_id")} for row in outcome["sample"]]
    return outcome


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--data", type=Path, default=DATA)
    cli.add_argument("--cached-frame", type=Path)
    cli.add_argument("--draw", action="store_true")
    args = cli.parse_args()
    plan = register(args.data)
    if args.draw:
        if args.cached_frame:
            cached = json.loads(args.cached_frame.read_bytes())
            if cached["archives"] != plan["archives"]:
                raise ValueError("Рамка относится к другому набору архивов")
            units = cached["units"]
        else:
            units, _ = make_frame(args.data, registration(args.data))
        sample = select(units, plan)
        write_json(args.data / SAMPLE, sample)
        ordered = sorted(sample["sample"], key=lambda a: rank(f"review/{a['id']}"))
        (args.data / BLIND).write_bytes(csv_bytes(ordered, RELEVANCE))
        print(f"Архивы: {len(plan['archives'])}; рамка: {sample['population']}; отобрано: {len(ordered)}", flush=True)
