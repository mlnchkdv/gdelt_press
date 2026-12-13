"""Assemble the selection, source and period checks into a versioned release."""

import argparse
import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZIP_DEFLATED, ZipFile

from exports import csv_bytes, json_bytes
from research_audit import EVIDENCE

FILE = "research-validation.json"
SAMPLE = "selection-probability-review.csv"
BLIND = "selection-probability-blind.csv"
STABILITY = "source-stability.csv"
EVENTS = "anniversary-windows.csv"
CONTROLS = "publisher-controls.csv"
FILES = (FILE, SAMPLE, BLIND, STABILITY, EVENTS, CONTROLS)


def build(quality, stability, comparison, controls):
    if quality["run_id"] != stability["run_id"]:
        raise ValueError("Оценка отбора и устойчивость относятся к разным исследованиям")
    if sum(v["population"] for v in quality["strata"].values()) != stability["country"][0]["with_all"]["baseline"]:
        raise ValueError("Знаменатель слоя СНГ не согласуется с вероятностной проверкой")
    result = {"run_id": quality["run_id"], "quality": quality, "stability": stability,
              "comparison": comparison, "controls": controls}
    result["validation_id"] = hashlib.sha256(json_bytes(result)).hexdigest()[:16]
    return result


def write(evidence, result):
    quality = result["quality"]
    checks = result["stability"]
    compared = result["comparison"]
    cases = result["controls"]
    sample_columns = ("id", "url", "read_url", "title", "country", "publisher", "day", "published", "stratum",
                      "catalog", "focused", "revision", "probability", "weight", "label", "outcome", "review_origin", "reason")
    blind_columns = ("id", "title", "url", "label", "published", "reason")
    blind = [{"id": a["id"], "title": a["title"], "url": a["read_url"]} for a in sorted(quality["rows"], key=lambda v: v["id"])]
    source_columns = ("region", "scenario", "start", "end_exclusive", "excluded", "baseline",
                      "matched_urls", "stories", "per_10000_urls", "tone_n", "tone_url", "tone_story")
    source = [r | {"scenario": "week"} for r in checks["week"]]
    for r in checks["country"]:
        for scenario in ("with_all", "without_leader"):
            source.append(r[scenario] | {"region": r["region"], "scenario": scenario})
    event_columns = ("event", "year", "scope", "offsets", "pairs", "baseline_urls", "local_baseline", "matched_urls", "local_hits")
    periods = [r | {"scope": key, "offsets": ",".join(map(str, r["offsets"]))}
               for key in ("daily", "comparison") for r in compared[key]]
    files = {FILE: json_bytes(result), SAMPLE: csv_bytes(quality["rows"], sample_columns),
             BLIND: csv_bytes(blind, blind_columns), STABILITY: csv_bytes(source, source_columns),
             EVENTS: csv_bytes(periods, event_columns), CONTROLS: csv_bytes(
                 [row | {"matched_archives": ", ".join(row["matched_archives"])} for row in cases["rows"]],
                 ("outlet", "published", "label", "url", "matched_archives", "reason"))}
    with TemporaryDirectory(dir=evidence.parent) as temp:
        staged = Path(temp) / evidence.name
        with ZipFile(evidence) as previous, ZipFile(staged, "w", ZIP_DEFLATED) as out:
            for name in previous.namelist():
                if name not in files:
                    out.writestr(name, previous.read(name))
            for name, body in files.items():
                out.writestr(name, body)
        staged.replace(evidence)


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--data", type=Path, default=Path("data/extended"))
    for option in ("quality", "stability", "comparison", "controls"):
        cli.add_argument("--" + option, type=Path, required=True)
    cli.add_argument("--evidence", type=Path)
    cli.add_argument("--result", type=Path)
    args = cli.parse_args()
    result = build(*(json.loads(getattr(args, key).read_bytes())
                     for key in ("quality", "stability", "comparison", "controls")))
    if args.result:
        args.result.write_bytes(json_bytes(result))
    else:
        write(args.evidence or args.data / EVIDENCE, result)
