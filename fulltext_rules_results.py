"""Reconcile blind decisions and compare frozen full-text rules on the new control."""

import csv
import hashlib
import json
from collections import Counter, defaultdict
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZIP_DEFLATED, ZipFile

from expanded_fulltext_results import REVIEW as PREVIOUS_REVIEW
from exports import csv_bytes, json_bytes
from fulltext_holdout_results import FIELDS as PRIOR_FIELDS, example, receipt
from fulltext_memory_rules import signals
from fulltext_memory_v2 import additional_signals
from research_audit import table
from review_second import LABELS


FILE = "fulltext-rules-validation.json"
REVIEW = "fulltext-rules-validation-review.csv"
MISSES = "fulltext-rules-validation-misses.csv"
FILES = (FILE, REVIEW, MISSES)
ROUTES = {"current": "Рабочий словарь GKG", "old_fulltext": "Полнотекстовый поиск, прежние правила",
          "old_union": "Словарь и прежние правила", "new_fulltext": "Полнотекстовый поиск, новые правила",
          "new_union": "Словарь и новые правила"}
FIELDS = (*PRIOR_FIELDS, "day", "publisher", "grade", "story", "date_offset",
          "old_union_match", "new_fulltext_match", "new_union_match", "added_rules")
DEVELOPMENT = {
    "75ce08d51cd18057e12fd0c3": ("Братислава. «Ворота свободы»", "Описан ритуал возложения венков без прежней формулы памяти."),
    "60c6d8bec7267f64cc26c59f": ("Баку. Дискуссия о депортациях", "Ретроспектива насилия связана с конференцией об исторической справедливости."),
    "e00feae6bf29c4d403eb6d62": ("Войлок и пахлава", "Признание и передача живых традиций описаны лексикой ЮНЕСКО."),
    "ed9e08350d9135f5dbb21fc6": ("Баку. Музей Победы", "Название военного музея и описание экспозиции обходят прежние общие признаки наследия."),
    "b335d6ff6f2d9c6412bede90": ("Синджар. Свидетельство", "Травматическое прошлое передано через свидетельство, выживших и цифровую выставку на армянском."),
    "b5e94260f5694ef9c46f0b9b": ("Акции памяти Романа Бондаренко", "Английские формулы памятного митинга и годовщины гибели отсутствовали."),
    "f641f3bafa40407272687712": ("Бишкек. Турецкий кофе", "Годовщина признания ремесленной практики раскрыта в тексте за образным заголовком."),
    "63ad3410be6de5adf276be0f": ("Китайская кухня", "Текст описывает кулинарную традицию через включение в список ЮНЕСКО."),
    "4e68b37e465471e470847493": ("Монета к столетию авиации", "В румынском тексте выпуск памятной монеты обозначает коммеморацию предметом."),
    "1de4ce33df2bcbe24f174622": ("Хиросима и Нагасаки", "Прежний список не охватывал нужные румынские глагольные формы и формулы возложения цветов."),
    "c0147bec60370d217b9c350e": ("Монета к юбилею Королевского дома", "Памятный предмет связан с учреждением и юбилеем, без формул траурной церемонии."),
    "f28590da7a7a18af0a74bc72": ("Кишинёв. Историческая книга", "Презентация книги об исторических свидетельствах потребовала отдельных румынских признаков."),
    "715d26cdc691fff05ce616fa": ("Ашхабад. Выставка скульптора", "Ретроспектива обозначена персональной выставкой к юбилею, без формулы исторического наследия."),
}
BOUNDARY = "65453bf3878774c39256a5d5"


def fulltext_matches(entry, note, cache):
    trace = receipt(note, cache, entry["title"])
    added = {}
    if trace["paragraphs"]:
        content = json.loads((cache / f"{entry['id']}.json").read_bytes())
        candidate, = (value for value in content["candidates"] if value["selector"] == note["selector"])
        paragraphs = candidate["paragraphs"][int(note["first"]) - 1:int(note["last"])]
        added.update(additional_signals("", paragraphs))
    for title in entry["title_fields"]:
        added.update(additional_signals(title))
    return trace, added


def scores(rows):
    usable = [row for row in rows if row["outcome"] in {"yes", "no"}]
    positive = sum(row["outcome"] == "yes" for row in usable)
    stats = {}
    for route in ROUTES:
        counted = Counter(row["outcome"] for row in usable if row[f"{route}_match"])
        hits, false = counted["yes"], counted["no"]
        stats[route] = {"hits": hits, "false": false, "missed": positive - hits,
                        "yield": hits + false,
                        "recall": hits / positive if positive else None,
                        "precision": hits / (hits + false) if hits + false else None}
    return {"readable": len(usable), "confirmed": positive, "routes": stats}


def development(archive, folder, cache):
    from expanded_fulltext import PRIMARY, SAMPLE

    baseline = {row["id"]: row for row in table(archive, PREVIOUS_REVIEW)}
    misses = {identifier for identifier, row in baseline.items() if row["outcome"] == "yes"
              and row["current_match"] == "False" and row["fulltext_match"] == "False"}
    if misses != DEVELOPMENT.keys():
        raise ValueError("Разбор должен охватывать ровно пропуски предыдущего сравнения")
    units = {row["id"]: row for row in json.loads((folder / SAMPLE).read_bytes())["sample"]}
    with (folder / PRIMARY).open(encoding="utf-8-sig", newline="") as stream:
        notes = {row["id"]: row for row in csv.DictReader(stream)}
    rows = []
    for identifier, (name, cause) in DEVELOPMENT.items():
        trace, added = fulltext_matches(units[identifier], notes[identifier], cache)
        if trace["body_sha256"] != baseline[identifier]["body_sha256"]:
            raise ValueError("Прочитанный текст расходится с предыдущим выпуском")
        rows.append(example(baseline[identifier]) | {"case": name, "cause": cause, "added_rules": display(added),
                                                     "recovered": bool(added)})
    return rows, {row["body_sha256"] for row in baseline.values() if row["body_sha256"]}


def display(matches):
    return " / ".join(f"{key}:{value}" for key, value in matches.items())


def build(archive, folder, cache, development_cache):
    from fulltext_rules_supplement import FILE as SUPPLEMENT
    from fulltext_rules_validation import PRIMARY, SAMPLE, register
    from research_followup import digest

    initial = json.loads((folder / SAMPLE).read_bytes())
    supplement = json.loads((folder / SUPPLEMENT).read_bytes())
    plan = register(folder)
    if (initial["plan_sha256"] != hashlib.sha256(json_bytes(plan)).hexdigest()
            or initial["run_id"] != json.loads(archive.read("statistics.json"))["run_id"]
            or supplement["initial_sha256"] != digest(folder / SAMPLE)
            or supplement["code_sha256"] != digest(Path(__file__).with_name("fulltext_rules_supplement.py"))):
        raise ValueError("Выборка должна соответствовать зафиксированному протоколу")
    selected = initial.pop("sample") + supplement.pop("sample")
    check_ids = {row["id"] for row in selected}
    with (folder / PRIMARY).open(encoding="utf-8-sig", newline="") as stream:
        notes = list(csv.DictReader(stream))
    decisions = {row["id"]: row for row in notes}
    if (len(decisions) != len(notes) or len(check_ids) != len(selected)
            or check_ids != decisions.keys() or check_ids & set(plan["frozen_exclusions"])
            or any(row["label"] not in LABELS | {"prior_story"} or not row["reason"].strip() for row in notes)):
        raise ValueError("Нужна полная ведомость независимого среза с одним решением на URL")
    diagnosed, prior_hashes = development(archive, folder, development_cache)
    min_days, max_days = plan["publication_date_offsets"]
    rows, seen = [], set()
    for entry in selected:
        note = decisions[entry["id"]]
        skips = note["label"] in {"unavailable", "prior_story"}
        trace, added = fulltext_matches(entry, note | {"label": "unavailable"} if skips else note, cache)
        body_hash = trace["body_sha256"]
        duplicate = body_hash and (body_hash in prior_hashes or body_hash in seen)
        if duplicate:
            raise ValueError(f"Дубль полного текста нужно отметить в ведомости: {entry['id']}")
        if body_hash:
            seen.add(body_hash)
        stamp = note["published"]
        offset = (date.fromisoformat(stamp) - date.fromisoformat(entry["day"])).days if stamp else None
        outcome = "unknown" if skips else "no"
        if note["label"] in {"core", "prior_story"} and not note["story"]:
            raise ValueError(f"Для тематического текста или повтора нужен код сюжета: {entry['id']}")
        if note["label"] == "core":
            outcome = "yes" if offset is not None and min_days <= offset <= max_days else "unknown"
        title_only = any(signals(title) for title in entry["title_fields"])
        baseline_rules = trace.pop("matches")
        base, lexical = bool(baseline_rules), bool(entry["current"])
        old, revised = base or title_only, base or title_only or bool(added)
        rows.append(entry | note | {
            "outcome": outcome, "date_offset": offset, "current_match": lexical,
            "last_revision_match": bool(lexical or entry["experimental"]), "title_only_match": title_only,
            "fulltext_match": old if not skips else None, "old_fulltext_match": old if not skips else None,
            "old_union_match": lexical or old if not skips else None,
            "combined_match": lexical or old if not skips else None,
            "new_fulltext_match": revised if not skips else None, "new_union_match": lexical or revised if not skips else None,
            "title_body_rules": display(baseline_rules), "added_rules": display(added) if not skips else "",
        } | trace)
    by_country, by_grade, stories = defaultdict(list), defaultdict(list), set()
    for row in rows:
        by_country[row["country"]].append(row)
        by_grade[row["grade"]].append(row)
        if row["outcome"] == "yes":
            stories.add(row["story"])
    report = {"run_id": initial["run_id"], "draw": initial, "supplement": supplement,
              "selected": len(rows), "reviewer_count": 1, "absorbed_prior": sum(row["label"] == "prior_story" for row in rows),
              "labels": dict(Counter(row["label"] for row in rows)), "story_count": len(stories),
              "development": diagnosed, "test": scores(rows),
              "original": scores([row for row in rows if row["read_method"] == "original"]),
              "boundary_case": next((example(row) for row in rows if row["id"] == BOUNDARY), None),
              "boundary_as_context": scores([row | {"outcome": "no"} if row["id"] == BOUNDARY else row
                                             for row in rows]),
              "by_country": {code: scores(subset) for code, subset in sorted(by_country.items())},
              "by_grade": {grade: scores(subset) for grade, subset in sorted(by_grade.items())},
              "new_hits": [example(row) | {"added_rules": row["added_rules"]} for row in rows
                           if row["outcome"] == "yes" and row["new_union_match"] and not row["old_union_match"]],
              "new_false": [example(row) | {"added_rules": row["added_rules"]} for row in rows
                            if row["outcome"] == "no" and row["new_union_match"] and not row["old_union_match"]],
              "still_missed": [example(row) for row in rows if row["outcome"] == "yes" and not row["new_union_match"]]}
    report["id"] = hashlib.sha256(json_bytes(report)).hexdigest()[:16]
    return {FILE: json_bytes(report), REVIEW: csv_bytes(rows, FIELDS),
            MISSES: csv_bytes(diagnosed, ("id", "country", "case", "title", "read_url", "cause", "added_rules", "recovered"))}


def write(evidence, folder, cache, development_cache):
    with TemporaryDirectory(dir=evidence.parent) as temp:
        staged = Path(temp) / evidence.name
        with ZipFile(evidence) as previous:
            files = build(previous, folder, cache, development_cache)
            with ZipFile(staged, "w", ZIP_DEFLATED) as result:
                for entry in previous.infolist():
                    if entry.filename not in files:
                        result.writestr(entry, previous.read(entry))
                for name, body in files.items():
                    result.writestr(name, body)
        staged.replace(evidence)
