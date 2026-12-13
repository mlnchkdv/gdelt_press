"""Pair semantic scores and current rules on the blind-read control corpus."""

import csv
import hashlib
import json
import math
from collections import Counter, defaultdict
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZIP_DEFLATED, ZipFile

from exports import csv_bytes, json_bytes
from fulltext_holdout_results import FIELDS as PRIOR_FIELDS, example, receipt
from fulltext_memory_rules import signals
from fulltext_rules_results import FILE as PREVIOUS, REVIEW as PREVIOUS_REVIEW, fulltext_matches
from research_audit import table
from review_second import LABELS
from semantic_memory import MODEL, REVISION, fixed_budget, threshold_for_budget


FILE = "semantic-control-validation.json"
REVIEW = "semantic-control-review.csv"
MISSES = "semantic-control-misses.csv"
FILES = (FILE, REVIEW, MISSES)
ROUTES = {"rules": "Текущий словарь и правила", "semantic_budget": "Семантический поиск при равной выдаче",
          "semantic_fixed": "Семантический поиск с фиксированным порогом",
          "union": "Правила и семантический поиск с фиксированным порогом"}
FIELDS = (*PRIOR_FIELDS, "day", "publisher", "grade", "story", "rules", "semantic_budget", "semantic_fixed",
          "union", "margin", "cosine", "query", "contrast", "location", "passages", "rank", "strict_outcome")
DIAGNOSIS = {
    "36a7b29dc17e71fb2f5307ae": ("Цифровая карта памятников",
                                 "Заголовок сообщает об отборе приложения на конкурс. Сохранение памятников раскрыто через оцифровку и публичную карту внутри текста."),
    "4864374756d0a9f6ed4e25bf": ("Защита наследия Арцаха",
                                 "Память выражена через охрану памятников и спор о трактовке их происхождения. Формулы церемоний, выставок и признания ЮНЕСКО здесь отсутствуют."),
    "fc7af7769ecfef6903486907": ("Выставка «Promise» в Лос-Анджелесе",
                                 "Памятные объекты названы конкретными местами и материалами. Смысл формируется через связь камней из храмов с преемственностью диаспоры."),
    "7b5336a7fa7853c1312a0dd5": ("Выставка «Партизаны Беларуси»",
                                 "Заголовок акцентирует визит. Исторический смысл передают наградные документы, реквием и база участников движения."),
    "3b973a303f7004a5c11a9272": ("Охрана Сулайман-Тоо",
                                 "Память проявляется через публичный спор об охране и условиях содержания памятника. Лексика баланса и благоустройства похожа на обычную городскую новость."),
    "16b4be823e197dc79c102477": ("Пещеры Авей",
                                 "Азербайджанский текст раскрывает историческую ценность пещер через археологические исследования, охрану и доступ посетителей."),
}
BOUNDARY = {"da5b00f8ae29fdd56a582e6d", "1f69566c0ac0fbbf2a576d18", "4576b18cb77fde870b30bcfa"}


def metrics(rows, field="outcome"):
    known = [row for row in rows if row[field] in {"yes", "no"}]
    positive = sum(row[field] == "yes" for row in known)
    stats = {}
    for route in ROUTES:
        counts = Counter(row[field] for row in known if row[route])
        hits, false = counts["yes"], counts["no"]
        stats[route] = {"hits": hits, "false": false, "missed": positive - hits, "yield": hits + false,
                        "precision": hits / (hits + false) if hits + false else None,
                        "recall": hits / positive if positive else None}
    return {"readable": len(known), "confirmed": positive, "routes": stats}


def diagnosed(archive, calibration):
    history = json.loads(archive.read(PREVIOUS))
    cases = {row["id"]: row for row in history["still_missed"]}
    if cases.keys() != DIAGNOSIS.keys():
        raise ValueError("Разбор должен охватывать все шесть старых пропусков")
    cutoff = calibration["threshold"]
    return [cases[identifier] | calibration["scores"][identifier] |
            {"case": name, "cause": cause, "semantic_fixed": calibration["scores"][identifier]["margin"] >= cutoff}
            for identifier, (name, cause) in DIAGNOSIS.items()]


def public_example(row):
    return example(row) | {k: row[k] for k in ("grade", "margin", "query", "location", "rank")}


def build(archive, folder, cache):
    from expanded_fulltext_results import REVIEW as EXPANDED_REVIEW
    from semantic_control import CALIBRATION, PRIMARY, SAMPLE, register
    from semantic_score import SCORES

    sample = json.loads((folder / SAMPLE).read_bytes())
    plan = register(folder)
    frozen = hashlib.sha256(json_bytes(plan)).hexdigest()
    calibration_bytes = (folder / CALIBRATION).read_bytes()
    calibration = json.loads(calibration_bytes)
    prediction = json.loads((folder / SCORES).read_bytes())
    if (sample["plan_sha256"] != frozen or calibration["plan_sha256"] != frozen
            or prediction["plan_sha256"] != frozen or sample["run_id"] != json.loads(archive.read("statistics.json"))["run_id"]
            or prediction["calibration_sha256"] != hashlib.sha256(calibration_bytes).hexdigest()
            or calibration["model"] != prediction["model"] or calibration["model"]["model"] != MODEL
            or calibration["model"]["revision"] != REVISION or calibration["utc"] > prediction["utc"]
            or calibration["threshold"] != threshold_for_budget(calibration["scores"], calibration["rule_yield"])):
        raise ValueError("Сверьте замороженный план, версию модели и калибровку семантического порога")
    cutoff = calibration["threshold"]
    selected = sample.pop("sample")
    ids = {row["id"] for row in selected}
    with (folder / PRIMARY).open(encoding="utf-8-sig", newline="") as stream:
        notes = list(csv.DictReader(stream))
    lookup = {row["id"]: row for row in notes}
    if (len(notes) != len(lookup) or len(ids) != len(selected) or lookup.keys() != ids
            or ids & set(plan["frozen_exclusions"])
            or any(row["label"] not in LABELS | {"prior_story"} or not row["reason"].strip() for row in notes)):
        raise ValueError("Нужна полная независимая ведомость")
    scored = {row["id"] for row in notes if row["label"] not in {"unavailable", "prior_story"}}
    if (prediction["scores"].keys() != scored or prediction["body_hashes"].keys() != scored
            or scored & calibration["scores"].keys()):
        raise ValueError("В новой выборке допустимы только оценки по новым прочитанным текстам")
    prior = {row["body_sha256"] for filename in (PREVIOUS_REVIEW, EXPANDED_REVIEW)
             for row in table(archive, filename) if row["body_sha256"]}
    rows = []
    country_sets, strata = defaultdict(list), defaultdict(list)
    lower, upper = plan["publication_date_offsets"]
    for entry in selected:
        key = entry["id"]
        note = lookup[key]
        skips = key not in scored
        trace, additional = fulltext_matches(entry, note | {"label": "unavailable"} if skips else note, cache)
        body_hash = trace["body_sha256"]
        if body_hash and (body_hash in prior or body_hash != prediction["body_hashes"][key]):
            raise ValueError(f"Дублированный или изменившийся текст: {key}")
        if body_hash:
            prior.add(body_hash)
        offset = (date.fromisoformat(note["published"]) - date.fromisoformat(entry["day"])).days if note["published"] else None
        outcome = "unknown" if skips else "no"
        if note["label"] == "core":
            outcome = "yes" if offset is not None and lower <= offset <= upper and note["story"] else "unknown"
        title_hit = any(signals(title) for title in entry["title_fields"])
        baseline = trace.pop("matches")
        lexical = bool(entry["current"])
        revised = bool(title_hit or baseline or additional)
        score = prediction["scores"].get(key, {})
        if score and not math.isfinite(score["margin"]):
            raise ValueError(f"Недопустимый балл: {key}")
        fixed = score["margin"] >= cutoff if score else None
        strict = "no" if key in BOUNDARY and outcome == "yes" else outcome
        row = (entry | note | trace | score |
               {"outcome": outcome, "strict_outcome": strict, "date_offset": offset,
                "current_match": lexical, "title_only_match": title_hit, "fulltext_match": revised if score else None,
                "rules": lexical or revised if score else None, "combined_match": lexical or revised if score else None,
                "semantic_fixed": fixed, "union": lexical or revised or fixed if score else None,
                "title_body_rules": " / ".join(f"{r}:{v}" for r, v in (baseline | additional).items())})
        rows.append(row)
        country_sets[entry["country"]].append(row)
        strata[entry["grade"]].append(row)
    eligible = {row["id"]: prediction["scores"][row["id"]] for row in rows if row["outcome"] in {"yes", "no"}}
    budget = sum(bool(row["rules"]) for row in rows if row["id"] in eligible)
    top = fixed_budget(eligible, budget)
    ranks = {identifier: i for i, identifier in enumerate(sorted(eligible, key=lambda a: (-eligible[a]["margin"], a)), 1)}
    for row in rows:
        row["rank"] = ranks.get(row["id"])
        row["semantic_budget"] = row["id"] in top if row["rank"] else None
    misses = diagnosed(archive, calibration)
    source = {"model": calibration["model"], "calibration_size": calibration["size"], "calibration_yield": calibration["rule_yield"],
              "threshold": cutoff, "calibration_sha256": prediction["calibration_sha256"]}
    report = {"run_id": sample["run_id"], "draw": sample, "model": source, "selected": len(rows),
              "labels": dict(Counter(row["label"] for row in rows)), "reviewer_count": 1, "equal_budget": budget,
              "test": metrics(rows), "strict": metrics(rows, "strict_outcome"),
              "by_country": {code: metrics(group) for code, group in sorted(country_sets.items())},
              "by_grade": {grade: metrics(group) for grade, group in sorted(strata.items())},
              "original": metrics([row for row in rows if row["read_method"] == "original"]),
              "development": misses,
              "new_fixed": [public_example(row) for row in rows
                            if row["outcome"] == "yes" and row["semantic_fixed"] and not row["rules"]],
              "new_budget": [public_example(row) for row in rows
                             if row["outcome"] == "yes" and row["semantic_budget"] and not row["rules"]],
              "rules_only": [public_example(row) for row in rows
                             if row["outcome"] == "yes" and row["rules"] and not row["semantic_budget"]],
              "still_missed": [public_example(row) for row in rows if row["outcome"] == "yes" and not row["union"]],
              "semantic_false": [public_example(row) for row in rows if row["outcome"] == "no" and row["semantic_fixed"]]}
    report["id"] = hashlib.sha256(json_bytes(report)).hexdigest()[:16]
    return {FILE: json_bytes(report), REVIEW: csv_bytes(rows, FIELDS),
            MISSES: csv_bytes(misses, ("id", "country", "case", "title", "read_url", "cause",
                                       "margin", "query", "location", "semantic_fixed"))}


def write(evidence, folder, cache):
    with TemporaryDirectory(dir=evidence.parent) as temp:
        staged = Path(temp) / evidence.name
        with ZipFile(evidence) as previous:
            files = build(previous, folder, cache)
            with ZipFile(staged, "w", ZIP_DEFLATED) as result:
                for entry in previous.infolist():
                    if entry.filename not in files:
                        result.writestr(entry, previous.read(entry))
                for filename, body in files.items():
                    result.writestr(filename, body)
        staged.replace(evidence)
