"""Preregister and draw a new blind sample from the daily GKG collection."""

import argparse
import hashlib
from collections import Counter
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zipfile import ZipFile

from daily_gkg import archive_plan, read_json
from gdelt_http import utc_now, write_json
from multiweek import COUNTRIES, EVIDENCE, draw
from research_followup import DATA, DICTIONARY, REFERENCE, ROOT, digest, read_member
from review_second import RELEVANCE, write_rows
from study_addendum import evaluate, primary_reading


PLAN = ROOT / "protocol" / "prospective-gkg.json"
WEEKS = ("2026-12-21", "2027-01-04")


def text_digest(path):
    return hashlib.sha256(path.read_bytes().replace(b"\r\n", b"\n")).hexdigest()


def registration(folder):
    periods, slots = [], []
    for monday in WEEKS:
        week = date.fromisoformat(monday)
        periods.append({"id": monday, "start": monday, "end": str(week + timedelta(days=6))})
        for offset in range(7):
            day = week + timedelta(days=offset)
            names = [row["filename"] for row in archive_plan(day)
                     if row["stratum_utc"] == offset % 4 and row["draw"] == 1]
            if len(names) != 2:
                raise ValueError(f"Нужны два файла контрольного окна: {day}")
            slots.append({"week": monday, "day": day.isoformat(), "files": names})
    with ZipFile(folder / EVIDENCE) as archive:
        key = read_member(archive, "statistics.json")["run_id"]
    rules = {name: text_digest(ROOT / name) for name in DICTIONARY}
    rules.update({f"reference/{name}": text_digest(folder / "reference" / name) for name in REFERENCE})
    return {"run_id": key, "rule_hashes": rules, "evidence_sha256": digest(folder / EVIDENCE),
            "design_hashes": {name: text_digest(ROOT / name) for name in
                ("prospective_gkg.py", "multiweek.py", "holdout_review.py", "selection_quality.py", "study_addendum.py")},
            "periods": periods, "slots": slots, "countries": sorted(COUNTRIES),
            "review": "Все найденные правилами, до двух близких и до одного прочего URL в каждой страте.",
            "strata": ["week", "country", "language_group", "retrieval_group"]}


def prepare(folder, state, archives, output, labels):
    plan = read_json(PLAN, {})
    expected = registration(folder)
    if {key: value for key, value in plan.items() if key != "registered_utc"} != expected:
        raise ValueError("Зафиксированный план или входные данные изменились.")
    today = datetime.now(timezone.utc).date()
    if today <= date.fromisoformat(plan["periods"][-1]["end"]):
        raise ValueError("Обе контрольные недели должны завершиться до отбора.")
    ledger = read_json(state / "ledger.json", {})["days"]
    files = {}
    for slot in plan["slots"]:
        records = ledger.get(slot["day"], {}).get("files", {})
        for name in slot["files"]:
            entry = records.get(name)
            if not entry or entry.get("status") != "ok" or not (archives / name).is_file():
                raise ValueError(f"Нет подтверждённого архива для контрольного окна: {name}")
            files[name] = {"directory": str(archives.resolve()), "sha256": entry["sha256"]}
    data = draw(folder, plan | {"files": files})
    if data["verified_archives"] != len(files):
        raise ValueError("Не подтверждены все файлы контрольных окон.")
    # Keep workstation paths and any old collection log out of the analytic export.
    data["plan"] = plan | {"archive_sha256": {name: entry["sha256"] for name, entry in files.items()}}
    data.pop("archive_log")
    data["sample_publishers"] = dict(Counter(row["host"] for row in data["sample"]))
    output.mkdir(parents=True, exist_ok=True)
    write_rows(output / "blind.csv", RELEVANCE, sorted(data["sample"], key=lambda row: row["id"]))
    if labels:
        decisions = primary_reading(labels, data["sample"])
        data["label_sha256"] = digest(labels)
        data["validation"] = evaluate(data["sample"], decisions, data)
        if data["validation"] is not None:
            data["countries"] = {}
            for code in plan["countries"]:
                subset = [row for row in data["sample"] if row["country"] == code]
                sample_ids = {row["id"] for row in subset}
                data["countries"][code] = evaluate(subset, [row for row in decisions if row["id"] in sample_ids], data)
    write_json(output / "control.json", data)


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--data", type=Path, default=DATA)
    cli.add_argument("--register", action="store_true")
    for flag in ("state", "archives", "output", "labels"):
        cli.add_argument("--" + flag, type=Path)
    args = cli.parse_args()
    if args.register:
        if PLAN.exists() or datetime.now(timezone.utc).date() >= date.fromisoformat(WEEKS[0]):
            cli.error("План можно зафиксировать один раз и до первого контрольного окна.")
        write_json(PLAN, registration(args.data) | {"registered_utc": utc_now()})
    elif args.state and args.archives and args.output:
        prepare(args.data, args.state, args.archives, args.output, args.labels)
    else:
        cli.error("Укажите --state, --archives и --output либо --register.")
