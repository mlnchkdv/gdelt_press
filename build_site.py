"""Build a portable public edition of a verified GDELT study."""

import argparse
import csv
import hashlib
import html
import io
import json
import re
import statistics
import tempfile
import zipfile
from collections import Counter, defaultdict
from pathlib import Path
from urllib.parse import urlsplit

from catalog import ROOT, SECTIONS, load_catalog
from cis_memory import (CANDIDATES_FILE, COUNTRIES as MEMORY_COUNTRIES, REPORT_FILE, REVIEW_FILE, REVIEW_TYPES,
                        TURKMEN_DOC_FILE, TURKMEN_GAL_FILE, TURKMEN_GFG_FILE, TURKMEN_GKG_FILE)
from research_audit import AUDIT_FILE, BLIND_FILE, FOLLOWUP_FILE, NGRAM_FILE, SOURCE_FILE, STANCE_FILE
from research_validation import BLIND as PROBABILITY_BLIND, FILE as VALIDATION_FILE, FILES as VALIDATION_FILES
from followup_release import (BLIND as HOLDOUT_BLIND, EVENT_LABELS, FILE as RESEARCH_FOLLOWUP, FILES as RESEARCH_FOLLOWUP_FILES,
                              anniversary_totals)
from report_claims import evidence_rows
from study_addendum import FILE as ADDENDUM, FILES as ADDENDUM_FILES, LABELS_PERIODS
from quality_iteration import FILE as DICTIONARY_VALIDATION, FILES as DICTIONARY_FILES, SCENARIO_LABELS, STANCE_LABELS
from dictionary_revision_results import FILE as DICTIONARY_REVISION, FILES as DICTIONARY_REVISION_FILES
from fulltext_holdout_results import FILE as FULLTEXT_HOLDOUT, FILES as FULLTEXT_HOLDOUT_FILES, ROUTES as FULLTEXT_ROUTES
from expanded_fulltext_results import FILE as EXPANDED_FULLTEXT, FILES as EXPANDED_FULLTEXT_FILES
from fulltext_rules_results import FILE as RULES_VALIDATION, FILES as RULES_FILES, ROUTES as RULES_ROUTES
from semantic_results import FILE as SEMANTIC_VALIDATION, FILES as SEMANTIC_FILES, ROUTES as SEMANTIC_ROUTES

SOURCE = ROOT / "public"
EVIDENCE = ROOT / "data/extended/GDELT_Extended_Evidence.zip"
REPORT = ROOT / "GDELT_Historical_Memory_Report.docx"
DEFAULT_OUTPUT = ROOT / "dist/gdelt-site"
COUNTRIES = {
    "ALL": "Все страны", "??": "Страна не определена", "US": "США", "IN": "Индия",
    "UK": "Великобритания", "GM": "Германия", "GR": "Греция", "BU": "Болгария",
    "AS": "Австралия", "CA": "Канада", "CI": "Чили", "SP": "Испания",
    "CH": "Китай", "BR": "Бразилия", "JA": "Япония", "MX": "Мексика",
}
RU_MONTHS = ("января", "февраля", "марта", "апреля", "мая", "июня", "июля", "августа",
             "сентября", "октября", "ноября", "декабря")
RU_SHORT_MONTHS = ("янв.", "февр.", "мар.", "апр.", "мая", "июня", "июля", "авг.", "сент.", "окт.", "нояб.", "дек.")


def json_bytes(data):
    return (json.dumps(data, ensure_ascii=False, separators=(",", ":"), allow_nan=False) + "\n").encode("utf-8")


def read_csv(archive, name):
    stream = archive.open(name)
    with io.TextIOWrapper(stream, encoding="utf-8-sig", newline="") as reader:
        yield from csv.DictReader(reader)


def optional_int(value):
    return int(value) if value != "" else None


def safe_url(value):
    parts = urlsplit(value)
    return value if parts.scheme in {"http", "https"} and parts.hostname and not (parts.username or parts.password) else ""


def date_label(iso, short=False):
    _, month, day = map(int, iso.split("-"))
    months = RU_SHORT_MONTHS if short else RU_MONTHS
    return f"{day} {months[month-1]}"


def digits(number):
    return f"{number:,}".replace(",", " ")


def fmt(value, precision=2):
    return f"{value:.{precision}f}".replace(".", ",").replace("-", "−") if value is not None else "—"


def pct(count, denominator, precision=1):
    return fmt(count * 100 / denominator, precision) + " %" if denominator else "—"


def terrain(archive, identifiers):
    features = json.loads(archive.read("mentions.geojson"))["features"]
    points = []
    for feature in features:
        properties = feature["properties"]
        keys = sorted({identifiers[url] for url in properties["article_urls"] if url in identifiers})
        if keys:
            lon, lat = feature["geometry"]["coordinates"]
            points.append([properties["name"], properties["country"], lon, lat, keys])
    return points


def checks(archive):
    labels = {"TimelineSourceCountry": "Страновой ряд", "TimelineTone": "Тональность"}
    mode_keys = {"TimelineSourceCountry": "country", "TimelineTone": "tone"}
    controls = []
    for group in json.loads(archive.read("doc_api_checks.json")):
        for result in group["results"]:
            request = result["request"]
            timeline = (result.get("payload") or {}).get("timeline") or []
            point_count = sum(len(series["data"]) for series in timeline)
            controls.append({
                "query": request["query"], "mode": labels.get(result["mode"], result["mode"]),
                "metric": mode_keys.get(result["mode"], ""), "status": result["status"],
                "start": request["startdatetime"][:8], "end": request["enddatetime"][:8],
                "series": len(timeline), "points": point_count,
            })
    return controls


def assemble(archive):
    stats = json.loads(archive.read("statistics.json"))
    validated = json.loads(archive.read("independent-checks.json"))
    quality = json.loads(archive.read("quality-summary.json"))
    fulltext = json.loads(archive.read("cis-fulltext-review.json")) if "cis-fulltext-review.json" in archive.namelist() else None
    if validated["run_id"] != stats["run_id"] or validated["baseline_urls"] != stats["baseline_urls"]:
        raise ValueError("Проверка относится к другому исследовательскому запуску.")
    if (quality["run_id"] != stats["run_id"] or quality["tone"]["url_count"] != stats["scored_candidates"]
            or quality["selection"]["entity_url_pairs"] != stats["entity_matches"]):
        raise ValueError("Анализ устойчивости относится к другому исследовательскому запуску.")
    if fulltext and (fulltext["run_id"] != stats["run_id"]
                     or fulltext["summary"] != quality["cis"].get("fulltext")
                     or len(fulltext["rows"]) != quality["cis"]["without_russia"]["candidates"]):
        raise ValueError("Полнотекстовая проверка расходится с исследовательским корпусом.")

    daily = stats["by_day"]
    days = [row["day"] for row in daily]
    weeks = [days[i] for i in range(0, len(days), 7)]
    interval_index = {kind: {value: i for i, value in enumerate(periods)}
                      for kind, periods in (("day", days), ("week", weeks))}
    dates = {
        "day": [{"start": row["day"], "end": row["day"], "slots": row["paired_slots"]} for row in daily],
        "week": [{"start": rows[0]["day"], "end": rows[-1]["day"], "slots": sum(row["paired_slots"] for row in rows)}
                 for i in range(0, len(days), 7) if (rows := daily[i:i + 7])],
    }

    labels = {row["fips"]: row["label_2018"] for row in read_csv(archive, "country_labels.csv")}
    registry = load_catalog()
    labels.update(registry["countries"])
    labels.update(COUNTRIES)
    denominators = defaultdict(lambda: {"day": [0] * len(days), "week": [0] * len(weeks), "all": 0})
    for row in read_csv(archive, "country_baselines_2018_2021.csv"):
        grain, code = row["grain"], row["country_fips"]
        value = int(row["baseline_2018"])
        if grain == "all":
            denominators[code]["all"] = value
        elif grain in interval_index:
            denominators[code][grain][interval_index[grain][row["period_utc"]]] = value
    if denominators["ALL"]["all"] != stats["baseline_urls"]:
        raise ValueError("Общий знаменатель не совпадает с паспортом.")
    if sum(value["all"] for code, value in denominators.items() if code != "ALL") != stats["baseline_urls"]:
        raise ValueError("Страновые знаменатели не образуют общую базовую выборку.")
    for code, series in denominators.items():
        if any(sum(series[grain]) != series["all"] for grain in ("day", "week")):
            raise ValueError(f"Временные знаменатели не сходятся для {code}.")
    cis = quality["cis"]
    regions = {
        cis["code"]: {"label": cis["label"], "members": cis["members"], "baseline": cis["total"]["baseline"]},
        "CIS9": {"label": "СНГ без России", "members": [code for code in cis["members"] if code != "RS"],
                 "baseline": cis["without_russia"]["baseline"]},
    }
    for region, profile in regions.items():
        target = denominators[region]
        for code in profile["members"]:
            source = denominators[code]
            target["all"] += source["all"]
            for grain in ("day", "week"):
                target[grain] = [left + right for left, right in zip(target[grain], source[grain])]
        if target["all"] != profile["baseline"]:
            raise ValueError("Знаменатель регионального слоя не совпадает с аудитом.")

    by_id = {}
    for row in read_csv(archive, "cards.csv"):
        key = row["topic_id"]
        if not re.fullmatch(r"[a-z0-9-]+", key) or key in by_id:
            raise ValueError(f"Некорректный идентификатор карточки {key}.")
        by_id[key] = {"id": key, "title": row["title"], "section": int(row["section"]), "entity": row["entity_id"],
                      "matches": int(row["articles"]), "scored": int(row["tone_n"]), "tone": float(row["tone_mean"]) if row["tone_mean"] else None,
                      "country_known": int(row["country_known"]), "title_matches": int(row["title_matches"])}
    if len(by_id) != validated["cards"] or {key for key in by_id} != {topic["id"] for topic in registry["topics"]}:
        raise ValueError("Состав карточек расходится с реестром или независимой проверкой.")
    if len(by_id) != 96 or sum(card["matches"] for card in by_id.values()) != stats["pairs"]:
        raise ValueError("Число карточек или связей расходится с паспортом запуска.")
    if sum(card["matches"] > 0 for card in by_id.values()) != stats["positive_cards"]:
        raise ValueError("Охват карточек не совпадает с паспортом.")

    details = {key: {"count": {}, "tone": {}, "articles": []} for key in by_id}
    for row in read_csv(archive, "country_series.csv"):
        grain, code = row["grain"], row["country_fips"]
        if grain not in interval_index:
            continue
        slot = interval_index[grain][row["period_start_utc"]]
        base = optional_int(row["baseline_urls"])
        observed = denominators[code][grain][slot] if dates[grain][slot]["slots"] else None
        count = optional_int(row["matched_urls"])
        if base != observed or (count is not None and (base is None or not 0 <= count <= base)):
            raise ValueError(f"Некорректный знаменатель {row['topic_id']}/{code}/{grain}.")
        if count:
            series = details[row["topic_id"]]["count"].setdefault(code, {}).setdefault(grain, {})
            series[str(slot)] = count
    for row in read_csv(archive, "tone_series.csv"):
        grain, code = row["grain"], row["country_fips"]
        scored = int(row["tone_n"])
        if grain not in interval_index or not scored:
            continue
        slot = interval_index[grain][row["period_start_utc"]]
        mean = float(row["tone_mean"])
        candidate_count = details[row["topic_id"]]["count"].get(code, {}).get(grain, {}).get(str(slot), 0)
        if scored > candidate_count or not -100 <= mean <= 100:
            raise ValueError("Ряд тональности расходится с числом кандидатов или диапазоном GDELT.")
        details[row["topic_id"]]["tone"].setdefault(code, {}).setdefault(grain, {})[str(slot)] = [scored, mean]

    identifiers = {}
    for row in read_csv(archive, "matches.csv"):
        identifiers[row["normalized_url"]] = row["id"]
        topic = details[row["topic_id"]]
        topic["articles"].append({
            "id": row["id"], "title": row["title"], "url": safe_url(row["url"]), "domain": row["domain"],
            "country": row["sourcecountry"] or "??", "language": row["language"], "day": row["first_day_utc"],
            "tone": float(row["tone"]) if row["tone"] else None, "fields": row["match_fields"].split(","),
        })
    for key, detail in details.items():
        rows = detail["articles"]
        unique_articles = {row["id"] for row in rows}
        if len(rows) != len(unique_articles) or len(rows) != by_id[key]["matches"]:
            raise ValueError(f"Число статей карточки {key} не совпадает с паспортом.")
        rows.sort(key=lambda row: (row["day"], row["title"]), reverse=True)
        article_days = Counter((row["country"], row["day"]) for row in rows)
        article_days.update(("ALL", row["day"]) for row in rows)
        for code, country in detail["count"].items():
            for slot, count in country.get("day", {}).items():
                if article_days[code, days[int(slot)]] != count:
                    raise ValueError(f"Ряд карточки {key} расходится с её публикациями.")
        if sum(detail["count"].get("ALL", {}).get("day", {}).values()) != len(rows):
            raise ValueError(f"Дневной ряд не покрывает публикации {key}.")
        # Regional coverage uses document-level scores, without rounding per-country means.
        for region, profile in regions.items():
            members = set(profile["members"])
            grouped = {"day": defaultdict(list), "week": defaultdict(list)}
            for row in rows:
                if row["country"] in members:
                    slot = interval_index["day"][row["day"]]
                    grouped["day"][slot].append(row)
                    grouped["week"][slot // 7].append(row)
            for grain, periods in grouped.items():
                for slot, regional_rows in periods.items():
                    if len(regional_rows) > denominators[region][grain][slot]:
                        raise ValueError(f"Числитель регионального слоя превышает базу для {key}.")
                    detail["count"].setdefault(region, {}).setdefault(grain, {})[str(slot)] = len(regional_rows)
                    scores = [row["tone"] for row in regional_rows if row["tone"] is not None]
                    if scores:
                        detail["tone"].setdefault(region, {}).setdefault(grain, {})[str(slot)] = [len(scores), statistics.fmean(scores)]
    if len(set(identifiers.values())) != stats["candidate_urls"]:
        raise ValueError("Число уникальных URL расходится с паспортом.")

    labels.update({code: profile["label"] for code, profile in regions.items()})
    selected_countries = [{"code": key, "label": labels.get(key, key), "baseline": series["all"]}
                          for key, series in denominators.items()
                          if series["all"] > 0 or key in ({"ALL", "??"} | regions.keys() | set(cis["members"]))]
    selected_countries.sort(key=lambda country: ({"ALL": 0, "CIS9": 1, "CIS": 2, "??": 3}.get(country["code"], 4),
                                                  country["label"].casefold()))
    archive_inventory = json.loads(archive.read("archive_manifest.json"))
    if archive_inventory["seed"] != stats["seed"]:
        raise ValueError("Список архивов относится к другому плану.")
    metadata = {
        "version": stats["run_id"], "period": {"from": days[0], "to": days[-1]}, "dates": dates,
        "sections": list(SECTIONS), "countries": selected_countries, "baselines": dict(denominators),
        "cards": list(by_id.values()), "statistics": stats, "checks": validated, "quality": quality, "regions": regions,
    }
    return metadata, details, terrain(archive, identifiers), checks(archive), fulltext


def table(headers, rows, label):
    def cell(value):
        return html.escape(str(value))
    head = "".join(f'<th scope="col">{cell(name)}</th>' for name in headers)
    body = "".join("<tr>" + "".join(f"<td>{cell(value)}</td>" for value in row) + "</tr>" for row in rows)
    return f'<div class="table-wrap" tabindex="0" role="region" aria-label="{cell(label)}"><table><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table></div>'


def fulltext_html(audit):
    summary = audit["summary"]
    categories = summary["categories"]
    core = next(row for row in categories if row["code"] == "memory_core")

    def item(row, show_class=True):
        title = html.escape(row["label"])
        source = html.escape(safe_url(row["read_url"]), quote=True)
        date_note = ("" if row["in_publication_window"]
                     else f' · вне периода публикации, отмечено GDELT {date_label(row["first_observed_utc"])}'
                          f' {row["first_observed_utc"][:4]}')
        description = (f'{row["country_label"]} · {date_label(row["published"])} {row["published"][:4]}{date_note}'
                       + (f' · {row["classification"]}' if show_class else ""))
        return (f'<li><a href="{source}">{title}</a>'
                f'<p class="source-note">{html.escape(description)}</p><p>{html.escape(row["reason"])}</p></li>')

    return template(SOURCE / "cis-fulltext.html", {
        "AUDIT_N": digits(summary["reviewed"]), "AUDIT_PERIOD_N": digits(summary["published_in_period"]),
        "AUDIT_CENTRAL": digits(core["count"]), "AUDIT_CENTRAL_PERIOD": digits(core["in_period"]),
        "AUDIT_CATEGORY_TABLE": table(("Решение", "Все тексты", "Опубликовано в периоде", "Критерий"),
                                     [(row["label"], row["count"], row["in_period"], row["rule"]) for row in categories],
                                     "Полнотекстовая разметка по типам"),
        "AUDIT_CASES": "".join(item(row, show_class=False) for row in audit["rows"] if row["category"] == "memory_core"),
        "AUDIT_ROWS": "".join(item(row) for row in audit["rows"]),
    })


def focused_html(focused):
    s = focused["summary"]

    def item(row):
        source = html.escape(safe_url(row["read_url"]), quote=True)
        place = ", ".join(MEMORY_COUNTRIES[code] for code in row["places"])
        parts = [row["country_label"], row["published"] or "Дата не подтверждена", row["classification"]]
        if place:
            parts.append(place)
        if row["included"]:
            parts.append(row["practice"])
        if row.get("route") == "targeted_gkg":
            parts.append(f"GKG {row['title_archive']}")
        return (f'<li><a href="{source}">{html.escape(row["label"])}</a>'
                f'<p class="source-note">{html.escape(" · ".join(parts))}</p>'
                f'<p>{html.escape(row["reason"])}</p></li>')

    external = ""
    if extra := focused.get("external_case"):
        source = html.escape(safe_url(extra["url"]), quote=True)
        reference = html.escape(safe_url(extra["reference"]), quote=True)
        external = (f'<h3>Туркменистан. Проверка пробела в архивном отборе</h3>'
                    f'<p><a href="{source}">{html.escape(extra["label"])}</a> ({html.escape(extra["published"])}). '
                    f'{html.escape(extra["reason"])} Внешний пример вне подсчётов GKG. '
                    f'<a href="{reference}">Список ЮНЕСКО</a>.</p>')
    if focused.get("extra_archives"):
        external = (
            '<h3>Туркменистан. Дополнительные окна GKG</h3>'
            f'<p>Ответов DOC ArtList с HTTP 429 — {focused["doc_http_429"]}. '
            f'Для добора проверено {focused["extra_archives"]} дополнительных архивов GKG. '
            f'По полным текстам и датам в корпус включено {s["targeted_included"]} публикаций. '
            'В страновой таблице число после плюса показывает кандидатов из этих окон. '
            f'<a href="downloads/{TURKMEN_GKG_FILE}" download>Журнал окон GKG</a> · '
            f'<a href="downloads/{TURKMEN_DOC_FILE}" download>Ответы DOC API</a>.</p>'
        )
    diversity = ""
    if review := focused.get("turkmen_diversity"):
        items = "".join(
            f'<li><a href="{html.escape(safe_url(case["url"]), quote=True)}">{html.escape(case["label"])}</a>'
            f'<p class="source-note">{html.escape(case["outlet"])} · {html.escape(case["published"])}</p>'
            f'<p>{html.escape(case["reason"])}</p></li>' for case in review["external_cases"]
        )
        outcome = (f'В корпус добавлены публикации {review["publishers_added"]} других изданий.'
                   if review["publishers_added"] else
                   f'Новых подходящих записей других изданий в проверенных файлах и ответах GDELT не найдено. '
                   f'По Туркменистану подтверждено {review["period_count"]} текста News Central Asia об одной традиции.')
        scan = review.get("title_scan")
        title_check = (f'<p>Отдельно проверены заголовки в {scan["archives"]} локальных файлах GKG. '
                       f'Совпадений по географии и теме — {len(scan["matches"])}.</p>' if scan else "")
        diversity = (
            '<h3>Туркменистан. Проверка других изданий</h3>'
            f'<p>Проверено {review["gkg_checked"]} файлов GKG, {review["gal_checked"]} файлов GDELT Article List '
            f'и {review["frontpages_checked"]} снимков ссылок с главных страниц. '
            f'Из {review["doc_attempts"]} новых запросов DOC API {review["doc_throttled"]} вернули HTTP 429. '
            f'Ответов с HTTP 200 и без списка статей — {review["doc_unusable"]}. {outcome}'
            f' <a href="downloads/{TURKMEN_GAL_FILE}" download>Журнал GDELT Article List</a> · '
            f'<a href="downloads/{TURKMEN_GFG_FILE}" download>Журнал GDELT Frontpage Graph</a>.</p>'
            + title_check
            + ('<p>Полные тексты у издателей прочитаны. Для включения этих публикаций в корпус требуется запись GDELT.</p>'
               f'<ul class="finding-list">{items}</ul>' if items else '')
        )

    return template(SOURCE / "cis-memory-search.html", {
        "SEARCH_SCANNED": digits(focused["scanned"]), "SEARCH_TITLED": digits(focused["with_title"]),
        "SEARCH_ARCHIVES": digits(focused["archives"]), "SEARCH_HITS": digits(s["hits"]),
        "SEARCH_READ": digits(s["read"]), "SEARCH_SELECTED": digits(s["reviewed"]),
        "SEARCH_CORE": digits(s["included"]), "SEARCH_TOTAL": digits(s["all_in_period"]),
        "SEARCH_EXTERNAL": external, "SEARCH_DIVERSITY": diversity,
        "SEARCH_COUNTRIES": table(("Страна", "База URL", "Кандидаты", "Отобрано", "Прочитано",
                                   "В корпусе", "Практика"),
                                  [(row["label"], digits(row["baseline"]),
                                    f"{row['hits']-row.get('targeted_hits', 0)} + {row['targeted_hits']}"
                                    if row.get("targeted_hits") else row["hits"], row["reviewed"],
                                    row["read"], row["included"], row["placements"]) for row in focused["countries"]],
                                  "Результаты целевого поиска по странам"),
        "SEARCH_METHOD": "".join(f'<li>{html.escape(label)}</li>' for label in focused["rules"].values()),
        "SEARCH_PRACTICES": "".join(f'<li>{html.escape(label)} · {count}</li>'
                                    for label, count in sorted(s["practices"].items(),
                                                               key=lambda item: (-item[1], item[0]))),
        "SEARCH_RELATED": "".join(f'<p>{html.escape(label)} фигурирует в {count} разных текстах. '
                                  'Единица счёта — публикация.</p>' for label, count in s["related_cases"].items()),
        "SEARCH_TONE": fmt(s["tone_mean"]), "SEARCH_TONE_N": digits(s["tone_n"]),
        "SEARCH_DECISIONS": table(("Основное содержание", "URL"),
                                  [(REVIEW_TYPES[key], count) for key, count in s["categories"].items()],
                                  "Решения по новым кандидатам"),
        "SEARCH_CASES": "".join(item(row) for row in focused["rows"] if row["included"]),
        "SEARCH_ROWS": "".join(item(row) for row in focused["rows"] if not row["included"]),
        "SEARCH_VERSION": html.escape(focused["version"]), "SEARCH_RELEASE": html.escape(focused["release_id"]),
    })


def summary_html(metadata, details, doc_controls, fulltext=None, focused=None):
    stat = metadata["statistics"]
    controls = [row for row in doc_controls if row["points"]]
    statuses = Counter(row["status"] for row in doc_controls)
    day_count = len(metadata["dates"]["day"])
    days = stat["by_day"]
    weekly = [(metadata["dates"]["week"][i // 7]["start"], sum(d["paired_slots"] for d in days[i:i + 7]),
               sum(d["baseline_urls"] for d in days[i:i + 7]), sum(d["candidate_urls"] for d in days[i:i + 7]))
              for i in range(0, day_count, 7)]
    highest = max(row[3] for row in weekly) or 1
    bars = "".join(f'<li><span>{date_label(start, short=True)}</span><span class="bar-track">'
                   f'<span style="width:{count / highest * 100:.3f}%"></span></span><strong>{digits(count)}</strong></li>'
                   for start, _, _, count in weekly)
    section_rows = [(s["title"], f'{s["positive_cards"]} из {s["cards"]}', digits(s["unique_urls"])) for s in stat["sections"]]
    ranked = sorted({c["entity"]: c for c in reversed(metadata["cards"])}.values(),
                    key=lambda card: (-card["matches"], card["title"]))
    top = "".join(f'<li><a href="explore.html?topic={card["id"]}">{html.escape(card["title"])}</a>'
                  f'<strong>{digits(card["matches"])}</strong></li>' for card in ranked[:5] if card["matches"])
    seen = set()
    countries = Counter()
    for topic in details.values():
        for item in topic["articles"]:
            if item["id"] not in seen:
                seen.add(item["id"])
                countries[item["country"]] += 1
    country_label = {country["code"]: country["label"] for country in metadata["countries"]}
    shown = [code for code, _ in countries.most_common(9) if code != "??"] + ["??"]
    report_countries = [
        (country_label.get(code, code), digits(countries[code]), digits(metadata["baselines"][code]["all"]),
         pct(countries[code], metadata["baselines"][code]["all"], 4)) for code in shown if code in metadata["baselines"]
    ]
    words = stat["review_counts"]
    tone = stat["tones"]
    raw_tone = [row for row in controls if row["metric"] == "tone"]
    raw_country = [row for row in controls if row["metric"] == "country"]
    period = metadata["period"]
    qa = stat["qa"]
    holodomor = details.get("iii-15", {"articles": [], "count": {}})
    week_counts = holodomor["count"].get("ALL", {}).get("week", {})
    if week_counts:
        week_index, peak = max(week_counts.items(), key=lambda item: item[1])
        selected = metadata["dates"]["week"][int(week_index)]
        case_summary = (f'По Голодомору найдено {digits(len(holodomor["articles"]))} публикаций. '
                        f'{digits(peak)} пришлись на неделю с {date_label(selected["start"])} '
                        f'по {date_label(selected["end"])}. Срез позволяет перейти от временного ряда к заголовкам и источникам.')
    else:
        case_summary = "Дневные и недельные ряды показывают наблюдаемую динамику внутри выбранных архивных окон."
    leading = [code for code, _ in countries.most_common() if code != "??"][:2]
    comparison = [f'{country_label[code]} — {digits(countries[code])} из {digits(metadata["baselines"][code]["all"])} URL '
                  f'({pct(countries[code], metadata["baselines"][code]["all"], 4)})' for code in leading]
    comparison_summary = ". ".join(comparison) + "." if comparison else "Для этого периода доступны оценочные страновые срезы."
    quality = metadata["quality"]
    coverage, selection, sensitivity = (quality[key] for key in ("coverage", "selection", "tone"))
    geographic_rows = [
        (country_label.get(row["code"], row["code"]),
         f'{digits(row["n_2018"])} / {digits(row["base_2018"])}', pct(row["n_2018"], row["base_2018"], 4),
         f'{digits(row["n_2021"])} / {digits(row["base_2021"])}', pct(row["n_2021"], row["base_2021"], 4))
        for row in quality["countries"]["rows"] if row["code"] in {"US", "RS", "IN", "UP"}
    ]
    cis = quality["cis"]
    russia = next(row for row in cis["countries"] if row["code"] == "RS")
    focus = cis["without_russia"]
    compare = cis.get("reference")
    cis_reference = ""
    if compare:
        old = compare["without_russia"]
        cis_reference = (
            f"В исходном выпуске было {compare['paired_slots']} парных окон, "
            f"{digits(old['candidates'])} кандидатов и {digits(old['baseline'])} URL базы. "
            f"После добавления окон получено {digits(focus['candidates'])} кандидатов "
            f"при базе {digits(focus['baseline'])} URL. Оба расчёта относятся к одному периоду. "
            "В таблице стрелка показывает изменение числа кандидатов. Остальные столбцы описывают расширенную выборку."
        )
    prior_counts = ({row["code"]: row["candidates"] for row in compare["countries"]}
                    | {"CIS": compare["total"]["candidates"], "CIS9": compare["without_russia"]["candidates"]}) if compare else {}
    cis_rows = [(row["label"],
                 (f"{digits(prior_counts[row['code']])} → " if row["code"] in prior_counts else "") + digits(row["candidates"]),
                 digits(row["baseline"]),
                 pct(row["candidates"], row["baseline"], 4), digits(row["tone_n"]), fmt(row["tone"])) for row in
                [{"code": "CIS9", "label": "СНГ без России"} | focus,
                 {"code": "CIS", "label": "СНГ в целом"} | cis["total"], *cis["countries"]]]
    regional_members = set(cis["members"]) - {"RS"}
    regional_topic = max(details, key=lambda identifier: sum(row["country"] in regional_members
                                                               for row in details[identifier]["articles"]))
    weekly_cis = [(f"{date_label(row['from'])} — {date_label(row['to'])}", digits(row["candidates"]),
                   digits(row["baseline"]), pct(row["candidates"], row["baseline"], 4),
                   digits(row["tone_n"]), fmt(row["tone"])) for row in cis.get("without_russia_weekly", [])]
    affinity = cis.get("without_russia_affinity_2021")
    affinity_note = (f"По альтернативному справочнику географического фокуса 2015–2021 получено "
                     f"{digits(affinity['candidates'])} кандидатов из {digits(affinity['baseline'])} URL "
                     f"({pct(affinity['candidates'], affinity['baseline'], 4)})." if affinity else "")
    windows = stat.get("windows_per_stratum", 1)
    audit_stats = fulltext["summary"] if fulltext else None
    memory = next((row for row in audit_stats["categories"] if row["code"] == "memory_core"), None) if audit_stats else None
    return {
        "PERIOD": f'{date_label(period["from"])} — {date_label(period["to"])} {period["to"][:4]} года, UTC',
        "CARDS": digits(len(metadata["cards"])), "ARCHIVES": digits(stat["used_archives"]),
        "SLOTS": digits(stat["paired_slots"]), "DAYS": digits(day_count), "INPUT_ROWS": digits(stat["input_rows"]),
        "BASELINE": digits(stat["baseline_urls"]), "CANDIDATES": digits(stat["candidate_urls"]),
        "PAIRS": digits(stat["pairs"]), "POSITIVE": digits(stat["positive_cards"]),
        "ZERO_CARDS": digits(len(metadata["cards"]) - stat["positive_cards"]), "BARS": bars, "TOP_TOPICS": top,
        "SECTION_TABLE": table(("Раздел", "Карточки с совпадениями", "URL в разделе"), section_rows, "Охват разделов"),
        "WEEK_TABLE": table(("Неделя с", "Окна", "База URL", "Кандидаты", "Доля"),
                            [(date_label(start), digits(slots), digits(total), digits(count), pct(count, total, 4))
                             for start, slots, total, count in weekly], "Недельный охват"),
        "COUNTRY_TABLE": table(("Оценочная страна", "Кандидаты", "Знаменатель", "Доля"), report_countries, "Доли по странам"),
        "TONE_MEAN": fmt(tone["tone_mean"]), "TONE_MEDIAN": fmt(tone["tone_median"]),
        "TONE_N": digits(tone["tone_n"]), "TONE_RANGE": f'{fmt(tone["tone_low"])} … {fmt(tone["tone_high"])}',
        "MAPPING_N": digits(qa["mapping_2018_candidates"]), "MAPPING_BOTH": digits(qa["mapping_both_candidates"]),
        "MAPPING_EQUAL": digits(qa["mapping_equal_candidates"]),
        "MAPPING_RATE": pct(qa["mapping_equal_candidates"], qa["mapping_both_candidates"]),
        "DOC_CALLS": digits(len(doc_controls)), "DOC_COUNTRY": digits(len(raw_country)), "DOC_TONE": digits(len(raw_tone)),
        "DOC_RATE": digits(statuses["rate_limited"]), "DOC_NETWORK": digits(statuses["network_error"]),
        "DOC_TABLE": table(("Запрос", "Режим", "Серии", "Точки"),
                           [(row["query"], row["mode"], row["series"], row["points"]) for row in controls],
                           "Успешные ответы DOC API"),
        "REVIEW_N": digits(stat["review_completed"]), "REVIEW_MEMORY": digits(words.get("memory", 0)),
        "REVIEW_HISTORY": digits(words.get("historical", 0)), "REVIEW_PASSING": digits(words.get("incidental", 0)),
        "REVIEW_UNKNOWN": digits(words.get("uncertain", 0)),
        "QA_COUNTRY": digits(metadata["checks"]["country_rows"]), "QA_TONE": digits(metadata["checks"]["tone_rows"]),
        "QA_ARCHIVES": digits(metadata["checks"]["archives_verified"]), "RUN_ID": metadata["version"],
        "CASE_SUMMARY": html.escape(case_summary), "COUNTRY_EXAMPLE": html.escape(comparison_summary),
        "SLOT_SHARE": pct(coverage["paired_slots"], coverage["calendar_slots"], 2),
        "EVENT_POSITIVE": digits(coverage["positive_event_cards"]), "EVENT_CARDS": digits(coverage["event_cards"]),
        "HEADLINE_URLS": digits(selection["headline_urls"]), "METADATA_URLS": digits(selection["metadata_only_urls"]),
        "HEADLINE_CARDS": digits(selection["headline_cards"]), "ENTITY_PAIRS": digits(selection["entity_url_pairs"]),
        "MEMORY_CUE_HITS": digits(selection["reviewed_memory_with_title_cue"]),
        "MAPPING_CONFLICTS": digits(quality["countries"]["different_both"]),
        "COUNTRY_SENSITIVITY": table(("Оценочная страна", "URL 2018", "Доля 2018", "URL 2021", "Доля 2021"),
                                     geographic_rows, "Чувствительность к справочнику страны"),
        "TONE_SENSITIVITY": table(("Срез", "Единиц", "Средний V2Tone"), [
            ("Все URL", digits(sensitivity["url_count"]), fmt(sensitivity["url_mean"])),
            ("Равные веса групп совпадающих заголовков", digits(sensitivity["title_groups"]), fmt(sensitivity["title_weighted_mean"])),
            ("Есть совпадение в заголовке", digits(selection["headline_urls"]), fmt(sensitivity["headline_mean"])),
            ("Совпадение только в именах или организациях", digits(selection["metadata_only_urls"]), fmt(sensitivity["metadata_only_mean"])),
        ], "Устойчивость средней тональности"),
        "TONE_LEAVE_WEEK_OUT": f'{fmt(sensitivity["leave_week_out_min"])} … {fmt(sensitivity["leave_week_out_max"])}',
        "TONE_SELECTION_RESULT": (f"При равном весе групп совпадающих заголовков среднее "
                                  f"составляет {fmt(sensitivity['title_weighted_mean'])}. "
                                  f"В срезе совпадений по заголовку среднее составляет {fmt(sensitivity['headline_mean'])}."),
        "PLAN_WINDOWS": "два 15-минутных окна" if windows == 2 else "одно 15-минутное окно",
        "PLAN_EXPANSION": ("Второй слот заранее выбран из оставшихся 23 независимо от содержимого архивов."
                           if windows == 2 else ""),
        "REVIEW_SCOPE": ("Эти заголовки отобраны в исходном выпуске до расширения."
                         if stat.get("review_run_id") else ""),
        "RAW_TONES": digits(metadata["checks"].get("candidate_raw_tones_verified", 0)),
        "CIS_DEFINITION": html.escape(cis["definition"]),
        "CIS_RUSSIA": digits(russia["candidates"]), "CIS_CANDIDATES": digits(cis["total"]["candidates"]),
        "CIS_WITHOUT_RUSSIA_TONE": fmt(cis["without_russia"]["tone"]),
        "CIS_WITHOUT_RUSSIA_N": digits(cis["without_russia"]["tone_n"]),
        "CIS_FOCUS_N": digits(focus["candidates"]), "CIS_FOCUS_BASE": digits(focus["baseline"]),
        "CIS_FOCUS_HEADLINES": digits(focus.get("headline_matches", 0)),
        "CIS_CONTENT_RESULT": (f"Полнотекстовая проверка выявила {digits(memory['count'])} материалов "
                               f"с исторической памятью в центре текста. Из них {digits(memory['in_period'])} "
                               f"опубликованы в исследуемом периоде." if memory else "Для оценки исторической памяти требуется проверка текста."),
        "CIS_FOCUS_COVERAGE": (f"Совпадения есть в {focus['positive_countries']} из девяти стран и в "
                               f"{focus['positive_cards']} из 96 карточек. Карточек событий с совпадениями "
                               f"в этом срезе {focus['positive_event_cards']} из {coverage['event_cards']}."
                               if "positive_countries" in focus else ""),
        "CIS_FOCUS_SHARE": pct(focus["candidates"], focus["baseline"], 4), "CIS_DEFAULT_TOPIC": regional_topic,
        "CIS_COMPARISON": html.escape(cis_reference), "CIS_AFFINITY": html.escape(affinity_note),
        "CIS_TABLE": table(("Оценочная страна", "Кандидаты", "База URL", "Доля", "С V2Tone", "Средний тон"),
                           cis_rows, "Кандидаты, доля и тональность по странам СНГ"),
        "CIS_WEEKLY": table(("Неделя UTC", "Кандидаты", "База URL", "Доля", "С V2Tone", "Средний тон"),
                            weekly_cis, "Недельные ряды СНГ без России"),
        "CIS_FULLTEXT_NAV": '<a href="#cis-fulltext">Проверка текстов</a>' if fulltext else "",
        "CIS_FULLTEXT_SECTION": fulltext_html(fulltext) if fulltext else "",
        "CIS_SEARCH_NAV": '<a href="#cis-memory-search">Целевой поиск по СНГ</a>' if focused else "",
        "CIS_SEARCH_SECTION": focused_html(focused) if focused else "",
        "CIS_SEARCH_RESULT": (f'<li><strong>Целевой поиск по СНГ без России.</strong> Подтверждено ещё '
                              f'{focused["summary"]["included"]} публикаций за период. '
                              f'<a href="#cis-memory-search">Результаты и разметка</a>.</li>' if focused else ""),
        "CIS_SOURCES": " · ".join(f'<a href="{html.escape(source["url"], quote=True)}">{html.escape(source["label"])}</a>'
                                 for source in cis["sources"]),
    }


def template(path, values):
    source = path.read_text(encoding="utf-8")
    return re.sub(r"\{\{([A-Z_]+)\}\}", lambda match: values[match[1]], source)


NEW_PROBABILITY_CASES = {
    "1577f9fc6d1390ce82565ddf": ("Презентация книги об исторических документах Иревана", "Сохранение и открытие источников",
                                 "Фарида Сафиева и участники презентации", "Документирование истории и наследия Иревана"),
    "8ab35862abeebaf8368f2f16": ("Выставка о традиции ковроткачества в Шымкенте", "Музейная память и выставки",
                                 "Сандугаш Бейсенбекова и редакция The Astana Times", "Связь поколений мастериц и сохранение ремесла"),
    "a889e28b84ac39e1e1301064": ("Выставки на Дне города Кельбаджар", "Музейная память и выставки",
                                 "Организаторы выставки в изложении Azernews", "Память о войне и традиционное ковроткачество"),
}


def reviewed_publications(fulltext, focused, audit, validation=None, checks=None):
    stance = {row["id"]: row for row in (audit or {}).get("stance", ())}
    known_story = {row["id"]: row["group"] for row in (validation or {}).get("stability", {}).get("text_cases", ())}
    old_practices = {
        "3bbcf2105e28ff396646a677": ("Сохранение и открытие источников", ["BO"]),
        "e8c48efc9f4975d9698b9515": ("Памятники, мемориалы и топонимы", ["MD"]),
    }
    rows = []
    for row in fulltext["rows"] + focused["rows"]:
        topic, places = old_practices.get(row["id"], (row.get("practice", ""), row.get("places", [])))
        accepted = row.get("included", row["category"] == "memory_core" and row.get("in_publication_window", False))
        item = {key: row[key] for key in ("id", "label", "country_label", "published", "classification", "reason")}
        item.update(url=safe_url(row["read_url"]), country=row["country"], places=places, topic=topic,
                    included=accepted, category=row["category"], stance=stance.get(row["id"]),
                    scope="Основной корпус" if accepted else "Проверка кандидатов",
                    archive_url=safe_url(row.get("url") or row.get("original_url") or row["read_url"]),
                    story=row.get("duplicate_of") or known_story.get(row["id"], row["id"]))
        rows.append(item)
    if audit:
        for row in audit["audit_findings"]:
            rows.append({"id": row["id"], "label": row["label"], "country_label": MEMORY_COUNTRIES[row["country"]],
                         "country": row["country"], "published": row["published"], "url": safe_url(row["url"]),
                         "places": row["places"], "topic": row["topic"], "category": "memory_core", "included": True,
                         "classification": "Историческая память — центральная тема", "reason": row["reason"],
                         "scope": "Повторный поиск" if row["stratum"] == "followup" else "Проверка пропусков", "stance": row,
                         "story": known_story.get(row["id"], row["id"]), "archive_url": safe_url(row["url"])})
    for row in (validation or {}).get("quality", {}).get("rows", ()):
        if row["review_origin"] != "new" or row["focused"] or row["catalog"] or row["outcome"] != "yes":
            continue
        title, practice, speaker, target = NEW_PROBABILITY_CASES.get(
            row["id"], (row["title"], "", "", ""))
        judgement = {"speaker": speaker, "speaker_kind": "reported", "target": target,
                     "stance": "affirming", "basis": row["reason"]} if speaker else None
        rows.append({"id": row["id"], "label": title, "country_label": MEMORY_COUNTRIES[row["country"]],
                     "country": row["country"], "published": row["published"], "url": safe_url(row["read_url"]),
                     "archive_url": safe_url(row["url"]), "places": [row["country"]], "topic": practice,
                     "category": "memory_core", "included": True, "classification": "Историческая память — центральная тема",
                     "reason": row["reason"], "scope": "Вероятностная проверка", "stance": judgement,
                     "story": known_story.get(row["id"], row["id"])})
    lineage = {row["id"]: row for row in (checks or {}).get("lineage", {}).get("rows", ())}
    for row in rows:
        matched = lineage.get(row["id"])
        if matched and matched["original_url"]:
            row["url"] = safe_url(matched["original_url"])
        row["original_publisher"] = (matched["original_publisher"] if matched else "") or urlsplit(row["url"]).hostname or ""
        row["original_verified"] = bool(matched and matched["original_url"]) or bool(
            row["url"] and urlsplit(row["url"]).hostname not in ("news.yam.md", "yam.md"))
    return {"countries": MEMORY_COUNTRIES, "rows": sorted(rows, key=lambda row: (row["published"], row["id"]), reverse=True)}


def research_audit_html(audit):
    coverage = table(("Источник", "URL", "Домены", "Дни из 28", "Ведущий домен", "Доля", "Код языка"),
                     [(row["label"], digits(row["urls"]), row["publishers"], row["days_with_source"],
                       row["dominant_publisher"], pct(row["dominant_urls"], row["urls"]),
                       digits(row["language_known"])) for row in audit["sources"]], "Охват стран-источников")
    links = ((SOURCE_FILE, "Охват источников CSV"), (BLIND_FILE, "Слепая ведомость CSV"),
             (STANCE_FILE, "Ручная разметка высказываний CSV"), (AUDIT_FILE, "Протокол и правила JSON"),
             (FOLLOWUP_FILE, "Повторный поиск CSV"))
    if audit.get("ngram_pilot"):
        links += ((NGRAM_FILE, "Пилот Web NGrams и GAL JSON"),)
    downloads = "".join(f'<li><a href="downloads/{name}" download>{label}</a></li>' for name, label in links)
    cases = "".join(f"<li>{html.escape(case['label'])}. {html.escape(case['reason'])} "
                    f'<a href="{html.escape(safe_url(case["url"]), quote=True)}">Публикация</a></li>'
                    for case in audit["audit_findings"])
    agreement = (f"Оценено сочетаний разметчиков — {len(audit['agreement'])}."
                 if audit["agreement"] else "Для оценки согласия нужен второй независимый разметчик.")
    return (
        '<section class="report-section" id="research-audit"><h2>Охват источников и проверка пропусков</h2>'
        f'<p>Версия проверки <code>{audit["audit_id"]}</code>. Источники и коды языка определены по архивам GKG. '
        f'Доля рассчитана по URL указанной страны.</p>{coverage}'
        f'<p>Вне выдачи проверены {audit["reviewed_misses"]} полных текстов из {len(audit["misses"])}. '
        f'Число подтверждённых пропусков — {audit["found_core_misses"]}. {agreement}</p>'
        f'<p>Подтверждённые случаи из проверки и повторного поиска</p><ul>{cases}</ul>'
        '<p>Для оценки высказывания указаны говорящий и объект оценки. Тональность GKG измеряется для целой публикации. '
        '<a href="reviewed.html">Фильтры и экспорт проверенных текстов</a></p>'
        f'<ul>{downloads}</ul></section>'
    )


def make_files(evidence, report):
    with zipfile.ZipFile(evidence) as archive:
        metadata, topics, points, controls, fulltext = assemble(archive)
        fulltext_csv = archive.read("cis-fulltext-review.csv") if fulltext else None
        focused = json.loads(archive.read(REPORT_FILE)) if REPORT_FILE in archive.namelist() else None
        focused_files = (REVIEW_FILE, CANDIDATES_FILE, TURKMEN_GKG_FILE, TURKMEN_DOC_FILE,
                         TURKMEN_GAL_FILE, TURKMEN_GFG_FILE)
        focused_downloads = {name: archive.read(name) for name in focused_files if name in archive.namelist()}
        audit = json.loads(archive.read(AUDIT_FILE)) if AUDIT_FILE in archive.namelist() else None
        validation = json.loads(archive.read(VALIDATION_FILE)) if VALIDATION_FILE in archive.namelist() else None
        research_followup = json.loads(archive.read(RESEARCH_FOLLOWUP)) if RESEARCH_FOLLOWUP in archive.namelist() else None
        addendum = json.loads(archive.read(ADDENDUM)) if ADDENDUM in archive.namelist() else None
        iteration = json.loads(archive.read(DICTIONARY_VALIDATION)) if DICTIONARY_VALIDATION in archive.namelist() else None
        revision = json.loads(archive.read(DICTIONARY_REVISION)) if DICTIONARY_REVISION in archive.namelist() else None
        fulltext_trial = json.loads(archive.read(FULLTEXT_HOLDOUT)) if FULLTEXT_HOLDOUT in archive.namelist() else None
        expanded = json.loads(archive.read(EXPANDED_FULLTEXT)) if EXPANDED_FULLTEXT in archive.namelist() else None
        rules = json.loads(archive.read(RULES_VALIDATION)) if RULES_VALIDATION in archive.namelist() else None
        semantic = json.loads(archive.read(SEMANTIC_VALIDATION)) if SEMANTIC_VALIDATION in archive.namelist() else None
        statistics = json.loads(archive.read("statistics.json"))
        if validation:
            focused_downloads.update({name: archive.read(name) for name in VALIDATION_FILES})
        if research_followup:
            focused_downloads.update({name: archive.read(name) for name in RESEARCH_FOLLOWUP_FILES})
        if addendum:
            focused_downloads.update({name: archive.read(name) for name in ADDENDUM_FILES})
        if iteration:
            focused_downloads.update({name: archive.read(name) for name in DICTIONARY_FILES})
        if revision:
            focused_downloads.update({name: archive.read(name) for name in DICTIONARY_REVISION_FILES})
        if fulltext_trial:
            focused_downloads.update({name: archive.read(name) for name in FULLTEXT_HOLDOUT_FILES})
        if expanded:
            focused_downloads.update({name: archive.read(name) for name in EXPANDED_FULLTEXT_FILES})
        if rules:
            focused_downloads.update({name: archive.read(name) for name in RULES_FILES})
        if semantic:
            focused_downloads.update({name: archive.read(name) for name in SEMANTIC_FILES})
        if audit:
            names = (AUDIT_FILE, SOURCE_FILE, BLIND_FILE, STANCE_FILE, FOLLOWUP_FILE)
            if audit.get("ngram_pilot"):
                names += (NGRAM_FILE,)
            focused_downloads.update({name: archive.read(name) for name in names})
        evidence_bytes = evidence.read_bytes()
    report_bytes = report.read_bytes()
    with zipfile.ZipFile(io.BytesIO(report_bytes)) as document:
        contents = document.read("word/document.xml")
        if metadata["version"].encode() not in contents:
            raise ValueError("DOCX относится к другому исследовательскому запуску.")
        if fulltext and "Полнотекстовая проверка СНГ без России".encode() not in contents:
            raise ValueError("DOCX требуется обновить по результатам полнотекстовой проверки.")
        if focused and (focused["run_id"] != metadata["version"] or focused["release_id"].encode() not in contents):
            raise ValueError("DOCX и результаты целевого поиска относятся к разным выпускам.")
        if audit and (not focused or audit["focused_release_id"] != focused["release_id"]
                      or audit["audit_id"].encode() not in contents):
            raise ValueError("DOCX и протокол проверки относятся к разным выпускам.")
        if validation and (validation["run_id"] != metadata["version"]
                           or validation["validation_id"].encode() not in contents):
            raise ValueError("DOCX и проверка устойчивости относятся к разным выпускам.")
        if research_followup and (research_followup["run_id"] != metadata["version"]
                                  or research_followup["followup_id"].encode() not in contents):
            raise ValueError("DOCX и независимая проверка относятся к разным выпускам.")
        if addendum and (addendum["run_id"] != metadata["version"] or addendum["addendum_id"].encode() not in contents):
            raise ValueError("DOCX и расширенная проверка относятся к разным выпускам.")
        if iteration and (iteration["run_id"] != metadata["version"] or iteration["id"].encode() not in contents):
            raise ValueError("DOCX и проверка нового словаря относятся к разным выпускам.")
        if revision and (revision["run_id"] != metadata["version"] or revision["id"].encode() not in contents):
            raise ValueError("DOCX и повторная проверка словаря относятся к разным выпускам.")
        if fulltext_trial and (fulltext_trial["run_id"] != metadata["version"] or fulltext_trial["id"].encode() not in contents):
            raise ValueError("DOCX и полнотекстовый контроль относятся к разным выпускам.")
        if expanded and (expanded["run_id"] != metadata["version"] or expanded["id"].encode() not in contents):
            raise ValueError("DOCX и расширенный полнотекстовый контроль относятся к разным выпускам.")
        if rules and (rules["run_id"] != metadata["version"] or rules["id"].encode() not in contents):
            raise ValueError("DOCX и проверка доработанных полнотекстовых правил относятся к разным выпускам.")
        if semantic and (semantic["run_id"] != metadata["version"] or semantic["id"].encode() not in contents):
            raise ValueError("DOCX и семантический контроль относятся к разным выпускам.")
    substitutions = summary_html(metadata, topics, controls, fulltext, focused)
    substitutions["RESEARCH_AUDIT_SECTION"] = research_audit_html(audit) if audit else ""
    substitutions["VALIDATION_SECTION"] = validation_html(validation) if validation else ""
    substitutions["INDEPENDENT_SECTION"] = independent_html(research_followup) if research_followup else ""
    substitutions["INDEPENDENT_NAV"] = ('<a href="#independent-validation">Контрольная неделя и годовщины</a>'
                                        if research_followup else "")
    substitutions["ADDENDUM_NAV"] = '<a href="#longitudinal">Три недели и панель издателей</a>' if addendum else ""
    substitutions["ADDENDUM_SECTION"] = addendum_html(addendum) if addendum else ""
    substitutions["DICTIONARY_NAV"] = ('<a href="#dictionary-validation">Проверка словаря и устойчивости</a>'
                                       if iteration else "")
    substitutions["DICTIONARY_SECTION"] = dictionary_html(iteration) if iteration else ""
    substitutions["REVISION_NAV"] = ('<a href="#dictionary-revision">Повторная проверка словаря</a>' if revision else "")
    substitutions["REVISION_SECTION"] = dictionary_revision_html(revision) if revision else ""
    substitutions["FULLTEXT_HOLDOUT_NAV"] = ('<a href="#paired-fulltext">Полнотекстовый контроль</a>' if fulltext_trial else "")
    substitutions["FULLTEXT_HOLDOUT_SECTION"] = fulltext_holdout_html(fulltext_trial) if fulltext_trial else ""
    substitutions["EXPANDED_FULLTEXT_NAV"] = ('<a href="#expanded-fulltext">Расширенный полнотекстовый контроль</a>'
                                             if expanded else "")
    substitutions["EXPANDED_FULLTEXT_SECTION"] = expanded_fulltext_html(expanded) if expanded else ""
    substitutions["FULLTEXT_RULES_NAV"] = '<a href="#fulltext-rules">Доработка поиска</a>' if rules else ""
    substitutions["FULLTEXT_RULES_SECTION"] = fulltext_rules_html(rules) if rules else ""
    substitutions["SEMANTIC_NAV"] = '<a href="#semantic-control">Семантический поиск</a>' if semantic else ""
    substitutions["SEMANTIC_SECTION"] = semantic_html(semantic) if semantic else ""
    substitutions["CLAIMS_TABLE"] = table(("Что измерено", "Наблюдения и файлы", "Границы интерпретации"),
                                          evidence_rows(statistics, metadata["quality"], research_followup),
                                          "Основания выводов")
    has_blind = {PROBABILITY_BLIND, HOLDOUT_BLIND} <= focused_downloads.keys()
    substitutions["BLIND_PACKET"] = (
        '<p><a class="button secondary small-button" href="downloads/blind-review.zip" download>'
        'Ведомости для независимой разметки ZIP</a></p>' if has_blind else "")
    files = {
        "assets/site.css": (SOURCE / "site.css").read_bytes(),
        "assets/explore.js": (SOURCE / "explore.js").read_bytes(),
        "assets/editions.js": (SOURCE / "editions.js").read_bytes(),
        "data/study.json": json_bytes(metadata),
        "data/places.json": json_bytes(points),
        "data/land.geojson": (ROOT / "web/land.geojson").read_bytes(),
        "downloads/GDELT_Historical_Memory_Report.docx": report_bytes,
        "downloads/GDELT_Extended_Evidence.zip": evidence_bytes,
    }
    if fulltext_csv:
        files["downloads/cis-fulltext-review.csv"] = fulltext_csv
    files["downloads/reviewer-protocol.txt"] = (SOURCE / "reviewer-protocol.txt").read_bytes()
    if has_blind:
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as packet:
            for name in (PROBABILITY_BLIND, HOLDOUT_BLIND):
                body = focused_downloads[name]
                rows = csv.DictReader(io.StringIO(body.decode("utf-8-sig"), newline=""))
                expected = {"id", "title", "url", "label", "published", "reason"}
                if set(rows.fieldnames or ()) != expected or any(
                        any(row[column] for column in ("label", "published", "reason")) for row in rows):
                    raise ValueError(f"В слепой ведомости найдены решения или лишние поля: {name}")
                entry = zipfile.ZipInfo(name)
                packet.writestr(entry, body, zipfile.ZIP_DEFLATED)
            packet.writestr(zipfile.ZipInfo("reviewer-protocol.txt"), files["downloads/reviewer-protocol.txt"],
                           zipfile.ZIP_DEFLATED)
        files["downloads/blind-review.zip"] = buffer.getvalue()
    has_reviewed = bool(fulltext and focused)
    if has_reviewed:
        files["data/reviewed.json"] = json_bytes(reviewed_publications(fulltext, focused, audit, validation, research_followup))
        files["assets/reviewed.js"] = (SOURCE / "reviewed.js").read_bytes()
    files.update({f"downloads/{name}": body for name, body in focused_downloads.items()})
    for key, data in topics.items():
        files[f"data/topics/{key}.json"] = json_bytes(data)
    pages = [
        ("index", "Историческая память в медиа", "Исследование исторической памяти на основе архивов GDELT."),
        ("explore", "Исследовательский инструмент", "Темы, временные ряды, публикации и географические упоминания в выборке GDELT."),
        ("report", "Отчёт и данные", "Результаты, методика и ограничения исследования исторической памяти в медиа."),
        ("about", "О проекте", "Сведения о выпуске, цитирование, история изменений и условия использования."),
    ]
    if has_reviewed:
        pages.append(("reviewed", "Подтверждённые тексты", "Фильтры и выгрузка полнотекстово проверенных публикаций."))
    edition_marker = "GDELT_EDITION_ID"
    substitutions["EDITION_ID"] = edition_marker
    files["downloads/citation.txt"] = (
        f"Историческая память в медиа. Исследовательский выпуск {edition_marker}.\n"
        f"Период наблюдения {substitutions['PERIOD']}.\n"
        f"Идентификатор запуска {metadata['version']}.\n"
        "Источник данных: The GDELT Project, Global Knowledge Graph 2.1. https://gdeltproject.org/about.html\n"
    ).encode("utf-8")
    for key, title, description in pages:
        content = template(SOURCE / f"{key}.html", substitutions)
        page = template(SOURCE / "layout.html", substitutions | {
            "TITLE": html.escape(title), "DESCRIPTION": html.escape(description), "CONTENT": content,
            "NAV_HOME": ' aria-current="page"' if key == "index" else "",
            "NAV_EXPLORE": ' aria-current="page"' if key == "explore" else "",
            "NAV_REPORT": ' aria-current="page"' if key == "report" else "",
            "NAV_ABOUT": ' aria-current="page"' if key == "about" else "",
            "NAV_REVIEWED": ('<a href="reviewed.html"' + (' aria-current="page"' if key == "reviewed" else "")
                             + '>Проверенные тексты</a>') if has_reviewed else "",
            "SCRIPT": (f'<script src="assets/{key}.js" type="module"></script>'
                       if key in {"explore", "reviewed"} else ""),
        })
        files[f"{key}.html"] = page.encode("utf-8")
    edition = hashlib.sha256(json_bytes({
        name: hashlib.sha256(body).hexdigest() for name, body in sorted(files.items())
    })).hexdigest()[:20]
    for name in [f"{key}.html" for key, _, _ in pages] + ["downloads/citation.txt"]:
        files[name] = files[name].replace(edition_marker.encode("ascii"), edition.encode("ascii"))
    files["release.json"] = json_bytes({
        "edition": edition,
        "study": metadata["version"], "period": metadata["period"],
        "audit": audit["audit_id"] if audit else None,
        "validation": validation["validation_id"] if validation else None,
        "followup": research_followup["followup_id"] if research_followup else None,
        "addendum": addendum["addendum_id"] if addendum else None,
        "dictionary_validation": iteration["id"] if iteration else None,
        "dictionary_revision": revision["id"] if revision else None,
        "fulltext_holdout": fulltext_trial["id"] if fulltext_trial else None,
        "expanded_fulltext": expanded["id"] if expanded else None,
        "fulltext_rules": rules["id"] if rules else None,
        "semantic_control": semantic["id"] if semantic else None,
        "sha256": {name: hashlib.sha256(body).hexdigest() for name, body in sorted(files.items())},
    })
    return files


def validation_html(checks):
    results = checks["quality"]["routes"]
    labels = {"catalog": "Исходный каталог", "combined": "С целевым поиском", "revised": "С уточнёнными правилами"}
    measures = table(("Выдача", "URL", "Подтверждены", "Доля подтверждённых", "95% интервал полноты"), [
        (labels[key], v["inside"]["population"], v["inside"]["confirmed_sample"], pct(v["precision"][0], 1),
         " – ".join(pct(y, 1) for y in v["recall_95"])) for key, v in results.items()
    ], "Качество отбора среди архивных URL")
    links = dict(zip(VALIDATION_FILES, ("Проверки и журнал загрузок JSON", "Решения и веса CSV",
                                       "Слепая ведомость CSV", "Устойчивость по неделям и источникам CSV",
                                       "Сопоставимые окна годовщин CSV", "Контрольные издания CSV"), strict=True))
    downloads = "".join(f'<li><a href="downloads/{name}" download>{label}</a></li>' for name, label in links.items())
    return ('<section id="research-validation"><h2>Качество отбора и устойчивость выводов</h2>'
            f'<p>Версия проверки <code>{checks["validation_id"]}</code>. '
            'Доля подтверждённых рассчитана по URL выдачи. Границы полноты учитывают случайный отбор '
            'и недоступность части материалов.</p>'
            f'{measures}<p>Приложения содержат пересчёт с исключением ведущих доменов, '
            'сопоставимые окна вокруг двух годовщин и результаты проверки контрольных URL.</p>'
            f'<ul>{downloads}</ul></section>')


def independent_html(checks):
    results = checks["holdout"]
    linked = checks["lineage"]["moldova"]
    names = ("Протокол и журнал JSON", "Слепая ведомость новой недели CSV", "Решения новой недели CSV",
             "Архивные URL, оригиналы и сюжеты CSV", "Страновой пересчёт по оригиналам CSV",
             "Окна годовщин и контрольные дни CSV", "Контрольные тексты из Туркменистана CSV")
    downloads = "".join(f'<li><a href="downloads/{name}" download>{label}</a></li>'
                        for name, label in zip(RESEARCH_FOLLOWUP_FILES, names, strict=True))
    count = results["routes"]["revised"]["found"]
    calendar = checks["calendar"]
    baseline = calendar.get("baseline_2024")
    calendar_result = ""
    if baseline and all(row["used"] for row in baseline["coverage"]):
        totals = anniversary_totals(calendar)
        calendar_result = (
            '<h3>Годовщины в 2024–2026 годах</h3>'
            '<p>По два окна на дату, с теми же часами UTC и двумя архивными потоками. Сравнение '
            'с датами за одну и две недели сохраняет день недели внутри каждого года.</p>'
            + table(("Событие", "Годы", "URL в день памяти", "URL в контрольные дни"),
                    [(EVENT_LABELS[event], *row) for event, row in totals.items()], "Годовщины по трём годам")
            + '<p>По Голодомору совпадения есть в день памяти во всех трёх годах. По Спитаку '
              'архивные совпадения в этих окнах есть только в 2026 году. Сравнение описывает выбранные '
              'окна GKG. Подробные знаменатели приведены в CSV.</p>'
        )
        if review := baseline.get("fulltext"):
            source = html.escape(safe_url(review["spitak_news"]), quote=True)
            calendar_result += ('<p>Памятная церемония в Армении в 2024 году документирована '
                                f'<a href="{source}">в материале Арменпресс</a>. '
                                'Из двух архивных URL о Голодоморе за 2024 год один прочитан по исходному '
                                'адресу. Для второго найдено датированное сообщение с тем же заголовком.</p>')
    if not results["agreement"]:
        review_status = '<p>Слепая ведомость готова. Для расчёта согласия требуются решения второго разметчика.</p>'
    else:
        measurement = results["agreement"][0]
        review_status = (f'<p>Согласие разметчиков рассчитано по {measurement["n"]} общим решениям. '
                         f'Каппа Коэна — {fmt(measurement["kappa"])}.</p>')
    return ('<section id="independent-validation"><h2>Проверка на новом периоде и оригинальные издатели</h2>'
            f'<p>С {results["start"]} по {results["end"]} проверено {len(results["rows"])} URL '
            f'из {digits(results["population"])} наблюдавшихся. В выдаче зафиксированного словаря '
            f'подтверждены {count["confirmed_sample"]} из {count["population"]} адресов.</p>'
            f'<p>У {linked["linked"]} из {linked["sample"]} случайно выбранных карточек молдавского агрегатора '
            'была доступна однозначная ссылка на оригинал. Страновой пересчёт сохраняет архивные и '
            'оригинальные адреса, эпизоды с неразрешённым источником и связи по сюжетам.</p>'
            + calendar_result + review_status
            + f'<ul>{downloads}<li><a href="downloads/reviewer-protocol.txt" download>Инструкция второму разметчику</a></li></ul></section>')


def addendum_html(addendum):
    weeks, panel = addendum["multiweek"], addendum["panel"]
    counts = panel["counts_core"]
    labels = ("Протокол и журнал JSON", "Рамка разметки CSV", "Панель публикаций CSV",
              "Слепые ведомости ZIP", "Пересчитанная таблица СНГ CSV", "Скрипт пересчёта ZIP")
    links = "".join(f'<li><a href="downloads/{name}" download>{label}</a></li>'
                    for name, label in zip(ADDENDUM_FILES, labels, strict=True))
    summary = table(("Неделя", "Период UTC", "Парные окна", "URL базы", "Выдача", "На разметку"),
                    [(LABELS_PERIODS[row["id"]], f'{row["start"]} — {row["end"]}', row["windows"],
                      row["population"], row["retrieved"], row["selected"]) for row in weeks["summary"]],
                    "Три контрольные недели")
    return ('<section id="longitudinal"><h2>Три контрольные недели и панель издателей</h2>'
            f'<p>План зафиксировал часы UTC и правила отбора до загрузки. Проверено {weeks["verified_archives"]} '
            'архивов. Целевые группы выделены по стране, языку в метаданных и попаданию в выдачу.</p>'
            + summary
            + f'<p>В первом проходе разобрано {len(addendum["primary_reading"])} адресов. '
              f'Подтверждена тема памяти у {addendum["primary_core_in_period"]} URL в соответствующих неделях, '
              f'в том числе у {addendum["primary_core_outside"]} вне выдачи. '
              f'Для независимой сверки позиции отобрано {addendum["stance_assigned"]} случаев. '
              'Интервал первичной оценки полноты и число недоступных текстов приведены в DOCX.</p>'
            + f'<p>Панель включает {len(panel["rows"])} прочитанных материалов. Среди публикаций о памяти '
              f'{counts.get("primary_rule", 0)} URL найдены в основной выборке с совпадением правила, '
              f'{counts.get("primary_no_rule", 0)} — в основных окнах без совпадения, '
              f'{counts.get("outside_primary", 0)} — в дополнительных окнах, '
              f'{counts.get("not_observed", 0)} в проверенных архивах не обнаружены. '
              'Для последних причина отсутствия в архиве остаётся неизвестной.</p>'
            + f'<ul>{links}</ul></section>')


def dictionary_html(report):
    collection = report["collection"]
    dates = " и ".join(f"{row['start']} — {row['end']}" for row in collection["plan"]["periods"])
    comparisons = table(("Версия", "URL в выдаче", "О памяти", "Прочие в выдаче", "Известные пропуски"), [
        (name, row["retrieved"], row["confirmed"], row["other_retrieved"], row["known_missed"])
        for name, row in zip(("Действующие правила", "С дополнением"), report["versions"].values())],
        "Две версии словаря")
    scenarios = table(("Способ расчёта", "База", "URL", "На 10 тыс.", "V2Tone, N", "Средний V2Tone"), [
        (SCENARIO_LABELS[row["scenario"]], digits(row["baseline_urls"]), row["matched_urls"],
         fmt(row["per_10000_urls"]), row["tone_n"], fmt(row["tone_url"]))
        for row in report["sensitivity"] if row["scope"] == "period"], "Устойчивость сводного среза СНГ без России")
    a = report["stance_primary_counts"]
    stance = ", ".join(f"{label.lower()} — {a.get(key, 0)}" for key, label in STANCE_LABELS.items())
    return ('<section id="dictionary-validation"><h2>Проверка нового словаря</h2>'
            f'<p>Контрольные недели UTC — {dates}. Проверены {collection["verified_archives"]} архивов. '
            f'Из {collection["population"]} адресов отобрано {report["primary_reviewed"]}. '
            f'Первичная разметка подтвердила {report["primary_confirmed"]} публикаций по теме памяти. '
            f'Полный текст недоступен для {report["primary_counts"].get("unavailable", 0)} из отобранных адресов.</p>'
            + comparisons
            + '<p>Дополнение не изменило выдачу в контрольных окнах. Известные пропуски включают '
              'премьеру фильма о войне и обсуждение книги о наследии советской экологической политики.</p>'
              '<h3>Устойчивость среза СНГ без России</h3>' + scenarios
            + '<p>Недельное среднее V2Tone меняет знак. Для последней недели доступно одно значение. '
              'Для сравнения стран используйте числители, знаменатели и объём среза.</p>'
            + f'<p>Первичная ручная разметка позиции ({sum(a.values())} целевых случаев) — {stance}. '
              'Она фиксирует голос и объект оценки. Вторая независимая ведомость пока не получена.</p>'
              '<ul><li><a href="downloads/dictionary-validation-review.csv" download>Решения по контрольным текстам CSV</a></li>'
              '<li><a href="downloads/dictionary-validation.json" download>Протокол и журнал проверки JSON</a></li>'
              '<li><a href="downloads/cis9-sensitivity.csv" download>Сценарии по девяти странам CSV</a></li>'
              '<li><a href="downloads/reproduce-report.zip" download>Пересчёт таблиц и графика ZIP</a></li></ul></section>')


def dictionary_revision_html(report):
    collection = report["collection"]
    dates = " и ".join(f"{row['start']} — {row['end']}" for row in collection["plan"]["periods"])
    versions = report["versions"]
    comparison = table(("Словарь", "Выдача", "О памяти", "Прочие", "Неясный итог", "О памяти вне выдачи"), [
        (name, row["retrieved"], row["confirmed"], row["not_confirmed"], row["unresolved"], row["known_missed"])
        for name, row in (("Прежний", versions["previous"]), ("Доработанный", versions["revised"]))],
        "Результаты повторной проверки словаря")
    return ('<section id="dictionary-revision"><h2>Повторная проверка словаря после разбора четырёх пропусков</h2>'
            f'<p>Контрольные недели UTC — {dates}. Проверены {collection["verified_archives"]} архивов и '
            f'{report["reviewed"]} из {collection["population"]} адресов. Ранее размеченные учебные примеры '
            'исключены из сравнения.</p>' + comparison
            + f'<p>Новых кандидатов — {report["added_urls"]}. Новых подтверждений — '
              f'{len(report["recovered"])}. На проверку взята вся выдача '
              'и стратифицированная выборка вне неё. Даты и доступность текстов учитываются в ведомости.</p>'
              '<ul><li><a href="downloads/dictionary-revision-review.csv" download>Решения по текстам CSV</a></li>'
              '<li><a href="downloads/dictionary-revision-validation.json" download>Правила, протокол и журнал JSON</a></li>'
              '</ul></section>')


def fulltext_holdout_html(report):
    paired = report["results"]
    table_html = table(("Способ поиска", "Выдача", "О памяти", "Прочие", "Пропуски"), [
        (label, row["retrieved"], row["true_positive"], row["false_positive"], row["missed_known"])
        for code, label in FULLTEXT_ROUTES.items() for row in (paired["routes"][code],)],
        "Сравнение с полным текстом на общих URL")
    return ('<section id="paired-fulltext"><h2>Полнотекстовый поиск по публикациям СНГ без России</h2>'
            f'<p>Из {report["reviewed"]} отобранных URL сопоставимы {paired["paired_readable"]}. '
            f'В этой части подтверждено {paired["confirmed"]} текстов о памяти. '
            'Для обеих версий использованы одни и те же URL. Полнотекстовый поиск выполнен локально '
            'по открытым статьям издателей.</p>' + table_html
            + '<ul><li><a href="downloads/fulltext-holdout-review.csv" download>Решения и поисковые совпадения CSV</a></li>'
              '<li><a href="downloads/fulltext-holdout-validation.json" download>Правила, протокол и журнал JSON</a></li>'
              '</ul></section>')


def expanded_fulltext_html(report):
    result = report["results"]
    summary = table(("Способ поиска", "Выдача", "О памяти", "Прочие", "Пропуски"), [
        (label, row["retrieved"], row["true_positive"], row["false_positive"], row["missed_known"])
        for code, label in FULLTEXT_ROUTES.items() for row in (result["routes"][code],)],
        "Расширенное сравнение полнотекстового поиска и словаря")
    original = report.get("original_results")
    original_summary = ""
    if original:
        original_summary = (
            f'<p>На оригинальных страницах из {original["confirmed"]} тематических материалов словарь нашёл '
            f'{original["routes"]["current"]["true_positive"]}, полнотекстовый поиск — '
            f'{original["routes"]["fulltext"]["true_positive"]}, объединение — '
            f'{original["routes"]["combined"]["true_positive"]}.</p>'
        )
    return ('<section id="expanded-fulltext"><h2>Расширенный полнотекстовый контроль</h2>'
            f'<p>Из {report["reviewed"]} отобранных URL сопоставимы {result["paired_readable"]}. '
            f'Подтверждена тема исторической памяти у {result["confirmed"]} публикаций. '
            'Рабочий словарь и правила полнотекстового поиска применены к одному набору URL. '
            'Выборка обогащена тематическими заголовками.</p>' + summary + original_summary
            + '<ul><li><a href="downloads/expanded-fulltext-review.csv" download>Решения и поисковые совпадения CSV</a></li>'
              '<li><a href="downloads/expanded-fulltext-validation.json" download>Страновые результаты и протокол JSON</a></li>'
              '</ul></section>')


def fulltext_rules_html(report):
    observed = report["test"]
    table_html = table(("Способ поиска", "О памяти", "Прочие", "Пропуски"), [
        (label, row["hits"], row["false"], row["missed"]) for code, label in RULES_ROUTES.items()
        for row in (observed["routes"][code],)], "Новая контрольная выборка по СНГ без России")
    boundary = report["boundary_as_context"]
    return ('<section id="fulltext-rules"><h2>Проверка доработанных правил полнотекстового поиска</h2>'
            f'<p>Из {report["selected"]} отобранных адресов сопоставимы {observed["readable"]}. '
            f'В этой части вручную подтверждено {observed["confirmed"]} тематических публикаций. '
            'Для обеих версий правил использованы одни и те же материалы. Новых запросов к GDELT — 0.</p>'
            + table_html
            + f'<p>Если считать публикацию о выставке кукол контекстной, из {boundary["confirmed"]} тематических '
              f'публикаций прежнее объединение находит {boundary["routes"]["old_union"]["hits"]}, '
              f'новое — {boundary["routes"]["new_union"]["hits"]}.</p>'
            + '<ul><li><a href="downloads/fulltext-rules-validation-review.csv" download>Новая разметка и совпадения CSV</a></li>'
              '<li><a href="downloads/fulltext-rules-validation-misses.csv" download>Причины 13 предыдущих пропусков CSV</a></li>'
              '<li><a href="downloads/fulltext-rules-validation.json" download>Протокол и расчёты JSON</a></li></ul></section>')


def semantic_html(report):
    observed = report["test"]
    table_html = table(("Способ поиска", "Выдача", "О памяти", "Прочие", "Пропуски"), [
        (label, row["yield"], row["hits"], row["false"], row["missed"]) for code, label in SEMANTIC_ROUTES.items()
        for row in (observed["routes"][code],)], "Сравнение семантического поиска и текущих правил")
    return ('<section id="semantic-control"><h2>Семантический поиск</h2>'
            f'<p>Из {report["selected"]} новых URL сопоставимы {observed["readable"]}. '
            f'Подтверждено {observed["confirmed"]} тематических материалов. Общий объём выдачи при основном сравнении — '
            f'{report["equal_budget"]}. Для обеих процедур использовались одинаковые URL.</p>' + table_html
            + '<ul><li><a href="downloads/semantic-control-review.csv" download>Новая разметка и ранги CSV</a></li>'
              '<li><a href="downloads/semantic-control-misses.csv" download>Разбор шести пропусков CSV</a></li>'
              '<li><a href="downloads/semantic-control-validation.json" download>Методика и расчёты JSON</a></li></ul></section>')


def build(output, release, evidence=EVIDENCE, report=REPORT):
    files = make_files(evidence, report)
    output.mkdir(parents=True, exist_ok=True)
    for name, content in files.items():
        path = output / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
    if release is not None:
        release.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=release.parent, suffix=".zip", delete=False) as handle:
            pending = Path(handle.name)
        try:
            with zipfile.ZipFile(pending, "w", zipfile.ZIP_DEFLATED) as archive:
                for name, body in sorted(files.items()):
                    entry = zipfile.ZipInfo(name, date_time=(2020, 1, 1, 0, 0, 0))
                    entry.compress_type = zipfile.ZIP_DEFLATED
                    archive.writestr(entry, body)
            pending.replace(release)
        finally:
            pending.unlink(missing_ok=True)
    print(f"Built {len(files)} files in {output}")


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--out", type=Path, default=DEFAULT_OUTPUT)
    cli.add_argument("--zip", type=Path, default=ROOT / "dist/GDELT_Public_Site.zip")
    cli.add_argument("--evidence", type=Path, default=EVIDENCE)
    cli.add_argument("--report", type=Path, default=REPORT)
    args = cli.parse_args()
    build(args.out, args.zip, args.evidence, args.report)
