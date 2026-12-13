"""Extend the frozen control by a pre-score draw with a broad headline screen."""

import argparse
import hashlib
import json
import re
from collections import Counter, defaultdict
from pathlib import Path

from exports import csv_bytes, json_bytes
from fulltext_rules_validation import DATA, PRIMARY, SAMPLE, make_frame, rank, register, registration, title_key
from gdelt_http import utc_now, write_json
from research_followup import digest
from review_second import RELEVANCE


FILE = "fulltext-rules-supplement.json"
BLIND = "fulltext-rules-supplement-blind.csv"
CAP = 4
SIGNAL = (
    r"\b(?:музей\w*|музея|архив\w*|юбиле\w*|наследи\w*|памятник\w*|"
    r"открыт\w* выстав\w*|выстав\w* книг\w*|историческ\w*|традици\w*|основател\w*|"
    r"museum\w*|anniversar\w*|historical\w*|heritage\w*|archives?|tradition\w*|"
    r"muzeu\w*|anivers\w*|patrimoni\w*|tradiți\w*|istoric\w*|arhiv\w*|omagi\w*|"
    r"muzey\w*|[əe]n[əe]n[əe]\w*|tarixi\w*|tari[bх]\w*|sərgi\w*|abidə\w*|"
    r"թանգարան\w*|հոբելյա\w*|պատմակա\w*|արխիվ\w*|ավանդ\w*|ցուցահանդես\w*|"
    r"мұра\w*|тарих\w*|музей\w*|көрме\w*|дәстүр\w*|мероси?\w*|"
    r"meros\w*|an’ana\w*|ýyllygy\w*|miras\w*|muzeý\w*|соли\w*)\b"
)


def build(folder, units, initial):
    p = register(folder)
    if hashlib.sha256(json_bytes(p)).hexdigest() != initial["plan_sha256"]:
        raise ValueError("Первая ступень отбора относится к другой регистрации")
    selected_ids = {row["id"] for row in initial["sample"]}
    selected_titles = {title_key(title) for row in initial["sample"] for title in row["title_fields"]
                       if len(title_key(title)) >= 25}
    old_titles = set(p["frozen_headings"])
    blocked_ids = selected_ids | set(p["frozen_exclusions"])
    seen = old_titles | selected_titles
    pattern = re.compile(SIGNAL, re.I)
    groups = defaultdict(list)
    for row in units.values():
        if row["id"] in blocked_ids or not any(pattern.search(title) for title in row["title_fields"]):
            continue
        if not any(title_key(title) in seen for title in row["title_fields"]):
            groups[row["country"]].append(row)
    selected, strata = [], {}
    for country, rows in sorted(groups.items()):
        publishers = Counter()
        picked = []
        for row in sorted(rows, key=lambda a: rank(f"supplement/{country}/{a['id']}")):
            headings = {title_key(title) for title in row["title_fields"] if len(title_key(title)) >= 25}
            publisher = row["publisher"] or row["host"]
            if headings & seen or publishers[publisher] >= 2:
                continue
            picked.append(row | {"stratum": f"{country}/supplement", "grade": "supplement", "current": sorted(row["current"]),
                                 "experimental": sorted(row["experimental"]), "title_fields": sorted(row["title_fields"])})
            publishers[publisher] += 1
            seen.update(headings)
            if len(picked) >= CAP:
                break
        strata[country] = {"population": len(rows), "selected": len(picked)}
        selected.extend(picked)
    return {"initial_sha256": digest(folder / SAMPLE), "code_sha256": digest(Path(__file__)),
            "screen": SIGNAL, "cap_per_country": CAP, "cap_per_publisher": 2, "gkg_requests": 0,
            "strata": strata, "sample": selected}


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--data", type=Path, default=DATA)
    cli.add_argument("--cached-frame", type=Path)
    args = cli.parse_args()
    folder = args.data
    first = json.loads((folder / SAMPLE).read_bytes())
    target = folder / FILE
    if target.exists():
        raise FileExistsError(target)
    if (folder / PRIMARY).exists():
        raise ValueError("Дополнительная ступень регистрируется до приёмки разметки")
    if args.cached_frame:
        cache = json.loads(args.cached_frame.read_bytes())
        if cache["archives"] != first["plan"]["archives"]:
            raise ValueError("Повторно используемая рамка относится к другому набору архивов")
        units = cache["units"]
    else:
        units, _ = make_frame(folder, registration(folder))
    new = build(folder, units, first) | {"registered_utc": utc_now()}
    write_json(target, new)
    all_rows = first["sample"] + new["sample"]
    (folder / BLIND).write_bytes(csv_bytes(sorted(all_rows, key=lambda a: rank(f"review/{a['id']}")), RELEVANCE))
    print(f"Дополнительно: {len(new['sample'])}, всего: {len(all_rows)}", flush=True)
