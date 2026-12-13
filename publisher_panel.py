"""Verify original publisher cases against the observed GKG windows."""

import argparse
import csv
import io
import json
from collections import Counter
from pathlib import Path
from urllib.parse import urlsplit
from zipfile import ZipFile

from analyze_extended import Lexicon
from catalog import ROOT, load_catalog
from cis_memory import title_hits
from gdelt_http import write_json
from holdout_review import extra_alias, original_heading
from local_controls import key_for, title_tk
from research import normalize_url
from research_audit import EVIDENCE, read_member, table
from research_followup import DATA, digest, freeze_rules

PLAN = "publisher-panel-plan.json"
REVIEW = "publisher-panel-review.csv"
RESULT = "publisher-panel-result.json"


def build(folder):
    plan = json.loads((folder / PLAN).read_bytes())
    with (folder / REVIEW).open(encoding="utf-8-sig", newline="") as stream:
        rows = list(csv.DictReader(stream))
    with ZipFile(folder / EVIDENCE) as source:
        stats = read_member(source, "statistics.json")
        primary = table(source, "archive_audit.csv")
    extra = json.loads((folder / "turkmenistan-gkg/ledger.json").read_bytes())["archives"]
    paths = [(folder / "archives" / row["filename"], row["sha256"], True) for row in primary]
    primary_names = {path.name for path, _, _ in paths}
    paths.extend((folder / "turkmenistan-gkg" / name, result["sha256"], False)
                 for name, result in sorted(extra.items()) if result["status"] == "ok" and name not in primary_names)
    outlets = {domain: row for row in plan["outlets"] for domain in row["domains"]}
    normalized = {}
    lexicon = Lexicon(load_catalog()["topics"], json.loads((ROOT / "extended_aliases.json").read_bytes()))
    for row in rows:
        url_key = key_for(row["url"])
        outlet = outlets[urlsplit(url_key).hostname]
        if (row["country"] != outlet["country"] or not plan["start"] <= row["published"] <= plan["end"]
                or url_key in normalized or row["label"] not in {"core", "context", "other", "unavailable"}):
            raise ValueError(f"Недопустимый контрольный текст: {row['url']}")
        row.update(outlet=outlet["name"], observations=[], normalized_url=url_key)
        normalized[url_key] = row
    needles = [host.encode() for host in outlets]
    for path, expected, main in paths:
        if digest(path) != expected:
            raise ValueError(f"Хеш архива не совпал: {path.name}")
        with ZipFile(path) as archive, archive.open(archive.infolist()[0]) as stream:
            for line in stream:
                # The fast prefilter only affects decoding, never the URL join.
                fields = line.rstrip(b"\r\n").split(b"\t", 5)
                if len(fields) != 6 or fields[2] != b"1" or not any(host in fields[4] for host in needles):
                    continue
                url = fields[4].decode("utf-8", "replace")
                row = normalized.get(key_for(url))
                if row is None:
                    continue
                record = line.decode("utf-8", "replace").rstrip("\r\n").split("\t")
                if len(record) != 27:
                    continue
                heading = original_heading(record[26])
                ids, _ = lexicon.find(heading, record[11], record[13])
                day = path.name[:4] + "-" + path.name[4:6] + "-" + path.name[6:8]
                rules = sorted(ids) + title_hits(heading) + extra_alias(row["country"], day, heading)
                row["observations"].append({"file": path.name, "primary": main, "url": url,
                                            "exact_url": normalize_url(url) == normalize_url(row["url"]),
                                            "rules": rules, "experimental_tk": title_tk(heading) if row["language"] == "tk" else []})
    for row in rows:
        primary_hits = [hit for hit in row["observations"] if hit["primary"]]
        if primary_hits:
            row["visibility"] = "primary_rule" if any(hit["rules"] for hit in primary_hits) else "primary_no_rule"
        else:
            row["visibility"] = "outside_primary" if row["observations"] else "not_observed"
    return {"run_id": stats["run_id"], "plan": plan, "rule_hashes": freeze_rules(folder),
            "archives": {"primary": len(primary), "additional": len(paths) - len(primary)},
            "counts": dict(Counter(r["visibility"] for r in rows)),
            "counts_core": dict(Counter(r["visibility"] for r in rows if r["label"] == "core")), "rows": rows}


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--data", type=Path, default=DATA)
    args = cli.parse_args()
    result = build(args.data)
    write_json(args.data / RESULT, result)
    print(result["archives"], result["counts_core"], flush=True)
