"""Reproduce the 28-day GKG study, with distinct source-country and tone measures."""

import argparse
import csv
import hashlib
import html
import json
import io
import math
import re
import statistics
import unicodedata
import uuid
import zipfile
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta
from functools import lru_cache
from pathlib import Path
from urllib.parse import urlsplit

from catalog import ROOT, SECTIONS, load_catalog
from collect_extended import DATA, DAYS, START
from exports import csv_bytes, json_bytes
from gdelt_http import utc_now, write_json
from gkg import TITLE, geography, public_record, read_gkg
from quality_summary import summarize
from research import COLUMNS, iso_timestamp, normalize_url, save_run, story_key

TOKEN = re.compile(r"[^\W_]+", re.UNICODE)
ISO_URL = "https://data.gdeltproject.org/blog/2018-news-outlets-by-country-may2018-update/MASTER-GDELTDOMAINSBYCOUNTRY-MAY2018.TXT"
AFFINITY_URL = "https://blog.gdeltproject.org/wp-content/uploads/2021-news-outlets-by-countrycode-2015-2021.csv"
UNKNOWN = "??"
METRICS = ("GKGMetadata", "GKGCountryShare", "GKGTone")


def tokens(value):
    normalized = unicodedata.normalize("NFKC", value).casefold().replace("ё", "е")
    return tuple(TOKEN.findall(normalized))


def contains(value, phrase):
    return any(value[i:i + len(phrase)] == phrase for i in range(len(value) - len(phrase) + 1))


class Lexicon:
    def __init__(self, topics, source):
        self.source = source
        self.index = defaultdict(list)
        self.rules = defaultdict(list)
        self.cues = {tokens(term) for term in source["memory_cues"]}
        self.sections = {topic["id"]: topic["section"] for topic in topics}
        seen = set()
        for topic in topics:
            entity = topic["entity"]
            if entity in seen:
                continue
            seen.add(entity)
            exclude = {tokens(term) for term in source["exclude_legacy"].get(entity, [])}
            phrase_list = topic["aliases"] + source["extra"].get(entity, [])
            if topic["section"] <= 2:
                phrase_list += [topic["title"]]
            free = {tokens(term): term.strip() for term in phrase_list if term.strip() and tokens(term) not in exclude}
            rules = [(key, label, ()) for key, label in free.items()]
            for term, anchors in source["context"].get(entity, []):
                rules.append((tokens(term), term, tuple(tokens(a) for a in anchors)))
            for key, label, anchors in rules:
                if key:
                    self.index[key[0]].append((key, entity, label, anchors))
                    self.rules[entity].append({"phrase": label, "title_requires_one_of": [" ".join(a) for a in anchors]})

    def find(self, title, persons, organizations):
        entities = defaultdict(set)
        title_tokens = tokens(title)
        for field, texts in (("title", (title_tokens,)), ("person", map(tokens, persons.split(";"))),
                             ("organization", map(tokens, organizations.split(";")))):
            for words in texts:
                for position, word in enumerate(words):
                    for alias, topic, label, anchors in self.index.get(word, ()):
                        if words[position:position + len(alias)] != alias:
                            continue
                        if anchors and (field != "title" or not any(contains(title_tokens, a) for a in anchors)):
                            continue
                        entities[topic].add((field, label))
        return entities, any(contains(title_tokens, cue) for cue in self.cues) if entities else False


def domain_options(host):
    parts = host.lower().strip(".").split(".")
    return (".".join(parts[i:]) for i in range(len(parts) - 1))


def source_maps(folder):
    reference = folder / "reference"
    files = [reference / "sources-2018.txt", reference / "affinity-2021.csv"]
    maps = [{}, {}]
    duplicates = set()
    with files[0].open(encoding="utf-8-sig", errors="replace") as stream:
        for line in stream:
            parts = line.rstrip("\r\n").split("\t")
            if len(parts) != 3 or not re.fullmatch(r"[A-Z]{2}", parts[1]):
                continue
            key, code, name = parts
            key = key.strip().lower()
            if key in maps[0] and maps[0][key][0] != code:
                duplicates.add(key)
            maps[0][key] = (code, name)
    for domain in duplicates:
        del maps[0][domain]
    names = {code: name for code, name in maps[0].values()}
    with files[1].open(encoding="utf-8-sig", errors="replace", newline="") as stream:
        prior = {}
        for row in csv.DictReader(stream):
            domain, code = row["domain"], row["countrycode"]
            if not re.fullmatch(r"[A-Z]{2}", code):
                continue
            try:
                count = int(row["cnt"])
            except ValueError:
                continue
            if domain not in prior:
                prior[domain] = (count, code)
            elif count > prior[domain][0]:
                prior[domain] = (count, code)
            elif count == prior[domain][0] and code != prior[domain][1]:
                prior[domain] = (count, UNKNOWN)
        maps[1] = {key: value[1] for key, value in prior.items() if value[1] != UNKNOWN}
    meta = []
    for i, (file, url) in enumerate(zip(files, [ISO_URL, AFFINITY_URL])):
        with file.open("rb") as stream:
            digest = hashlib.file_digest(stream, "sha256").hexdigest()
        meta.append({"file": file.name, "url": url, "sha256": digest, "entries": len(maps[i])})

    @lru_cache(maxsize=65536)
    def lookup(host):
        candidates = tuple(domain_options(host))
        domain1 = next((domain for domain in candidates if domain in maps[0]), "")
        domain2 = next((domain for domain in candidates if domain in maps[1]), "")
        return maps[0].get(domain1, (UNKNOWN, ""))[0], maps[1].get(domain2, UNKNOWN), domain1, domain2

    return lookup, names | {UNKNOWN: "Не определено", "ALL": "Все источники"}, meta


def verified_tone(field):
    if not field:
        return None, "missing"
    try:
        tone, pos, neg = map(float, field.split(",")[:3])
    except ValueError:
        return None, "invalid"
    if not all(map(math.isfinite, (tone, pos, neg))) or not (-100 <= tone <= 100 and 0 <= pos <= 100 and 0 <= neg <= 100):
        return None, "invalid"
    if not math.isclose(tone, pos - neg, abs_tol=0.000002):
        return None, "inconsistent"
    return tone, "ok"


def scan(folder, eligible, lexicon, lookup):
    first = {}
    candidates = {}
    inventory = []
    row_stats = Counter()
    for archive in eligible:
        file = folder / "archives" / archive["filename"]
        details = archive | {"rows": 0, "eligible_rows": 0, "matching_rows": 0, "bad_rows": 0}
        with file.open("rb") as stream:
            actual_hash = hashlib.file_digest(stream, "sha256").hexdigest()
        if actual_hash != archive.get("sha256"):
            raise ValueError(f"Контрольная сумма не совпадает: {file.name}")
        for row in read_gkg(file):
            details["rows"] += 1
            if len(row) != 27:
                details["bad_rows"] += 1
                continue
            if row[2] != "1":
                continue
            url = normalize_url(row[4])
            if not url:
                continue
            details["eligible_rows"] += 1
            tone, validity = verified_tone(row[15])
            row_stats["tone_" + validity] += 1
            if url not in first:
                domain = urlsplit(url).hostname or ""
                country, sensitivity, map_key, alternative_key = lookup(domain)
                first[url] = (archive["day"], archive["start_utc"], archive["stream"],
                              domain, country, sensitivity, map_key, alternative_key, tone)
            title_match = TITLE.search(row[26])
            title = html.unescape(title_match[1]).strip() if title_match else ""
            hits, memory_cue = lexicon.find(title, row[11], row[13])
            if not hits:
                continue
            details["matching_rows"] += 1
            if url not in candidates:
                candidates[url] = {"record": public_record(row, file.name), "evidence": defaultdict(set),
                                   "fields": defaultdict(set), "cues": set(), "score": tone, "stream": archive["stream"]}
            item = candidates[url]
            if item["score"] is None and tone is not None:
                item["score"] = tone
            for entity, triggers in hits.items():
                item["evidence"][entity].update(triggers)
                item["fields"][entity].add(file.name)
                if memory_cue:
                    item["cues"].add(entity)
        inventory.append(details)
        if len(inventory) % 20 == 0:
            print(f"Scanned {len(inventory)}/{len(eligible)} archives, {len(first)} distinct eligible URLs", flush=True)
    return first, candidates, inventory, row_stats


def coverage(manifest, folder, require_complete):
    rows = []
    slots = defaultdict(list)
    for planned in manifest["plans"]:
        details = manifest["files"].get(planned["filename"], {"status": "not_attempted"})
        file = folder / "archives" / planned["filename"]
        row = planned | details
        if row["status"] == "ok" and not file.is_file():
            row["status"] = "missing_local"
        slots[row["start_utc"]].append(row)
        rows.append(row)
    complete = {stamp for stamp, members in slots.items() if len(members) == 2 and all(r["status"] == "ok" for r in members)}
    for row in rows:
        row["eligible"] = row["start_utc"] in complete
    if require_complete and len(complete) * 2 != len(rows):
        raise ValueError(f"Готово {len(complete)} из {len(rows) // 2} пар архива. "
                         "Для промежуточного расчёта используйте --partial.")
    if not complete:
        raise ValueError("Ни одна пара архивов недоступна.")
    return rows, complete


def build_sample(first, candidates, inventory, topics):
    cards_for_entity = defaultdict(list)
    for topic in topics:
        cards_for_entity[topic["entity"]].append(topic["id"])
    articles, pair_rows, records = [], [], []
    for url, candidate in sorted(candidates.items()):
        record = candidate["record"]
        day, stamp, first_stream, domain, country, alt, map_key, alt_key, _ = first[url]
        doc_id = hashlib.sha256(url.encode()).hexdigest()[:24]
        language = record["language"]
        article = {
            "id": doc_id, "url": record["url"], "normalized_url": url, "title": record["title"], "domain": domain,
            "sourcecountry": country if country != UNKNOWN else "", "country_2021": alt if alt != UNKNOWN else "",
            "country_key_2018": map_key, "country_key_2021": alt_key, "tone": candidate["score"], "language": language,
            "first_day_utc": day, "first_slot_utc": stamp, "first_stream": first_stream, "first_match_archive": record["archive"],
            "first_match_utc": iso_timestamp(record["seendate"]), "story_candidate": story_key(record["title"]),
            "entity_count": len(candidate["evidence"]), "title_cue": bool(candidate["cues"]),
        }
        articles.append(article)
        records.append(record)
        for entity, matches in sorted(candidate["evidence"].items()):
            fields = sorted({field for field, _ in matches})
            evidence = " / ".join(f"{field}={label}" for field, label in sorted(matches))
            for card in cards_for_entity[entity]:
                pair_rows.append(article | {"topic_id": card, "entity_id": entity, "match_fields": ",".join(fields),
                                            "match_evidence": evidence, "match_archives": " ".join(sorted(candidate["fields"][entity])),
                                            "title_cue": entity in candidate["cues"]})
    dates = [(START + timedelta(days=i)).date().isoformat() for i in range(DAYS)]
    slots = {day: len({arc["start_utc"] for arc in inventory if arc["day"] == day}) for day in dates}
    return articles, pair_rows, records, dates, slots


def periods_for(day):
    point = date.fromisoformat(day)
    days_from_start = (point - START.date()).days
    return (("day", day), ("week", (START.date() + timedelta(days=7 * (days_from_start // 7))).isoformat()),
            ("all", START.date().isoformat()))


def tone_summary(values):
    if not values:
        return {"tone_n": 0, "tone_mean": None, "tone_median": None, "tone_low": None, "tone_high": None}
    return {"tone_n": len(values), "tone_mean": round(statistics.fmean(values), 8),
            "tone_median": round(statistics.median(values), 8), "tone_low": min(values), "tone_high": max(values)}


def aggregate(first, pairs, topics, dates, slots):
    denominator = Counter()
    alternate = Counter()
    available_slots = Counter()
    for day in dates:
        for length, period in periods_for(day):
            available_slots[length, period] += slots[day]
    for day, _, _, _, country, alt, *_ in first.values():
        for length, period in periods_for(day):
            denominator[length, period, "ALL"] += 1
            denominator[length, period, country] += 1
            alternate[length, period, "ALL"] += 1
            alternate[length, period, alt] += 1
    counts = Counter()
    scores = defaultdict(list)
    cards = defaultdict(list)
    for row in pairs:
        tid, day, country = row["topic_id"], row["first_day_utc"], row["sourcecountry"] or UNKNOWN
        cards[tid].append(row)
        for length, period in periods_for(day):
            for key in ("ALL", country):
                index = tid, length, period, key
                counts[index] += 1
                if row["tone"] is not None:
                    scores[index].append(row["tone"])
    summary, series, tone = [], [], []
    country_list = sorted({row["sourcecountry"] for row in pairs if row["sourcecountry"]})
    for topic in topics:
        tid = topic["id"]
        values = cards[tid]
        known = [row for row in values if row["sourcecountry"]]
        added = {
            "topic_id": tid, "title": topic["title"], "entity_id": topic["entity"], "section": topic["section"],
            "articles": len(values), "title_matches": sum("title" in row["match_fields"].split(",") for row in values),
            "title_cues": sum(row["title_cue"] for row in values), "country_known": len(known),
            "mapped_countries": len({row["sourcecountry"] for row in known}),
            "domains": len({row["domain"] for row in values}),
        }
        summary.append(added | tone_summary([row["tone"] for row in values if row["tone"] is not None]))
        for (length, period), slots_n in sorted(available_slots.items()):
            for country in ("ALL", UNKNOWN, *sorted(set(country_list) | set(topic["countries"]))):
                size = denominator[length, period, country]
                matched = counts[tid, length, period, country]
                if matched > size:
                    raise ValueError(f"Numerator exceeds denominator: {tid}/{length}/{period}/{country}")
                dimensions = {"topic_id": tid, "grain": length, "period_start_utc": period, "country_fips": country,
                              "paired_slots": slots_n, "matched_urls": matched if slots_n else None}
                series.append(dimensions | {"baseline_urls": size if slots_n else None,
                                            "share_pct": round(100 * matched / size, 10) if size else None})
                if country == "ALL" or matched:
                    measured = tone_summary(scores.get((tid, length, period, country), []))
                    tone.append(dimensions | measured | {"small_n": 0 < measured["tone_n"] < 5})
    return summary, series, tone, denominator, alternate


def review_selection(pairs, seed):
    """Reproducible unique-URL review, stratified by catalog section."""
    by_section = defaultdict(list)
    topics = {t["id"]: t["section"] for t in load_catalog()["topics"]}
    for row in pairs:
        by_section[topics[row["topic_id"]]].append(row)
    selected, seen = [], set()
    for section, rows in sorted(by_section.items()):
        ordered = sorted(rows, key=lambda a: hashlib.sha256(f"{seed}/{section}/{a['id']}".encode()).hexdigest())
        n = 0
        for item in ordered:
            if item["id"] in seen:
                continue
            seen.add(item["id"])
            selected.append({k: item[k] for k in ("topic_id", "id", "url", "title", "language", "match_evidence", "title_cue")}
                            | {"section": section, "decision": "", "note": ""})
            n += 1
            if n == 8:
                break
    return selected


def previous_release(folder):
    baseline = folder / "baseline" / "GDELT_Extended_Evidence.zip"
    if not baseline.is_file():
        return None, []
    with zipfile.ZipFile(baseline) as archive:
        old_stats = json.loads(archive.read("statistics.json"))
        old_cis = json.loads(archive.read("quality-summary.json"))["cis"]
        review = list(csv.DictReader(io.StringIO(archive.read("review.csv").decode("utf-8-sig"), newline="")))
    with baseline.open("rb") as stream:
        checksum = hashlib.file_digest(stream, "sha256").hexdigest()
    return {
        "run_id": old_stats["run_id"], "evidence_sha256": checksum, "paired_slots": old_stats["paired_slots"],
        "candidate_urls": old_stats["candidate_urls"], "baseline_urls": old_stats["baseline_urls"], "cis": old_cis,
    }, review


def snapshot(folder, topics, manifest, archive_stats, run_articles, run_pairs, card_stats, series, tone, denominator,
             alternate, mapped_names, map_meta, records, dates, slots, qa, lexicon, coverage_rows):
    start = dates[0]
    finished = utc_now()
    source = "GDELT GKG 2.1, стратифицированная 28-дневная выборка"
    signature = hashlib.sha256(manifest["seed"].encode())
    signature.update(json.dumps(lexicon.source, sort_keys=True, ensure_ascii=False).encode())
    for row in archive_stats + map_meta:
        signature.update(bytes.fromhex(row["sha256"]))
    run_id = signature.hexdigest()[:32]
    articles = [{k: row.get(k, "") for k in COLUMNS} | {
        "seen_utc": row["first_slot_utc"], "published_utc": "", "publication_time_source": "",
        "evidence": "GKG-метаданные", "url_occurrences": "", "match_fields": row["match_fields"],
        "country_method": "GDELT Geog Lookup 2018" if row["sourcecountry"] else "",
        "tone": row["tone"], "country_2021": row["country_2021"],
    } for row in run_pairs]
    geo = geography(records, archive_stats, source, len(run_articles))
    line = []
    country_rank = defaultdict(list)
    for row in series:
        if row["grain"] == "all" and row["country_fips"] not in (UNKNOWN, "ALL") and row["matched_urls"]:
            country_rank[row["topic_id"]].append((row["matched_urls"], row["country_fips"]))
    top = {tid: {code for _, code in sorted(rank, reverse=True)[:5]} for tid, rank in country_rank.items()}
    for row in series:
        tid, country = row["topic_id"], row["country_fips"]
        if row["grain"] == "day" and country == "ALL":
            line.append({"topic_id": tid, "mode": "GKGMetadata", "series": "Все источники",
                         "time_utc": row["period_start_utc"] + "T00:00:00+00:00", "value": row["matched_urls"],
                         "denominator": row["baseline_urls"], "global_share_pct": None})
        if row["grain"] == "week" and country in top.get(tid, ()):
            line.append({"topic_id": tid, "mode": "GKGCountryShare", "series": mapped_names.get(country, country),
                         "time_utc": row["period_start_utc"] + "T00:00:00+00:00", "value": row["share_pct"],
                         "denominator": row["baseline_urls"], "country_fips": country, "global_share_pct": None})
    for row in tone:
        if row["grain"] == "week" and row["country_fips"] == "ALL":
            line.append({"topic_id": row["topic_id"], "mode": "GKGTone", "series": "Все источники",
                         "time_utc": row["period_start_utc"] + "T00:00:00+00:00", "value": row["tone_mean"],
                         "denominator": row["tone_n"], "global_share_pct": None})
    observations = []
    for a in archive_stats:
        dt = datetime.fromisoformat(a["start_utc"])
        observations.append({"topic_id": "", "mode": "GKGMetadata", "url": a["url"], "start_utc": a["start_utc"],
                             "end_exclusive_utc": (dt + timedelta(minutes=15)).isoformat(), "row_count": a["matching_rows"],
                             "status": "ok", "origin": "archive", "response_sha256": a["sha256"], "archive_rows": a["rows"]})
    run = {"id": run_id, "label": "Расширенное исследование: 96 карточек, 28 дней", "source": source, "status": "ok",
           "created_utc": finished, "finished_utc": finished, "settings": {"start": start, "end": dates[-1],
            "profile": "archive", "modes": list(METRICS), "topic_ids": [t["id"] for t in topics], "countries": [],
            "language": "", "registry_version": load_catalog()["version"] + "/" + lexicon.source["version"]},
           "topics": [{"id": t["id"], "title": t["title"], "section": t["section"], "query": " / ".join(r["phrase"] for r in lexicon.rules[t["entity"]])}
                      for t in topics],
           "results": {s["topic_id"]: {"GKGMetadata": {"status": "ok" if s["articles"] else "empty", "records": s["articles"]},
                                       "GKGCountryShare": {"status": "ok" if s["country_known"] else "empty", "records": s["country_known"]},
                                       "GKGTone": {"status": "ok" if s["tone_n"] else "empty", "records": s["tone_n"]}} for s in card_stats},
           "articles": articles, "timeline": line, "observations": observations, "geography": geo, "archives": archive_stats}
    if folder.resolve() == DATA.resolve():
        save_run(ROOT / "data", run)

    by_day, by_section = [], []
    for day in dates:
        rows = [r for r in run_articles if r["first_day_utc"] == day]
        by_day.append({"day": day, "paired_slots": slots[day], "baseline_urls": denominator["day", day, "ALL"],
                       "candidate_urls": len(rows)})
    for section, title in enumerate(SECTIONS, 1):
        group = [s for s in card_stats if s["section"] == section]
        ids = {s["topic_id"] for s in group}
        unique = {r["id"]: r for r in run_pairs if r["topic_id"] in ids}
        by_section.append({"section": section, "title": title, "cards": len(group),
                           "positive_cards": sum(bool(s["articles"]) for s in group),
                           "pairs": sum(s["articles"] for s in group), "unique_urls": len(unique),
                           "mapped_urls": sum(bool(row["sourcecountry"]) for row in unique.values())})
    country_sensitivity = []
    for index in sorted(denominator.keys() | alternate.keys()):
        country_sensitivity.append({"grain": index[0], "period_utc": index[1], "country_fips": index[2],
                                    "baseline_2018": denominator[index], "baseline_2021": alternate[index]})
    compare = Counter((a["sourcecountry"] or UNKNOWN, a["country_2021"] or UNKNOWN) for a in run_articles)
    global_total = denominator["all", start, "ALL"]
    distinct_occurrences = sum(row["eligible_rows"] for row in archive_stats)
    filters = {t["id"]: {"entity": t["entity"], "title": t["title"], "rules": lexicon.rules[t["entity"]],
                         "country_presets": t["countries"]} for t in topics}
    comparison = [{"country_2018": a, "country_2021": b, "candidate_urls": number}
                  for (a, b), number in sorted(compare.items())]
    qa |= {
        "mapping_both_candidates": sum(n for (a, b), n in compare.items() if a != UNKNOWN and b != UNKNOWN),
        "mapping_equal_candidates": sum(n for (a, b), n in compare.items() if a == b and a != UNKNOWN),
        "mapping_2018_candidates": sum(bool(a["sourcecountry"]) for a in run_articles),
        "mapping_2021_candidates": sum(bool(a["country_2021"]) for a in run_articles),
        "mapping_2018_baseline": global_total - denominator["all", start, UNKNOWN],
        "mapping_2021_baseline": global_total - alternate["all", start, UNKNOWN],
    }
    reference, reference_review = previous_release(folder)
    if manifest.get("windows_per_stratum", 1) == 1:
        reference, reference_review = None, []
    if reference:
        current_matches = {(row["topic_id"], row["id"]) for row in run_pairs}
        complete = all(row["eligible"] for row in coverage_rows)
        if complete and not all((row["topic_id"], row["id"]) in current_matches for row in reference_review):
            raise ValueError("Размеченные документы предыдущего выпуска отсутствуют в расширенной выборке.")
        audit = [row for row in reference_review if (row["topic_id"], row["id"]) in current_matches]
    else:
        audit = review_selection(run_pairs, manifest["seed"])
    evaluated = {}
    evaluated_path = folder / "review-decisions.json"
    if evaluated_path.is_file() and not reference:
        evaluated = {(a["topic_id"], a["id"]): a for a in json.loads(evaluated_path.read_text(encoding="utf-8"))}
    evaluated_keys = {(a["topic_id"], a["id"]) for a in audit}
    audit = [row | evaluated.get((row["topic_id"], row["id"]), {}) for row in audit]
    assert set(evaluated) <= evaluated_keys, "The review belongs to a different candidate sample."
    stats = {
        "run_id": run_id, "produced_utc": finished, "period_start_utc": start, "period_end_utc": dates[-1],
        "seed": manifest["seed"], "planned_archives": len(coverage_rows), "planned_slots": len(coverage_rows) // 2,
        "windows_per_stratum": manifest.get("windows_per_stratum", 1),
        "received_archives": sum(row["status"] == "ok" for row in coverage_rows), "used_archives": len(archive_stats),
        "paired_slots": sum(slots.values()), "used_days": sum(bool(a) for a in slots.values()),
        "zip_bytes": sum(row["bytes"] for row in archive_stats), "input_rows": sum(a["rows"] for a in archive_stats),
        "eligible_row_occurrences": distinct_occurrences, "baseline_urls": global_total,
        "duplicates_removed": distinct_occurrences-global_total, "candidate_urls": len(run_articles), "pairs": len(run_pairs),
        "entity_matches": sum(r["entity_count"] for r in run_articles),
        "positive_cards": sum(bool(s["articles"]) for s in card_stats),
        "scored_candidates": sum(r["tone"] is not None for r in run_articles),
        "tones": tone_summary([r["tone"] for r in run_articles if r["tone"] is not None]),
        "title_cues": sum(r["title_cue"] for r in run_articles), "sections": by_section, "qa": qa,
        "national_sources": map_meta, "by_day": by_day, "geography_points": len(geo["features"]),
        "review_selected": len(audit), "review_completed": sum(bool(a["decision"]) for a in audit),
        "review_counts": dict(Counter(a["decision"] for a in audit if a["decision"])),
    }
    if reference:
        stats.update(reference_release=reference, review_run_id=reference["run_id"])
    stats_path = folder / "statistics.json"
    sources = [{"file": path.name, "results": json.loads(path.read_text(encoding="utf-8"))}
               for path in sorted((ROOT / "data").glob("extended-doc-*.json"))]
    coverage_out = [{k: v for k, v in row.items() if k != "history"} | {"attempts": len(row.get("history", []))} for row in coverage_rows]
    country_names = [{"fips": code, "label_2018": name} for code, name in sorted(mapped_names.items())]
    files = {
        "statistics.json": json_bytes(stats), "lexicon.json": json_bytes(filters), "doc_api_checks.json": json_bytes(sources),
        "archive_manifest.json": json_bytes(manifest), "mentions.geojson": json_bytes(geo), "run.json": json_bytes(run),
        "quality-summary.json": json_bytes(summarize(stats, run_articles, run_pairs, card_stats, country_sensitivity, audit)),
    }
    verification = folder / "independent-checks.json"
    if verification.is_file():
        validation = json.loads(verification.read_text(encoding="utf-8"))
        if validation.get("run_id") == run_id:
            files["independent-checks.json"] = json_bytes(validation)
    for name, rows in [("articles.csv", run_articles), ("matches.csv", run_pairs), ("cards.csv", card_stats),
                       ("country_series.csv", series), ("tone_series.csv", tone), ("country_baselines_2018_2021.csv", country_sensitivity),
                       ("country_lookup_comparison.csv", comparison), ("country_labels.csv", country_names),
                       ("archive_coverage.csv", coverage_out), ("archive_audit.csv", archive_stats), ("review.csv", audit)]:
        if rows:
            columns = tuple(dict.fromkeys(key for row in rows for key in row))
            files[name] = csv_bytes(rows, columns)
            if name in {"cards.csv", "review.csv", "country_series.csv", "tone_series.csv", "archive_coverage.csv"}:
                (folder / name).write_bytes(files[name])
    files["README.txt"] = (
        "GDELT GKG. Поиск по заголовкам и извлечённым именам и организациям, с опубликованными правилами.\n"
        "Страна — оценка по справочнику доменов GDELT 2018. Affinity 2021 — альтернативный географический фокус.\n"
        "Знаменатель — все уникальные URL выбранных парных архивов соответствующей страны и периода.\n"
        "Временная привязка — первый наблюдавшийся архив URL в рамках выборки. ALL включает неизвестные страны.\n"
        "Тональность — V2Tone целого материала. В расчёт входят только значения, прошедшие числовую проверку.\n"
        "Пустая доля означает отсутствующий знаменатель, 0 означает наблюдаемый ноль при ненулевом знаменателе.\n"
        "Повторы одного сюжета по разным URL могут оставаться. Строки разных карточек могут разделять URL.\n"
        "Нулевая карточка означает отсутствие совпадений правила в выборке.\n"
        "quality-summary.json содержит сопоставление выборки СНГ с исходным выпуском и агрегат СНГ без России.\n"
    ).encode("utf-8-sig")
    archive_path = folder / "GDELT_Extended_Evidence.zip"
    temporary = archive_path.with_name(archive_path.name + "." + uuid.uuid4().hex)
    try:
        with zipfile.ZipFile(temporary, "w", zipfile.ZIP_DEFLATED) as archive:
            for name, body in files.items():
                archive.writestr(name, body)
        temporary.replace(archive_path)
    finally:
        temporary.unlink(missing_ok=True)
    write_json(stats_path, stats)
    print(json.dumps({k: v for k, v in stats.items() if k not in {"sections", "by_day", "national_sources"}},
                     ensure_ascii=False), flush=True)
    return stats


def analyze(folder, partial=False):
    manifest = json.loads((folder / "archive-manifest.json").read_text(encoding="utf-8"))
    coverage_rows, _ = coverage(manifest, folder, require_complete=not partial)
    eligible = sorted([a for a in coverage_rows if a["eligible"]], key=lambda x: x["filename"])
    topics = load_catalog()["topics"]
    source = json.loads((ROOT / "extended_aliases.json").read_text(encoding="utf-8"))
    lookup, countries, source_metadata = source_maps(folder)
    lexicon = Lexicon(topics, source)
    first, candidates, inventory, qa = scan(folder, eligible, lexicon, lookup)
    articles, pairs, records, dates, slots = build_sample(first, candidates, inventory, topics)
    cards, series, tone, denom, alternate = aggregate(first, pairs, topics, dates, slots)
    qa["unique_eligible_tone_available"] = sum(row[-1] is not None for row in first.values())
    return snapshot(folder, topics, manifest, inventory, articles, pairs, cards, series, tone, denom, alternate,
                    countries, source_metadata, records, dates, slots, dict(qa), lexicon, coverage_rows)


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--data", type=Path, default=DATA)
    cli.add_argument("--partial", action="store_true", help="Allow a checkpoint before every planned archive has been tried.")
    args = cli.parse_args()
    analyze(args.data, args.partial)
