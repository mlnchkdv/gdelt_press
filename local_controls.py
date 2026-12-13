"""Separate original-language rule performance from GKG URL visibility."""

import argparse
import html
import json
import re
import unicodedata
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit
from zipfile import ZipFile

from analyze_extended import Lexicon
from catalog import load_catalog
from cis_memory import title_hits
from gdelt_http import write_json
from gkg import TITLE, read_gkg
from holdout_review import extra_alias
from research import normalize_url
from research_audit import EVIDENCE, read_member, table
from research_followup import DATA, ROOT, digest, load_plan, verified_files

LANGUAGE_RULES = {
    "tk_museum_display": (r"\b(?:muzeý|sergi)\w*", r"\b(?:taryh|bitarap|ýadygär|miras|geçmiş|hatyra)\w*"),
    "tk_heritage_action": (r"\b(?:miras|ýadygärlik|golýazma|gazuw)\w*",
                           r"\b(?:gorap|sakla|öwren|dikeld|milli|geçmiş|taryh|agtaryş)\w*"),
    "tk_memorial_date": (r"\b(?:bitaraplyk|hatyra|ýatlama)\w*", r"\b(?:gün|ýyllyk|bagyş|şöhrat)\w*"),
}
PRIOR_TITLES = {
    "Изучение рукописей и литературного наследия": "Обсуждены важные направления изучения литературного наследия",
    "Охрана исторических памятников и музейная работа": "В Ашхабаде состоялась конференция по изучению и сохранению историко-культурных памятников",
    "Документальная выставка к годовщине нейтралитета": "В музейных залах – история нейтралитета",
}


def title_tk(heading):
    cleaned = unicodedata.normalize("NFC", heading).casefold()
    return [label for label, expressions in LANGUAGE_RULES.items() if all(re.search(part, cleaned) for part in expressions)]


def key_for(url):
    parts = urlsplit(normalize_url(url))
    path = parts.path.rstrip("/") or "/"
    if parts.hostname == "turkmenistan.gov.tm":
        path = re.sub(r"^/index\.php(?=/)", "", path)
    if parts.hostname == "orient.tm":
        path = re.sub(r"^(/(?:ru|en|tk)/posts/\d+)/.*", r"\1", path)
    return urlunsplit((parts.scheme, parts.netloc, path, parts.query, ""))


def scan(folder, cached=None):
    plan = load_plan(folder)
    with ZipFile(folder / EVIDENCE) as archive:
        manifest = table(archive, "archive_audit.csv")
        previous = read_member(archive, "research-validation.json")["controls"]["rows"]
        original_research = read_member(archive, "cis-memory-search.json")
    cases = json.loads((folder / "local-controls.json").read_bytes())
    cases += [r | {"title": PRIOR_TITLES[r["label"]], "lang": "ru", "decision": "core"} for r in previous]
    normalized = {key_for(c["url"]): c for c in cases}
    hosts = {urlsplit(k).hostname for k in normalized}
    names = {name for row in plan["holdout"] for name in row["files"]}
    extra, _ = verified_files(folder, plan, names)
    expected_names = {r["filename"] for r in manifest} | extra.keys()
    lexicon = Lexicon(load_catalog()["topics"], json.loads((ROOT / "extended_aliases.json").read_bytes()))
    for case in cases:
        heading = case["title"]
        topic, _ = lexicon.find(heading, "", "")
        case["frozen_title_rules"] = sorted(topic) + title_hits(heading) + extra_alias(
            "TX", case.get("published", "") or case.get("event_date", ""), heading)
        case["turkmen_title_rules"] = title_tk(heading) if case["lang"] == "tk" else []
        case["observations"] = []
    if cached:
        old = {c["url"]: c["observations"] for c in cached["rows"]}
        if (cached["run_id"] != plan["run_id"] or cached["archive_count"] != len(expected_names)
                or set(old) != {c["url"] for c in cases}
                or any(r["archive"] not in expected_names for values in old.values() for r in values)):
            raise ValueError("Сохранённые наблюдения относятся к другой выборке")
        for case in cases:
            case["observations"] = old[case["url"]]
    else:
        paths = {}
        for row in manifest:
            path = folder / "archives" / row["filename"]
            if digest(path) != row["sha256"]:
                raise ValueError(f"Контрольный хеш не совпал: {path.name}")
            paths[path.name] = path
        paths.update(extra)
        for name, path in paths.items():
            for row in read_gkg(path):
                if len(row) != 27 or row[2] != "1":
                    continue
                url = row[4]
                if not any(host in url for host in hosts):
                    continue
                match = normalized.get(key_for(url))
                if match:
                    heading = TITLE.search(row[26])
                    match["observations"].append({"archive": name, "url": url,
                                                  "exact_url": normalize_url(url) == normalize_url(match["url"]),
                                                  "title": html.unescape(heading[1]).strip() if heading else ""})
    positive = []
    added_archives = folder / "turkmenistan-gkg"
    ledger_path = added_archives / "ledger.json"
    if ledger_path.is_file():
        ledger = json.loads(ledger_path.read_bytes())["archives"]
        for case in original_research["rows"]:
            if case["route"] != "targeted_gkg" or not case["included"] or case["country"] != "TX":
                continue
            name = case["first_archive"]
            path = added_archives / name
            wanted = ledger.get(name, {}).get("sha256")
            if not wanted or not path.is_file():
                continue
            if digest(path) != wanted:
                raise ValueError(f"Контрольный хеш не совпал: {name}")
            found = any(len(row) == 27 and row[2] == "1" and key_for(row[4]) == key_for(case["url"])
                        for row in read_gkg(path))
            positive.append({"url": case["url"], "archive": name, "found": found, "sha256": wanted})
    return {"run_id": plan["run_id"], "archive_count": len(expected_names), "rows": cases, "rules": LANGUAGE_RULES,
            "positive_controls": positive}


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--data", type=Path, default=DATA)
    cli.add_argument("--output", type=Path, required=True)
    cli.add_argument("--observations", type=Path, help="Reuse an already verified scan of the same URLs and archives")
    args = cli.parse_args()
    cache = json.loads(args.observations.read_bytes()) if args.observations else None
    write_json(args.output, scan(args.data, cache))
