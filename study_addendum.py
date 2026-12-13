"""Package the new period checks, publisher panel and blinded forms."""

import csv
import hashlib
import io
import json
from collections import Counter
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

from exports import csv_bytes, json_bytes
from reproduce_table import FIELDS as TABLE_FIELDS, TABLE, reproduce
from review_second import LABELS, RELEVANCE, STANCE
from selection_quality import ratio, score_group

FILE = "research-addendum.json"
MULTIWEEK = "multiweek-frame.csv"
PANEL = "publisher-panel.csv"
PACKET = "independent-review-round2.zip"
REPRODUCE = "reproduce-table.zip"
FILES = (FILE, MULTIWEEK, PANEL, PACKET, TABLE, REPRODUCE)
PRIMARY = "multiweek-primary-review.csv"
LABELS_PERIODS = {"control-september": "Контрольная неделя сентября",
                 "control-october": "Контрольная неделя октября",
                 "republic-day-kazakhstan": "Неделя Дня Республики Казахстана"}


def small_zip(files):
    buffer = io.BytesIO()
    with ZipFile(buffer, "w", ZIP_DEFLATED) as archive:
        for name, body in sorted(files.items()):
            archive.writestr(ZipInfo(name), body, ZIP_DEFLATED)
    return buffer.getvalue()


def primary_reading(path, sample):
    if not path.is_file():
        return []
    with path.open(encoding="utf-8-sig", newline="") as stream:
        decisions = list(csv.DictReader(stream))
    allowed = {row["id"]: row for row in sample}
    seen = set()
    for row in decisions:
        identifier = row["id"]
        if identifier in seen or identifier not in allowed or row["label"] not in LABELS or not row["reason"].strip():
            raise ValueError(f"Недопустимое первичное решение: {identifier}")
        if row["published"]:
            date.fromisoformat(row["published"])
        seen.add(identifier)
        row["retrieval_group"] = allowed[identifier]["retrieval_group"]
        row["week"] = allowed[identifier]["week"]
    return decisions


def evaluate(sample, primary, protocol):
    if not sample or len(primary) != len(sample):
        return None
    expected_weeks = {period["id"]: period for period in protocol["plan"]["periods"]}
    reviewed = {row["id"]: row for row in primary}
    annotated = []
    for row in sample:
        note = reviewed[row["id"]]
        period = expected_weeks[row["week"]]
        published = note["published"]
        outcome = "unknown" if note["label"] == "unavailable" else "no"
        if note["label"] == "core":
            outcome = "unknown" if not published else "yes" if period["start"] <= published <= period["end"] else "no"
        annotated.append(row | {"outcome": outcome})
    strata = protocol["strata"]
    draws = sum(item["population"] > item["selected"] for item in strata.values())
    alpha = .05 / max(1, 2 * draws)
    result = {}
    for week in ("all", *expected_weeks):
        selected = [row for row in annotated if week == "all" or row["week"] == week]
        found = score_group([row for row in selected if row["retrieval_group"] == "retrieved"], strata, alpha)
        outside = score_group([row for row in selected if row["retrieval_group"] != "retrieved"], strata, alpha)
        result[week] = {"found": found, "outside": outside,
                        "precision_range": [ratio(found[key], found["population"]) for key in ("core_known", "core_possible")],
                        "recall_95": [ratio(found["bound_low"], found["bound_low"] + outside["bound_high"]),
                                      ratio(found["bound_high"], found["bound_high"] + outside["bound_low"])]}
    return result


def write(evidence, folder, root):
    multiweek = json.loads((folder / "multiweek-sample.json").read_bytes())
    panel = json.loads((folder / "publisher-panel-result.json").read_bytes())
    with ZipFile(evidence) as archive:
        key, reproduction = reproduce(archive)
        stance = json.loads(archive.read("research-audit.json"))["stance"]
        titles = {row["id"]: row["title"] for row in csv.DictReader(
            io.StringIO(archive.read("articles.csv").decode("utf-8-sig"), newline=""))}
    if key != multiweek["run_id"] or key != panel["run_id"]:
        raise ValueError("Компоненты нового контроля относятся к разным исследованиям")
    sample = multiweek.pop("sample")
    primary = primary_reading(folder / PRIMARY, sample)
    periods = {row["id"]: row for row in multiweek["plan"]["periods"]}
    confirmed = [row for row in primary if row["label"] == "core" and row["published"] and
                 periods[row["week"]]["start"] <= row["published"] <= periods[row["week"]]["end"]]
    coding = [{"id": row["id"], "title": titles.get(row["id"]) or row["label"], "url": row["read_url"]}
              for row in stance if row.get("read_url")]
    handoff = small_zip({
        "multiweek-blind.csv": csv_bytes(sorted(sample, key=lambda a: a["id"]), RELEVANCE),
        "stance-blind.csv": csv_bytes(sorted(coding, key=lambda a: a["id"]), STANCE),
        "review-round2.txt": (root / "public/review-round2.txt").read_bytes(),
        "review_second.py": (root / "review_second.py").read_bytes(),
    })
    # Keep search strata accessible for reproducibility. The reviewer packet omits them.
    frame = [row | {"rules": " / ".join(row["rules"])} for row in sample]
    addendum = {"run_id": key, "multiweek": multiweek, "panel": panel, "stance_assigned": len(coding),
                "reproduced_table_rows": len(reproduction), "primary_reading": primary,
                "primary_counts": dict(Counter(row["label"] for row in primary)),
                "primary_core_in_period": len(confirmed),
                "primary_core_stories": len({row["story"] for row in confirmed}),
                "primary_core_outside": sum(row["retrieval_group"] != "retrieved" for row in confirmed),
                "initial_estimates": evaluate(sample, primary, multiweek)}
    addendum["addendum_id"] = hashlib.sha256(json_bytes(addendum)).hexdigest()[:16]
    data = {
        FILE: json_bytes(addendum),
        MULTIWEEK: csv_bytes(frame, ("id", "url", "title", "country", "host", "day", "week", "language",
                                    "language_group", "retrieval_group", "stratum", "selection_probability",
                                    "weight", "rules")),
        PANEL: csv_bytes([row | {"observed_archives": " ".join(hit["file"] for hit in row["observations"])}
                         for row in panel["rows"]],
                        ("country", "outlet", "language", "published", "label", "title", "url", "reason",
                         "visibility", "observed_archives")),
        PACKET: handoff,
        TABLE: csv_bytes(reproduction, TABLE_FIELDS),
        REPRODUCE: small_zip({
            "reproduce_table.py": (root / "reproduce_table.py").read_bytes(),
            "README.txt": (
                "Пересчёт итоговой таблицы СНГ без России. Нужен Python 3.11 или новее.\n"
                "Укажите пути к файлам того же выпуска. Работа полностью локальная.\n\n"
                "python reproduce_table.py --evidence GDELT_Extended_Evidence.zip --manifest release.json\n"
                "Команда сверяет хеш ZIP, затем числители, знаменатели и V2Tone по десяти строкам.\n"
            ).encode("utf-8"),
        }),
    }
    with TemporaryDirectory(dir=evidence.parent) as temp:
        staged = Path(temp) / evidence.name
        with ZipFile(evidence) as old, ZipFile(staged, "w", ZIP_DEFLATED) as new:
            for entry in old.infolist():
                if entry.filename not in data:
                    new.writestr(entry, old.read(entry))
            for filename, body in data.items():
                new.writestr(filename, body)
        staged.replace(evidence)
