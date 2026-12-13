"""Profile archived CIS sources and build a reproducible blind audit sample."""

import argparse
import csv
import hashlib
import html
import io
import itertools
import json
import re
from collections import Counter, defaultdict
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit
from zipfile import ZIP_DEFLATED, ZipFile

from analyze_extended import DATA, source_maps
from cis_memory import COUNTRIES, REPORT_FILE, TITLE
from exports import csv_bytes, json_bytes
from gdelt_http import write_json
from gkg import read_gkg
from research import normalize_url

EVIDENCE = "GDELT_Extended_Evidence.zip"
LANGUAGE = re.compile(r"(?:^|;)srclc:([a-z]{2,3})(?:;|$)", re.I)


def table(archive, name):
    return list(csv.DictReader(io.StringIO(archive.read(name).decode("utf-8-sig"), newline="")))


def read_member(archive, name):
    return json.loads(archive.read(name))


def extract(folder, output):
    with ZipFile(folder / EVIDENCE) as evidence:
        base = read_member(evidence, "statistics.json")
        audits = table(evidence, "archive_audit.csv")
    lookup, _, _ = source_maps(folder)
    records = {}
    occurrences = set()
    for i, archive in enumerate(audits, 1):
        path = folder / "archives" / archive["filename"]
        with path.open("rb") as stream:
            if hashlib.file_digest(stream, "sha256").hexdigest() != archive["sha256"]:
                raise ValueError(f"Контрольная сумма не совпадает: {path.name}")
        for row in read_gkg(path):
            if len(row) != 27 or row[2] != "1":
                continue
            url = normalize_url(row[4])
            if not url:
                continue
            domain = urlsplit(url).hostname or ""
            country, _, key, _ = lookup(domain)
            if country not in COUNTRIES:
                continue
            title_match = TITLE.search(row[26])
            language_match = LANGUAGE.search(row[25])
            article = records.setdefault(url, {
                "id": hashlib.sha256(url.encode()).hexdigest()[:24], "url": row[4],
                "domain": domain, "publisher": key, "country": country, "day": archive["day"],
                "archive": path.name, "title": "", "languages": [], "streams": [],
            })
            if title_match and not article["title"]:
                article["title"] = html.unescape(title_match[1]).strip()
            if language_match and language_match[1].lower() not in article["languages"]:
                article["languages"].append(language_match[1].lower())
            if archive["stream"] not in article["streams"]:
                article["streams"].append(archive["stream"])
            occurrences.add((country, key, archive["day"]))
        if i % 100 == 0:
            print(f"{i}/{len(audits)} ZIP", flush=True)
    write_json(output, {"run_id": base["run_id"], "rows": sorted(records.values(), key=lambda row: row["id"]),
                        "publisher_days": sorted(occurrences)})
    print(f"{len(records)} URL", flush=True)

AUDIT_FILE = "research-audit.json"
SOURCE_FILE = "research-source-coverage.csv"
BLIND_FILE = "research-blind-sample.csv"
STANCE_FILE = "research-stance.csv"
FOLLOWUP_FILE = "research-alias-candidates.csv"
NGRAM_FILE = "ngram-pilot.json"
AUDIT_METHOD = "cis-unmatched-1"
FOLLOWUP_VERSION = "cis-title-followup/1"

NEAR = re.compile(
    r"\b(?:музе\w*|архив\w*|наследи\w*|выставк\w*|памяти|памятник\w*|"
    r"реставрац\w*|юбиле\w*|археолог\w*|\d+[- ]лети\w*|"
    r"heritage|museum\w*|archaeolog\w*|exhibit\w*|historic(?:al)?|anniversar\w*|"
    r"muze\w*|patrimoni\w*|istoric\w*|թանգարան\w*|պատմ\w*|"
    r"yodgor\w*|tarix\w*|meros\w*|тарих\w*|ескерткіш\w*)\b", re.I
)

AUDIT_LABELS = {"core", "context", "other", "unavailable"}
STANCE_LABELS = {"affirming", "critical", "mixed", "descriptive"}
SPEAKERS = {"author", "editorial", "quoted", "institution"}

# Keep the audit sample frozen while applying new rules to the original search frame.
FOLLOWUP_RULES = (
    ("AM", "am_historical_memory", "", "",
     r"պատմական\s+հիշող(?:ություն\w*|ութեան\w*|ության\w*)"),
    ("AM", "am_spitak_earthquake", "2026-12-05", "2026-12-09",
     r"Սպիտակի\s+երկրաշարժ\w*|спитакск\w*\s+землетрясен\w*|spitak\s+earthquake"),
    ("KG", "kg_local_artist_museum", "", "",
     r"(?=.*\bмузе\w*)(?=.*\b(?:художник\w*|живопис\w*))(?=.*\b(?:родин\w*|местн\w*|баткен\w*)).*"),
)


def select_misses(evidence, index):
    census = read_member(evidence, "statistics.json")
    if census["run_id"] != index["run_id"]:
        raise ValueError("Исследовательская рамка относится к другому архивному запуску")
    original_ids = {row["id"] for row in table(evidence, "articles.csv")}
    focused_ids = {row["id"] for row in table(evidence, "cis-memory-candidates.csv")}
    already_found = original_ids | focused_ids
    unmatched = [r for r in index["rows"] if r["id"] not in already_found and r["title"]]
    result = []

    def order(row):
        return hashlib.sha256(f"{AUDIT_METHOD}/{census['run_id']}/{row['id']}".encode()).hexdigest()
    for country in COUNTRIES:
        ordered = sorted((r for r in unmatched if r["country"] == country), key=order)
        random = ordered[:2]
        near = next((r for r in ordered[2:] if NEAR.search(r["title"])), None)
        result.extend(dict(r, stratum="random") for r in random)
        if near:
            result.append(dict(near, stratum="near"))
    return result


def blind_rows(rows):
    # The search disposition and sampling route are deliberately omitted.
    for row in sorted(rows, key=lambda row: row["id"]):
        yield {"id": row["id"], "title": row["title"], "url": row.get("read_url") or row["url"],
               "label": "", "reason": "", "published": ""}


def coverage(index, confirmed):
    publisher_days = defaultdict(set)
    for country, publisher, day in index["publisher_days"]:
        publisher_days[country].add(day)
    results = []
    for country, label in COUNTRIES.items():
        rows = [r for r in index["rows"] if r["country"] == country]
        pubs = Counter(r["publisher"] for r in rows)
        langs = Counter(lang for r in rows for lang in set(r["languages"]))
        verified = [r for r in confirmed if r["country"] == country]
        series = Counter(r["domain"] for r in verified)
        results.append({
            "country": country, "label": label, "urls": len(rows), "publishers": len(pubs),
            "days_with_source": len(publisher_days[country]),
            "dominant_publisher": pubs.most_common(1)[0][0] if pubs else "",
            "dominant_urls": max(pubs.values(), default=0),
            "language_known": sum(bool(r["languages"]) for r in rows),
            "language_ambiguous": sum(len(r["languages"]) > 1 for r in rows),
            "languages": dict(langs.most_common()),
            "main_urls": sum("main" in r["streams"] for r in rows),
            "translation_urls": sum("translation" in r["streams"] for r in rows),
            "confirmed": len(verified), "confirmed_publishers": len(series),
            "dominant_confirmed": max(series.values(), default=0),
        })
    return results


def confirmed_rows(evidence):
    previous = read_member(evidence, "cis-fulltext-review.json")
    focused = read_member(evidence, REPORT_FILE)
    old = [dict(row, included=True, route="catalog_review", domain=urlsplit(normalize_url(row["read_url"])).hostname)
           for row in previous["rows"] if row["category"] == "memory_core" and row["in_publication_window"]]
    new = [row for row in focused["rows"] if row["included"]]
    return sorted(old + new, key=lambda row: (row["published"], row["id"]))


def agreements(reviews):
    result = []
    for (a, first), (b, second) in itertools.combinations(sorted(reviews.items()), 2):
        pairs = [(first[key]["label"], second[key]["label"]) for key in sorted(first.keys() & second.keys())
                 if "unavailable" not in (first[key]["label"], second[key]["label"])]
        if not pairs:
            continue
        n = len(pairs)
        counts_first = Counter(i for i, _ in pairs)
        counts_second = Counter(j for _, j in pairs)
        observed = sum(i == j for i, j in pairs) / n
        expected = sum(counts_first[key] * counts_second[key] for key in AUDIT_LABELS) / n**2
        result.append({"coders": [a, b], "n": n, "agreement": observed,
                       "kappa": (observed - expected) / (1 - expected) if expected < 1 else None})
    return result


def apply_followup(index, previous_ids, known):
    results = []
    for country, alias_id, start, end, pattern in FOLLOWUP_RULES:
        for row in index["rows"]:
            if (row["country"] == country and (not start or start <= row["day"] <= end)
                    and re.search(pattern, row["title"], re.I)):
                decision = known.get(row["id"], "")
                results.append({k: row[k] for k in ("id", "country", "title", "url", "day", "archive")} |
                               {"rule": alias_id, "in_prior_search": row["id"] in previous_ids,
                                "decision": decision})
    return results


def build_audit(evidence, index, input_data, pilot=None):
    misses = select_misses(evidence, index)
    confirmed = confirmed_rows(evidence)
    base = read_member(evidence, "statistics.json")
    focused = read_member(evidence, REPORT_FILE)
    old_rel = read_member(evidence, "cis-fulltext-review.json")
    sample = {row["id"]: row for row in misses} | {r["id"]: r for r in confirmed}
    countries = coverage(index, confirmed)
    if sum(row["urls"] for row in countries) != read_member(evidence, "quality-summary.json")["cis"]["without_russia"]["baseline"]:
        raise ValueError("Не совпадают знаменатели по странам")
    audits = input_data["reviews"]
    for coder, notes in audits.items():
        for key, row in notes.items():
            if key not in sample or row["label"] not in AUDIT_LABELS or not row.get("reason", "").strip():
                raise ValueError(f"Некорректное решение {coder}/{key}")
            if row.get("published"):
                date.fromisoformat(row["published"])
    stance = input_data["stance"]
    if {r["id"] for r in confirmed} != set(stance):
        raise ValueError("Для разметки оценок нужны решения по всем подтверждённым URL")
    stance_rows = []
    for row in confirmed:
        code = stance[row["id"]]
        if (code["stance"] not in STANCE_LABELS or code["speaker_kind"] not in SPEAKERS or
                not all(code[name].strip() for name in ("speaker", "target", "basis"))):
            raise ValueError(f"Не заполнены поля оценочного высказывания {row['id']}")
        stance_rows.append({k: row[k] for k in ("id", "label", "read_url", "published", "country")} | code)
    blind = list(blind_rows(misses + confirmed))
    misses_ledger = []
    for row in misses:
        misses_ledger.append({key: row[key] for key in ("id", "url", "country", "title", "day", "archive", "stratum")}
                             | {"reviews": {coder: notes[row["id"]] for coder, notes in audits.items() if row["id"] in notes}})
    card_check = []
    event_ids = {row["topic_id"] for row in table(evidence, "cards.csv") if int(row["section"]) in (3, 4)}
    for row in table(evidence, "cards.csv"):
        n = int(row["articles"])
        card_check.append({"id": row["topic_id"], "title": row["title"], "candidates": n,
                           "event": row["topic_id"] in event_ids,
                           "status": "candidates_found" if n else "no_candidate_in_observed_metadata"})
    previous_ids = {row["id"] for name in ("articles.csv", "cis-memory-candidates.csv") for row in table(evidence, name)}
    checked = {r["id"]: "core" for r in confirmed}
    for row in misses_ledger:
        labels = {item["label"] for item in row["reviews"].values()}
        if labels:
            checked[row["id"]] = next(iter(labels)) if len(labels) == 1 else "disagreement"
    alias_reviews = input_data.get("alias_reviews", {})
    for key, review in alias_reviews.items():
        if key in checked or review["label"] not in AUDIT_LABELS or not review["reason"].strip():
            raise ValueError(f"Некорректное решение по новому запросу {key}")
        date.fromisoformat(review["published"])
        checked[key] = review["label"]
    followup = apply_followup(index, previous_ids, checked)
    if not alias_reviews.keys() <= {r["id"] for r in followup}:
        raise ValueError("Разметка нового запроса содержит неизвестный URL")
    for row in followup:
        decision = alias_reviews.get(row["id"])
        row["reason"] = decision["reason"] if decision else ""
        row["published"] = decision["published"] if decision else ""
    supplemental = input_data.get("supplemental", {})
    audit_findings = []
    for row in misses_ledger + [r | {"reviews": {"followup": alias_reviews[r["id"]]}, "stratum": "followup"}
                               for r in followup if r["id"] in alias_reviews]:
        if checked.get(row["id"]) != "core" or row["id"] not in supplemental:
            continue
        detail = supplemental[row["id"]]
        if detail["stance"] not in STANCE_LABELS or detail["speaker_kind"] not in SPEAKERS:
            raise ValueError(f"Некорректная дополнительная разметка {row['id']}")
        review = next(iter(row["reviews"].values()))
        audit_findings.append({**row, **detail, "published": review["published"], "reason": review["reason"]})
    result = {
        "run_id": base["run_id"], "focused_release_id": focused["release_id"], "method": AUDIT_METHOD,
        "as_of": input_data["as_of"], "sources": countries, "cards": card_check, "misses": misses_ledger,
        "agreement": agreements(audits), "reviewer_count": len([r for r in audits.values() if r]),
        "audit_findings": audit_findings,
        "reviewed_misses": len({r["id"] for r in misses_ledger if any(v["label"] != "unavailable" for v in r["reviews"].values())}),
        "found_core_misses": sum(checked.get(r["id"]) == "core" for r in misses_ledger),
        "prior_fulltext": old_rel["summary"], "sample_total": len(blind), "stance": stance_rows,
        "stance_counts": dict(Counter(r["stance"] for r in stance_rows)),
        "followup": {"version": FOLLOWUP_VERSION, "rules": [
            {"id": alias, "country": country, "start": start, "end": end, "expression": pattern}
            for country, alias, start, end, pattern in FOLLOWUP_RULES], "rows": followup},
    }
    if pilot:
        result["ngram_pilot"] = {key: v for key, v in pilot.items() if key != "rows"}
    result["audit_id"] = hashlib.sha256(json_bytes(result)).hexdigest()[:16]
    return result, blind


def write_audit(evidence, result, blind, pilot=None):
    sources = [row | {"languages": json.dumps(row["languages"], ensure_ascii=False)} for row in result["sources"]]
    followup = result["followup"]["rows"]
    stance = [row | {"scope": "main"} for row in result["stance"]]
    stance.extend(row | {"read_url": row["url"], "scope": row["stratum"]} for row in result["audit_findings"])
    files = {AUDIT_FILE: json_bytes(result), SOURCE_FILE: csv_bytes(sources, tuple(sources[0])),
             BLIND_FILE: csv_bytes(blind, tuple(blind[0])), STANCE_FILE: csv_bytes(stance, tuple(stance[0]))}
    files[FOLLOWUP_FILE] = csv_bytes(followup, ("id", "country", "title", "url", "day", "archive", "rule",
                                                "in_prior_search", "decision", "published", "reason"))
    if pilot:
        files[NGRAM_FILE] = json_bytes(pilot)
    with TemporaryDirectory(dir=evidence.parent) as temp:
        dest = Path(temp) / evidence.name
        with ZipFile(evidence) as previous, ZipFile(dest, "w", ZIP_DEFLATED) as current:
            for name in previous.namelist():
                if name not in files and name != NGRAM_FILE:
                    current.writestr(name, previous.read(name))
            for name, body in files.items():
                current.writestr(name, body)
        dest.replace(evidence)


def import_review(decisions, coder, verdict_file, blind):
    if not coder.strip() or coder in decisions["reviews"]:
        raise ValueError("Укажите новый код независимого разметчика.")
    valid_ids = {row["id"] for row in blind}
    verdicts = {}
    with verdict_file.open(encoding="utf-8-sig", newline="") as stream:
        for row in csv.DictReader(stream):
            key = row["id"].strip()
            label, reason, published = (row.get(name, "").strip() for name in ("label", "reason", "published"))
            if not label and not reason and not published:
                continue
            if key not in valid_ids or key in verdicts or label not in AUDIT_LABELS or not reason:
                raise ValueError(f"Некорректная строка {key} в ведомости.")
            if published:
                date.fromisoformat(published)
            verdicts[key] = {"label": label, "reason": reason, "published": published}
    if not verdicts:
        raise ValueError("В ведомости отсутствуют решения.")
    decisions["reviews"][coder] = verdicts


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--data", type=Path, default=DATA)
    cli.add_argument("--evidence", type=Path)
    sub = cli.add_mutually_exclusive_group(required=True)
    sub.add_argument("--extract", type=Path)
    sub.add_argument("--index", type=Path)
    cli.add_argument("--plan", type=Path)
    cli.add_argument("--decisions", type=Path)
    cli.add_argument("--pilot", type=Path)
    cli.add_argument("--coder")
    cli.add_argument("--verdict-file", type=Path)
    args = cli.parse_args()
    evidence_path = args.evidence or args.data / EVIDENCE
    if args.extract:
        extract(args.data, args.extract)
    else:
        index = json.loads(args.index.read_text(encoding="utf-8-sig"))
        with ZipFile(evidence_path) as evidence:
            if args.plan:
                write_json(args.plan, {"misses": select_misses(evidence, index), "confirmed": confirmed_rows(evidence)})
            if args.decisions:
                decisions = json.loads(args.decisions.read_text(encoding="utf-8-sig"))
                if args.coder or args.verdict_file:
                    if not args.coder or not args.verdict_file:
                        cli.error("Для импорта нужны --coder и --verdict-file")
                    import_review(decisions, args.coder, args.verdict_file, blind_rows(
                        select_misses(evidence, index) + confirmed_rows(evidence)))
                pilot = json.loads(args.pilot.read_bytes()) if args.pilot else None
                result, blind = build_audit(evidence, index, decisions, pilot)
        if args.decisions:
            write_audit(evidence_path, result, blind, pilot)
            if args.coder:
                write_json(args.decisions, decisions)
        elif not args.plan:
            cli.error("--index requires --plan or --decisions")

