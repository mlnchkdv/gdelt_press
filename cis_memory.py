"""Search local GKG archives for coverage of public practices of historical memory."""

import argparse
import csv
import hashlib
import html
import io
import json
import re
import tempfile
import unicodedata
from collections import Counter
from datetime import date, datetime
from pathlib import Path
from statistics import fmean
from urllib.parse import urlsplit
from zipfile import ZIP_DEFLATED, ZipFile

from analyze_extended import DATA, TITLE, read_gkg, source_maps, verified_tone
from exports import csv_bytes, json_bytes
from gdelt_http import write_json
from quality_summary import CIS_COUNTRIES, FULLTEXT_CATEGORIES
from research import normalize_url

COUNTRIES = {code: name for code, name in CIS_COUNTRIES.items() if code != "RS"}
EVIDENCE = "GDELT_Extended_Evidence.zip"


def extract(folder, output):
    with ZipFile(folder / EVIDENCE) as evidence:
        base = json.loads(evidence.read("quality-summary.json"))
        archives = list(csv.DictReader(io.StringIO(evidence.read("archive_audit.csv").decode("utf-8-sig"))))
    lookup, _, _ = source_maps(folder)
    records = {}
    for number, archive in enumerate(archives, 1):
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
            country, _, _, _ = lookup(domain)
            if country not in COUNTRIES:
                continue
            if url not in records:
                records[url] = {
                    "id": hashlib.sha256(url.encode()).hexdigest()[:24], "url": row[4],
                    "country": country, "domain": domain, "observed": archive["day"],
                    "first_archive": path.name, "tone": verified_tone(row[15])[0], "titles": [],
                }
            title_match = TITLE.search(row[26])
            title = html.unescape(title_match[1]).strip() if title_match else ""
            titles = records[url]["titles"]
            if title and not any(existing["title"] == title for existing in titles):
                titles.append({"title": title, "archive": path.name})
        if number % 80 == 0:
            print(f"{number}/{len(archives)} архивов, {len(records)} URL СНГ", flush=True)
    expected = base["cis"]["without_russia"]["baseline"]
    if len(records) != expected:
        raise ValueError(f"Численность исходной совокупности {len(records)} вместо {expected}")
    write_json(output, {"run_id": base["run_id"], "archives": len(archives),
                        "rows": sorted(records.values(), key=lambda row: row["id"])})
    print(f"{len(archives)} архивов, {len(records)} URL СНГ", flush=True)


def normalize(title):
    title = unicodedata.normalize("NFKC", title).casefold().replace("ё", "е")
    for letter, replacement in zip("əı", "ei"):
        title = title.replace(letter, replacement)
    folded = []
    for letter in title:
        if unicodedata.name(letter, "").startswith("LATIN"):
            folded.append("".join(c for c in unicodedata.normalize("NFD", letter) if c.isalpha()))
        else:
            folded.append(letter)
    return " ".join(re.sub(r"[^\w]+|_", " ", "".join(folded)).split())


def phrase(pattern):
    return re.compile(r"\b(?:" + pattern + r")\b")


# Title terms only. Each pattern is a literal stem/phrase with explicit word boundaries.
DIRECT = phrase(
    r"историческ\w* памят\w*|политик\w* памяти|увековеч\w* памят\w*|почт\w* память|"
    r"минут\w* молчания|возлож\w* цвет\w*|возлож\w* вен\w*|"
    r"дань памяти|памяти (?:архитектора|писателя|художника|погибших|жертв)|"
    r"памят\w* .*оправдани\w* нацизм\w*|оправдани\w* нацизм\w* .*памят\w*|"
    r"commemorat\w*|historical memory|memory politics|lay\w* (?:a )?wreath\w*|"
    r"memorie istorica|ziua comemorarii|omagi\w*|depun\w* de flori|"
    r"tarixi yadda[sş]\w*|an[ıi]m gun\w*|xatiresi yad edil\w*|xatiresine hesr\w*|"
    r"հիշատակի օր\w*|հիշատակը հավերժ\w*|հիշատակին նվիրված|"
    r"ушанавал\w* памяц\w*|ушанава\w* памяць|"
    r"еске алу\w*|тағзым ет\w*|зерде күн\w*|"
    r"эскерүү\w*|эскеришти|"
    r"xotira va qadrlash|xotirasini yod et\w*|xotirasiga bag ishlan\w*|"
    r"ёдбуд\w*|гиромидошти хотира\w*|hatyra gun\w*"
)
MEMORIAL = phrase(
    r"памятник\w*|мемориал\w*|бюст\w*|обелиск\w*|памятн\w* доск\w*|"
    r"памятн\w* знак\w*|братск\w* могил\w*|помнік\w*|"
    r"memorial\w*|monument\w*|bust|commemorative plaque|placa comemorativa|"
    r"abide\w*|heykel\w*|xatire lovhes\w*|"
    r"հուշարձան\w*|հուշատախտակ\w*|կիսանդրի\w*|ескерткіш\w*|эстелик\w*|"
    r"yodgorlik\w*|haykal\w*|ёдгор\w*"
)
ACTION = phrase(
    r"откр\w*|восстанов\w*|реконстр\w*|реставр\w*|установ\w*|постав\w*|снес\w*|снос\w*|"
    r"демонтир\w*|демонтаж\w*|переимен\w*|перенес\w*|перенос\w*|"
    r"сохран\w*|увековеч\w*|оскверн\w*|предлож\w*|появ\w*|возвед\w*|"
    r"переда\w*|пополни\w*|передад\w*|оцифр\w*|рассекрет\w*|показ\w*|представ\w*|"
    r"завеща\w*|выставл\w*|вернул\w*|обнов\w*|сбер\w*|"
    r"unveil\w*|erect\w*|inaugur\w*|install\w*|restor\w*|renovat\w*|"
    r"remov\w*|demolish\w*|renam\w*|preserv\w*|display\w*|digitiz\w*|donat\w*|"
    r"dezvel\w*|amplas\w*|restaur\w*|demont\w*|renov\w*|ridica\w*|"
    r"ocroti\w*|evalu\w*|protecti\w*|"
    r"acil\w*|ucald\w*|berpa\w*|yarad\w*|qoyul\w*|"
    r"բաց\w*|վերականգն\w*|տեղադր\w*|տեղափոխ\w*|ашыл\w*|орнат\w*|қойыл\w*|"
    r"қалпына келтір\w*|ачыл\w*|орнот\w*|tiklan\w*|o childi|барқарор\w*"
)
ARCHIVE = phrase(
    r"архивн\w* документ\w*|историческ\w* документ\w*|историческ\w* архив\w*|"
    r"фонд историческ\w*|музейн\w* коллекц\w*|документ\w* военн\w* лет|"
    r"historical documents|archival documents|historical archive\w*|"
    r"documente de arhiva|documente istorice|arxiv sened\w*|tarixi sened\w*|"
    r"արխիվային փաստաթղթ\w*|архив құжат\w*|тарихи құжат\w*|arxiv hujjat\w*"
)
EXHIBIT = phrase(
    r"выставк\w*|экспозиц\w*|музе\w*|фотоархив\w*|exhibit\w*|museum\w*|"
    r"expoziti\w*|muze\w*|sergi\w*|muzey\w*|ցուցահանդես\w*|թանգարան\w*|"
    r"көрме\w*|көргөзмө\w*|muzey\w*|ko rgazma\w*|осорхона\w*|"
    r"мемориал\w*|متحف\w*|معرض\w*"
)
PAST = phrase(
    r"истори\w*|наследи\w*|архив\w*|сталин\w*|ссср|советск\w*|войн\w*|"
    r"репресси\w*|депортаци\w*|ветеран\w*|геноцид\w*|независимост\w*|"
    r"создани\w* .* парти\w*|основани\w* .* республик\w*|годовщин\w* партии|"
    r"victory day|independence|histor\w*|heritage|archive\w*|soviet|deport\w*|genocid\w*|"
    r"razboi\w*|patrimoni\w*|istor\w*|tarix\w*|muharibe\w*|sovet\w*|"
    r"պատմ\w*|ժառանգ\w*|եղեռն\w*|тарих\w*|мұра\w*|согуш\w*|meros\w*|soyqirim\w*|"
    r"прошл(?:ое|ого|ому|ом|ым)|артефакт\w*|التراث\w*|الارث\w*|الإرث\w*|"
    r"(?:18|19)\d\d"
)
CALENDAR = phrase(
    r"годовщин\w*|юбиле\w*|\d+ лети\w*|столети\w*|двухсотлети\w*|"
    r"день памяти|дню памяти|днем памяти|дня памяти|день победы|дню победы|день освобождения|дню освобождения|"
    r"anniversar\w*|centenar\w*|anivers\w*|ildonum\w*|il donum\w*|"
    r"տարելից\w*|жылдығ\w*|жылдыг\w*|yillig\w*|солаг\w*"
)
OBIT = phrase(
    r"умер\w*|скончал\w*|погиб\w*|некролог\w*|похорон\w*|"
    r"died|obituary|passed away|a decedat|a murit|inmormant\w*|vefat edib|մահացել է|қайтыс бол\w*"
)
HERITAGE_FORUM = phrase(
    r"(?:конференци\w*|форум\w*|чтени\w*) .* (?:наследи\w*|памяти)|"
    r"(?:conference|forum) .* (?:legacy|heritage)|"
    r"مؤتمر\w* .* الإرث|مؤتمر\w* .* التراث"
)
HERITAGE_ACTION = phrase(
    r"шелков\w* пут\w* .*архитектур\w*|silk road .*architectur\w*|"
    r"(?:юнеско|unesco) .*?(?:нематериальн\w* культурн\w* наследи\w*|intangible cultural heritage)|"
    r"(?:нематериальн\w* культурн\w* наследи\w*|intangible cultural heritage) .*?(?:юнеско|unesco)"
)


def title_hits(title):
    title = normalize(title)
    if not title:
        return []
    hits = []
    if DIRECT.search(title) and not OBIT.search(title):
        hits.append("commemoration")
    if MEMORIAL.search(title) and ACTION.search(title):
        hits.append("monument_action")
    if ARCHIVE.search(title) and ACTION.search(title):
        hits.append("archive_action")
    if (EXHIBIT.search(title) and PAST.search(title)) or HERITAGE_FORUM.search(title) or HERITAGE_ACTION.search(title):
        hits.append("public_history")
    if CALENDAR.search(title) and PAST.search(title):
        hits.append("anniversary")
    return hits


RULES = {
    "commemoration": "Явная формула коммеморации",
    "monument_action": "Памятник или мемориал и действие",
    "archive_action": "Исторический документ и действие",
    "public_history": "Музей, выставка, фотоархив, конференция или публичное сохранение наследия",
    "anniversary": "Памятная дата и исторический контекст",
}
PRIMARY = frozenset(("commemoration", "monument_action", "archive_action"))
VERSION = "cis-memory/1"


def candidates(index):
    rows = []
    for record in index["rows"]:
        variants = [{"title": item["title"], "archive": item["archive"],
                     "rules": hits} for item in record["titles"] if (hits := title_hits(item["title"]))]
        if not variants:
            continue
        best = min(variants, key=lambda item: (-len(PRIMARY.intersection(item["rules"])), -len(item["rules"])))
        rows.append({key: value for key, value in record.items() if key != "titles"}
                    | {"title": best["title"], "title_archive": best["archive"],
                       "rules": list(dict.fromkeys(code for item in variants for code in item["rules"]))})
    return rows


def turkmen_candidates(ledger, excluded, start, end):
    rows = {}
    for name, archive in sorted(ledger["archives"].items()):
        if archive["status"] != "ok":
            continue
        if not re.fullmatch(r"[a-f0-9]{64}", archive["sha256"]):
            raise ValueError(f"В журнале нет контрольной суммы {name}")
        for item in archive["records"]:
            url = normalize_url(item["url"])
            key = hashlib.sha256(url.encode()).hexdigest()[:24]
            observed = datetime.strptime(item["record_time"], "%Y%m%d%H%M%S").date().isoformat()
            if (not url or url != item["normalized_url"] or item["country"] != "TX"
                    or item["archive"] != name or not start <= observed <= end):
                raise ValueError(f"Некорректная дополнительная запись {item}")
            if key not in excluded:
                rows.setdefault(key, {
                    "id": key, "url": item["url"], "country": "TX", "domain": urlsplit(url).hostname,
                    "observed": observed, "first_archive": name, "tone": item["tone"], "title": item["title"],
                    "title_archive": name, "rules": ["turkmenistan_targeted"], "route": "targeted_gkg",
                    "gkg_record": item["record_id"], "country_method": item.get("country_method", "geog_2018"),
                })
    return list(rows.values())


def planning(folder, index_path, turkmen=False):
    index = json.loads(index_path.read_text(encoding="utf-8"))
    with ZipFile(folder / EVIDENCE) as evidence:
        base = json.loads(evidence.read("statistics.json"))
        previous = json.loads(evidence.read("cis-fulltext-review.json"))
    if index["run_id"] != base["run_id"] or previous["run_id"] != base["run_id"]:
        raise ValueError("Исходные данные относятся к разным запускам")
    old = {row["id"]: row for row in previous["rows"]}
    matched = [row | {"route": "balanced_gkg", "gkg_record": "", "country_method": "geog_2018"}
               for row in candidates(index)]
    start, end = base["period_start_utc"], base["period_end_utc"]
    ledger, doc_results, gal, frontpages = None, [], {}, {}
    balanced_hits = len(matched)
    if turkmen:
        ledger = json.loads((folder / "turkmenistan-gkg" / "ledger.json").read_text(encoding="utf-8"))
        doc_results = json.loads((folder / "turkmenistan-doc-search.json").read_text(encoding="utf-8"))
        gal_file = folder / "turkmenistan-gal" / "ledger.json"
        if gal_file.is_file():
            gal = json.loads(gal_file.read_text(encoding="utf-8"))
        frontpages_file = folder / "turkmenistan-gfg" / "ledger.json"
        if frontpages_file.is_file():
            frontpages = json.loads(frontpages_file.read_text(encoding="utf-8"))
        matched += turkmen_candidates(ledger, set(old) | {row["id"] for row in matched}, start, end)
    chosen = sorted((row for row in matched if row["id"] not in old),
                    key=lambda row: (row["country"], row["observed"], row["id"]))
    return {
        "run_id": base["run_id"], "version": VERSION,
        "rules": RULES | ({"turkmenistan_targeted": "Туркменские источники в дополнительных окнах GKG"} if ledger else {}),
        "from": start, "through": end, "archives": index["archives"], "balanced_hits": balanced_hits,
        "scanned": len(index["rows"]), "with_title": sum(bool(row["titles"]) for row in index["rows"]),
        "baseline_by_country": dict(Counter(row["country"] for row in index["rows"])),
        "prior_reviewed": len(old),
        "prior_core": sum(row["category"] == "memory_core" for row in old.values()),
        "prior_core_in_period": sum(row["category"] == "memory_core" and row["in_publication_window"]
                                    for row in old.values()),
        "prior_hits": [{"id": row["id"], "rules": row["rules"], "category": old[row["id"]]["category"],
                        "in_period": old[row["id"]]["in_publication_window"]}
                       for row in matched if row["id"] in old],
        "candidates": matched, "selection": chosen,
        "turkmen_ledger": ledger, "turkmen_doc": doc_results, "turkmen_gal": gal,
        "turkmen_frontpages": frontpages,
    }


REVIEW_TYPES = {code: label for code, (label, _) in FULLTEXT_CATEGORIES.items()} | {
    "unavailable": "Полный текст недоступен",
    "duplicate": "Перепечатка уже учтённого текста",
}
PRACTICES = {
    "remembrance": "Памятные даты и церемонии",
    "monuments": "Памятники, мемориалы и топонимы",
    "archives": "Сохранение и открытие источников",
    "exhibits": "Музейные и выставочные практики",
    "contestation": "Публичная интерпретация прошлого",
    "living_heritage": "Передача нематериального наследия",
}


def snapshot(plan, decisions):
    if (decisions["version"], decisions["run_id"]) != (plan["version"], plan["run_id"]):
        raise ValueError("Версия разметки не совпадает с версией поискового плана")
    notes = decisions["notes"]
    selection = plan["selection"]
    if {row["id"] for row in selection} != set(notes):
        raise ValueError("Разметка должна содержать решения ровно для всех отобранных URL")
    reviewed = []
    for row in selection:
        note = notes[row["id"]]
        published = note.get("published", "")
        if published:
            published = date.fromisoformat(published).isoformat()
        kind, reason = note["category"], note["reason"]
        places = note.get("places", [])
        if not set(places) <= COUNTRIES.keys() or not reason.strip() or not note["label"].strip():
            raise ValueError(f"Некорректная запись разметки {row['id']}")
        read_url = note.get("read_url", row["url"])
        if not normalize_url(read_url):
            raise ValueError(f"Некорректный адрес источника {read_url}")
        in_period = bool(published and plan["from"] <= published <= plan["through"])
        included = kind == "memory_core" and in_period and bool(places)
        practice = note.get("practice", "")
        duplicate_of = note.get("duplicate_of", "")
        if kind == "duplicate" and (duplicate_of not in notes or notes[duplicate_of]["category"] == "duplicate"):
            raise ValueError(f"Дубль ссылается на отсутствующее решение {row['id']}")
        if included and practice not in PRACTICES:
            raise ValueError(f"У включённого текста не указана практика {row['id']}")
        reviewed.append(row | {"country_label": COUNTRIES[row["country"]], "label": note["label"],
                               "read_url": read_url, "published": published, "category": kind,
                               "classification": REVIEW_TYPES[kind], "reason": reason, "places": places,
                               "practice": PRACTICES.get(practice, ""), "in_period": in_period, "included": included,
                               "duplicate_of": duplicate_of, "case_group": note.get("case_group", "")})
    accepted = [row for row in reviewed if row["included"]]
    country_rows = []
    for code, label in COUNTRIES.items():
        by_country = [row for row in reviewed if row["country"] == code]
        confirmed = [row for row in accepted if row["country"] == code]
        tones = [row["tone"] for row in confirmed if row["tone"] is not None]
        country_rows.append({
            "country": code, "label": label, "baseline": plan["baseline_by_country"].get(code, 0),
            "hits": sum(row["country"] == code for row in plan["candidates"]),
            "targeted_hits": sum(row["route"] == "targeted_gkg" for row in by_country),
            "reviewed": len(by_country), "read": sum(row["category"] != "unavailable" for row in by_country),
            "included": len(confirmed), "tone_n": len(tones), "tone_mean": fmean(tones) if tones else None,
            "placements": sum(code in row["places"] for row in accepted),
        })
    candidate_rows = [{key: value for key, value in row.items() if key != "tone"} | {"selected": row["id"] in notes}
                      for row in plan["candidates"]]
    tones = [row["tone"] for row in accepted if row["tone"] is not None]
    grouped = Counter(row["case_group"] for row in accepted if row["case_group"])
    summary = {
        "hits": len(candidate_rows), "read": sum(row["category"] != "unavailable" for row in reviewed),
        "reviewed": len(reviewed), "core": sum(row["category"] == "memory_core" for row in reviewed),
        "included": len(accepted), "source_countries": sum(row["included"] > 0 for row in country_rows),
        "practice_countries": sum(row["placements"] > 0 for row in country_rows),
        "all_in_period": len(accepted) + plan["prior_core_in_period"],
        "tone_n": len(tones), "tone_mean": fmean(tones) if tones else None,
        "categories": dict(Counter(row["category"] for row in reviewed)),
        "practices": dict(Counter(row["practice"] for row in accepted)),
        "related_cases": {label: count for label, count in grouped.items() if count > 1},
        "targeted_included": sum(row["route"] == "targeted_gkg" for row in accepted),
    }
    ledger, requests = plan["turkmen_ledger"], plan["turkmen_doc"]
    diversity = None
    if extra := decisions.get("diversity"):
        start = extra["doc_log_offset"]
        if not 0 <= start <= len(requests):
            raise ValueError("Неверная граница дополнительного прохода DOC")
        used = {normalize_url(row["read_url"]) for row in accepted}
        cases = []
        for item in extra["cases"]:
            published = date.fromisoformat(item["published"]).isoformat()
            normalized = normalize_url(item["url"])
            if not normalized or not plan["from"] <= published <= plan["through"]:
                raise ValueError(f"Внешняя публикация не прошла проверку: {item['url']}")
            if normalized not in used:
                cases.append(item)
        sources = {row["domain"] for row in accepted
                   if row["country"] == "TX" and row["domain"] != "newscentralasia.net"}
        new_requests = requests[start:]
        diversity = {
            "gkg_checked": sum(entry["status"] == "ok" and entry.get("search") == "other_publishers"
                               for entry in ledger["archives"].values()),
            "gal_checked": sum(entry["status"] == 200 for entry in plan["turkmen_gal"].values()),
            "frontpages_checked": sum(entry["status"] == 200 for entry in plan["turkmen_frontpages"].values()),
            "frontpages_empty": sum(entry.get("has_links") is False
                                    for entry in plan["turkmen_frontpages"].values()),
            "doc_attempts": sum(len(row["attempts"]) for row in new_requests),
            "doc_throttled": sum(attempt["http_status"] == 429 for row in new_requests for attempt in row["attempts"]),
            "doc_unusable": sum(row["status"] == "invalid_response" for row in new_requests),
            "publishers_added": len(sources),
            "period_count": sum(row["country"] == "TX" for row in accepted),
            "external_cases": cases,
            "title_scan": extra.get("title_scan"),
        }
    result = {key: value for key, value in plan.items() if key not in {"candidates", "selection"}} | {
        "summary": summary, "rows": reviewed, "countries": country_rows, "candidates": candidate_rows,
        "reviewed_on": decisions["reviewed_on"], "reviewer": decisions["reviewer"],
        "doc_api_requests": sum(len(request["attempts"]) for request in requests),
        "doc_http_429": sum(attempt["http_status"] == 429 for request in requests for attempt in request["attempts"]),
        "extra_archives": sum(entry["status"] == "ok" and entry["origin"] != "baseline"
                              for entry in ledger["archives"].values()) if ledger else 0,
        "external_case": decisions.get("external_case"),
        "turkmen_reviewed_on": decisions.get("turkmen_reviewed_on"),
        "turkmen_diversity": diversity,
    }
    if result["external_case"] and any(normalize_url(row["read_url"]) == normalize_url(result["external_case"]["url"])
                                       for row in accepted):
        result["external_case"] = None
    return result | {"release_id": hashlib.sha256(json_bytes(result)).hexdigest()[:16]}


REPORT_FILE = "cis-memory-search.json"
REVIEW_FILE = "cis-memory-search.csv"
CANDIDATES_FILE = "cis-memory-candidates.csv"
TURKMEN_GKG_FILE = "turkmenistan-gkg-audit.json"
TURKMEN_DOC_FILE = "turkmenistan-doc-search.json"
TURKMEN_GAL_FILE = "turkmenistan-gal-audit.json"
TURKMEN_GFG_FILE = "turkmenistan-gfg-audit.json"


def embed(evidence, result):
    def records(key):
        rows = [{field: ";".join(value) if isinstance(value, list) else value for field, value in row.items()}
                for row in result[key]]
        return csv_bytes(rows, tuple(rows[0]))
    replacements = {
        REPORT_FILE: json_bytes({key: value for key, value in result.items()
                                 if key not in {"candidates", "turkmen_ledger", "turkmen_doc", "turkmen_gal",
                                                "turkmen_frontpages"}}),
        REVIEW_FILE: records("rows"), CANDIDATES_FILE: records("candidates"),
    }
    if result["turkmen_ledger"]:
        replacements[TURKMEN_GKG_FILE] = json_bytes(result["turkmen_ledger"])
        replacements[TURKMEN_DOC_FILE] = json_bytes(result["turkmen_doc"])
    if result["turkmen_gal"]:
        replacements[TURKMEN_GAL_FILE] = json_bytes(result["turkmen_gal"])
    if result["turkmen_frontpages"]:
        replacements[TURKMEN_GFG_FILE] = json_bytes(result["turkmen_frontpages"])
    with tempfile.TemporaryDirectory(dir=evidence.parent) as temp:
        output = Path(temp) / evidence.name
        with ZipFile(evidence) as source, ZipFile(output, "w", ZIP_DEFLATED) as target:
            for name in source.namelist():
                if name not in replacements and name not in {TURKMEN_GKG_FILE, TURKMEN_DOC_FILE,
                                                             TURKMEN_GAL_FILE, TURKMEN_GFG_FILE}:
                    target.writestr(name, source.read(name))
            for name, value in replacements.items():
                target.writestr(name, value)
        output.replace(evidence)


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--data", type=Path, default=DATA)
    cli.add_argument("--evidence", type=Path, help="Override the ZIP written with --decisions.")
    steps = cli.add_mutually_exclusive_group(required=True)
    steps.add_argument("--extract", type=Path, metavar="OUT")
    steps.add_argument("--index", type=Path, metavar="INDEX")
    cli.add_argument("--plan", type=Path, metavar="OUT")
    cli.add_argument("--decisions", type=Path, metavar="JSON")
    cli.add_argument("--turkmen-decisions", type=Path, metavar="JSON")
    args = cli.parse_args()
    if args.extract:
        extract(args.data, args.extract)
    else:
        plan = planning(args.data, args.index, turkmen=bool(args.turkmen_decisions))
        if args.plan:
            write_json(args.plan, plan)
        if args.decisions:
            decisions = json.loads(args.decisions.read_text(encoding="utf-8-sig"))
            if args.turkmen_decisions:
                extra = json.loads(args.turkmen_decisions.read_text(encoding="utf-8-sig"))
                if (set(decisions["notes"]) & set(extra["notes"]) or extra["run_id"] != plan["run_id"]
                        or extra["version"] != plan["version"]):
                    raise ValueError("Разметка Туркменистана пересекается с исходной или относится к другому запуску")
                decisions["notes"].update(extra["notes"])
                decisions["turkmen_reviewed_on"] = date.fromisoformat(extra["reviewed_on"]).isoformat()
                decisions["diversity"] = extra.get("diversity")
            result = snapshot(plan, decisions)
            embed(args.evidence or args.data / EVIDENCE, result)
            print(json.dumps(result["summary"], ensure_ascii=False))
        elif not args.plan:
            cli.error("--index requires --plan or --decisions")

