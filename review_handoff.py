"""Validate the published blinded packet and record the return of independent decisions."""

import argparse
import csv
import hashlib
import io
from pathlib import Path
from zipfile import ZipFile

from gdelt_http import write_json
from review_second import FORMS, load_sheet


TASKS = {"coverage": ("multiweek-blind.csv", 54), "stance": ("stance-blind.csv", 20)}


def rows(data, task):
    reader = csv.DictReader(io.StringIO(data.decode("utf-8-sig"), newline=""))
    if tuple(reader.fieldnames or ()) != FORMS[task]:
        raise ValueError(f"Неверные поля ведомости {task}")
    entries = {}
    for row in reader:
        if None in row or None in row.values() or not row["id"] or row["id"] in entries:
            raise ValueError(f"Неполная или повторная строка: {row.get('id')}")
        entries[row["id"]] = row
    return entries


def verify_packet(package, returned):
    from_packet = package.name != "independent-review-round2.zip"
    with ZipFile(package) as archive:
        packet = archive.read("downloads/independent-review-round2.zip") if from_packet else package.read_bytes()
    status = {}
    with ZipFile(io.BytesIO(packet)) as archive:
        for task, (name, required) in TASKS.items():
            assignment = rows(archive.read(name), task)
            if len(assignment) != required or any(any(r[field] for field in FORMS[task][3:]) for r in assignment.values()):
                raise ValueError(f"Пакет должен содержать {required} слепых заданий для {task}")
            intake = returned.get(task)
            accepted = 0
            checksum = None
            if intake:
                data = intake.read_bytes()
                submitted = rows(data, task)
                for code, entry in submitted.items():
                    if code not in assignment or any(entry[key] != assignment[code][key] for key in FORMS[task][:3]):
                        raise ValueError(f"ID, заголовок или URL изменён: {code}")
                decisions = load_sheet(intake, assignment, task)
                accepted = len(decisions)
                checksum = hashlib.sha256(data).hexdigest()
            status[task] = {"assigned": required, "decisions": accepted, "submission_sha256": checksum,
                            "complete": accepted == required}
    return {"packet_sha256": hashlib.sha256(packet).hexdigest(), "tasks": status,
            "ready_for_agreement": all(task["complete"] for task in status.values())}


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--package", type=Path, default=Path("dist/GDELT_Cloudflare_Pages.zip"))
    cli.add_argument("--coverage", type=Path)
    cli.add_argument("--stance", type=Path)
    cli.add_argument("--output", type=Path, required=True)
    args = cli.parse_args()
    result = verify_packet(args.package, {"coverage": args.coverage, "stance": args.stance})
    write_json(args.output, result)
    for task, counts in result["tasks"].items():
        print(f"{task}: {counts['decisions']}/{counts['assigned']}")
    if (args.coverage or args.stance) and not result["ready_for_agreement"]:
        raise SystemExit("Обе ведомости нужны для завершения независимой проверки.")
