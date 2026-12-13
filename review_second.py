"""Compare separate blinded decisions for relevance or attributed stance."""

import argparse
import csv
import hashlib
import json
import unicodedata
from collections import Counter
from datetime import date
from pathlib import Path

LABELS = {"core", "context", "other", "unavailable"}
SPEAKERS = {"author", "editorial", "quoted", "institution"}
TARGETS = {"event", "person", "memory_practice", "heritage_object", "representation", "other"}
STANCES = {"affirming", "critical", "mixed", "descriptive"}
RELEVANCE = ("id", "title", "url", "label", "published", "reason")
STANCE = ("id", "title", "url", "label", "speaker_kind", "speaker", "target_kind", "target", "stance", "reason")
FORMS = {"coverage": RELEVANCE, "stance": STANCE}


def load_sheet(path, allowed, task):
    output = {}
    with path.open(encoding="utf-8-sig", newline="") as stream:
        for row in csv.DictReader(stream):
            identifier = row["id"].strip()
            label = row.get("label", "").strip()
            if not label and not row.get("reason", "").strip():
                continue
            if identifier not in allowed or identifier in output or label not in LABELS or not row["reason"].strip():
                raise ValueError(f"Недопустимое или повторное решение: {identifier}")
            if task == "coverage" and row.get("published"):
                date.fromisoformat(row["published"].strip())
            if task == "stance" and label != "unavailable":
                if (row["speaker_kind"] not in SPEAKERS or row["target_kind"] not in TARGETS or
                        row["stance"] not in STANCES or not row["speaker"].strip() or not row["target"].strip()):
                    raise ValueError(f"Не заполнены поля говорящего, объекта или позиции: {identifier}")
            output[identifier] = {k: (v or "").strip() for k, v in row.items() if isinstance(k, str)}
    return output


def normalized(value):
    return " ".join(unicodedata.normalize("NFKC", value).casefold().split())


def agreement(pairs):
    n = len(pairs)
    if not n:
        return {"n": 0, "agreement": None, "kappa": None, "cross_tab": []}
    old, new = (Counter(row[i] for row in pairs) for i in range(2))
    count = Counter(pairs)
    observed = sum(first == second for first, second in pairs) / n
    expected = sum(old[code] * new[code] for code in old.keys() | new.keys()) / n**2
    return {"n": n, "agreement": observed, "kappa": (observed - expected) / (1 - expected) if expected < 1 else None,
            "cross_tab": [{"first": a, "second": b, "n": total} for (a, b), total in sorted(count.items())]}


def compare(task, first, second, n):
    shared = first.keys() & second.keys()
    usable = [key for key in sorted(shared) if "unavailable" not in (first[key]["label"], second[key]["label"])]
    fields = ("label",) if task == "coverage" else ("speaker_kind", "target_kind", "stance")
    dimensions = {field: agreement([(first[key][field], second[key][field]) for key in usable]) for field in fields}
    exact_fields = ("published",) if task == "coverage" else ("speaker", "target")
    exact = {}
    for field in exact_fields:
        pairs = [(normalized(first[key].get(field, "")), normalized(second[key].get(field, ""))) for key in usable]
        comparable = [(a, b) for a, b in pairs if a and b]
        exact[field] = {"n": len(comparable), "exact_matches": sum(a == b for a, b in comparable)}
    meaningful = (*fields, *exact_fields)
    detail = dict.fromkeys(("label", *meaningful, "reason"))
    disputes = [{"id": key, "first": {field: first[key].get(field, "") for field in detail},
                 "second": {field: second[key].get(field, "") for field in detail}}
                for key in sorted(shared) if any(normalized(first[key].get(field, "")) !=
                                                 normalized(second[key].get(field, "")) for field in (*meaningful, "label"))]
    return {"task": task, "assigned": n, "first_decisions": len(first), "second_decisions": len(second),
            "paired_decisions": len(shared), "readable_by_both": len(usable), "dimensions": dimensions,
            "availability": agreement([(str(first[key]["label"] != "unavailable"),
                                        str(second[key]["label"] != "unavailable")) for key in shared]),
            "exact_label_or_date": exact, "disputes": disputes}


def write_rows(path, fields, rows):
    with path.open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=fields, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)


def adjudicate(task, assigned, first, second, result, template=None, decisions=None, resolved=None):
    if first.keys() != assigned.keys() or second.keys() != assigned.keys():
        raise ValueError("Для арбитража нужны две полные ведомости")
    disputes = {row["id"] for row in result["disputes"]}
    if template:
        write_rows(template, FORMS[task], [{name: assigned[key][name] for name in ("id", "title", "url")}
                                           for key in sorted(disputes)])
    if not decisions:
        return
    fixes = load_sheet(decisions, disputes, task)
    if fixes.keys() != disputes:
        raise ValueError("Зафиксируйте решение и основание по каждому расхождению")
    rows = []
    for key in sorted(assigned):
        agreed = first[key] | {"reason": f"1: {first[key]['reason']} | 2: {second[key]['reason']}"}
        selected = fixes.get(key, agreed)
        if task == "coverage" and selected["label"] == "core" and not selected.get("published"):
            raise ValueError(f"Для тематического текста нужна подтверждённая дата: {key}")
        source = {field: assigned[key][field] for field in ("id", "title", "url")}
        rows.append(selected | source | {"decision_source": "adjudicated" if key in fixes else "agreement"})
    write_rows(resolved, (*FORMS[task], "decision_source"), rows)
    result["adjudication"] = {"resolved": len(rows), "disputes_resolved": len(fixes)}


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--task", choices=("coverage", "stance"), required=True)
    for flag in ("sheet", "first", "second", "output"):
        cli.add_argument("--" + flag, type=Path, required=True)
    cli.add_argument("--adjudication-template", type=Path)
    cli.add_argument("--adjudicated", type=Path)
    cli.add_argument("--resolved", type=Path)
    args = cli.parse_args()
    if bool(args.adjudicated) != bool(args.resolved):
        cli.error("--adjudicated и --resolved передаются вместе")
    with args.sheet.open(encoding="utf-8-sig", newline="") as source:
        entries = list(csv.DictReader(source))
    assigned = {row["id"]: row for row in entries}
    if len(assigned) != len(entries) or "" in assigned:
        cli.error("Некорректные идентификаторы в выданной ведомости")
    first = load_sheet(args.first, assigned, args.task)
    second = load_sheet(args.second, assigned, args.task)
    result = compare(args.task, first, second, len(assigned))
    inputs = {"sheet": args.sheet, "first": args.first, "second": args.second}
    if args.adjudication_template or args.adjudicated:
        adjudicate(args.task, assigned, first, second, result, args.adjudication_template,
                   args.adjudicated, args.resolved)
    if args.adjudicated:
        inputs["adjudicated"] = args.adjudicated
    result["input_sha256"] = {name: hashlib.sha256(path.read_bytes()).hexdigest() for name, path in inputs.items()}
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
