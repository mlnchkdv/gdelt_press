"""Export preserved runs with their evidence and metric definitions."""

import csv
import io
import json
import zipfile
from collections import Counter

from research import COLUMNS, annotation_sample

TIMELINE_COLUMNS = ("topic_id", "mode", "series", "time_utc", "value", "denominator", "global_share_pct",
                    "country_fips", "paired_slots", "matched_urls")
GKG_SERIES_COLUMNS = ("topic_id", "grain", "period_start_utc", "country_fips", "paired_slots", "matched_urls",
                      "baseline_urls", "share_pct", "tone_n", "tone_mean", "tone_median", "tone_low", "tone_high")
OBSERVATION_COLUMNS = ("topic_id", "mode", "origin", "status", "start_utc", "end_exclusive_utc",
                       "fetched_utc", "http_status", "row_count", "archive_rows", "url", "response_sha256", "error",
                       "retry_after_utc")
GRANT_COLUMNS = ("run_id", "topic_id", "topic_title", "start_utc", "end_utc", "source", "scope",
                 "country", "language", "unique_by_url", "annotation_records", "statuses")
ANNOTATION_COLUMNS = ("topic_id", "id", "url", "title", "sourcecountry", "language", "seen_utc",
                      "coder", "verdict", "frame", "note", "edited_utc")


def csv_bytes(rows, columns):
    buffer = io.StringIO(newline="")
    writer = csv.DictWriter(buffer, fieldnames=columns, extrasaction="ignore")
    writer.writeheader()
    for row in rows:
        clean = {}
        for key in columns:
            value = row.get(key)
            if isinstance(value, str) and value.lstrip().startswith(("=", "+", "-", "@")):
                value = "'" + value
            clean[key] = value
        writer.writerow(clean)
    return buffer.getvalue().encode("utf-8-sig")


def grant_rows(run, annotations):
    annotation_keys = {(a["topic_id"], a["id"]) for a in annotations}
    for topic in run["topics"]:
        topic_id = topic["id"]
        statuses = run["results"].get(topic_id, {})
        common = {"run_id": run["id"], "topic_id": topic_id, "topic_title": topic["title"],
                  "start_utc": run["settings"]["start"], "end_utc": run["settings"]["end"], "source": run["source"],
                  "statuses": ", ".join(f"{mode}={out['status']}" for mode, out in statuses.items())}
        articles = [a for a in run["articles"] if a["topic_id"] == topic_id]
        usable = {"ok", "empty", "limit"}
        article_statuses = {result["status"] for mode, result in statuses.items() if mode in {"ArtList", "GKGMetadata"}}
        article_statuses.update(o["status"] for o in run["observations"]
                                if o.get("topic_id") == topic_id and o["mode"] == "ArtList")
        yield common | {"scope": "all", "country": "", "language": "",
                        "unique_by_url": len(articles) if articles or usable & article_statuses else None,
                        "annotation_records": sum((topic_id, row["id"]) in annotation_keys for row in articles)}
        counts = Counter((row.get("sourcecountry") or "не определена", row.get("language") or "не определён")
                         for row in articles)
        annotated = Counter((row.get("sourcecountry") or "не определена", row.get("language") or "не определён")
                            for row in articles if (topic_id, row["id"]) in annotation_keys)
        for (country, language), count in sorted(counts.items()):
            yield common | {"scope": "country_language", "country": country, "language": language,
                            "unique_by_url": count, "annotation_records": annotated[country, language]}


def json_bytes(value):
    return (json.dumps(value, ensure_ascii=False, indent=2) + "\n").encode()


def bundle(run, annotations):
    files = {
        "articles.csv": csv_bytes(run["articles"], COLUMNS + (
            ("country_method", "country_2021", "tone", "match_fields", "match_evidence", "match_archives")
            if run.get("gkg_series") else ())),
        "timeline.csv": csv_bytes(run["timeline"], TIMELINE_COLUMNS),
        "coverage.csv": csv_bytes(run["observations"], OBSERVATION_COLUMNS),
        "grant.csv": csv_bytes(grant_rows(run, annotations), GRANT_COLUMNS),
        "annotations.csv": csv_bytes(annotations, ANNOTATION_COLUMNS),
        "coding_sample.csv": csv_bytes(annotation_sample(run)["sample"], ANNOTATION_COLUMNS),
        "run.json": json_bytes(run),
        "README.txt": (
            "Временные метки в UTC. Границы интервалов в coverage.csv полуоткрытые.\n"
            "seen_utc = время записи в индексе, published_utc = отдельно проверенная дата публикации.\n"
            "В timeline.csv value имеет единицу, заданную mode. TimelineVolRaw — количество, "
            "denominator — глобальная норма GDELT, global_share_pct — 100 × value / denominator.\n"
            "TimelineSourceCountry — показатель API по стране источника, формулу локального знаменателя "
            "нужно проверить для отдельного исследования. TimelineTone — средняя тональность публикаций.\n"
            "Пустая ячейка означает отсутствие подтверждённого значения.\n"
            "GKGMetadata — поиск в заголовках и извлечённых именах/организациях доступных архивов. "
            "Это отдельный метод, область покрытия задаётся перечисленными ZIP-файлами.\n"
            "grant.csv содержит общий итог по теме и строки по стране и языку. "
            "При суммировании выбирайте один scope. Сюжеты с совпадающими заголовками имеют story_candidate.\n"
            "В корпусе DOI/URL не восстанавливают исчезнувшие страницы. Список URL и заголовки остаются в выгрузке.\n"
        ).encode("utf-8-sig"),
    }
    if run.get("geography"):
        files["mentions.geojson"] = json_bytes(run["geography"])
    if "archive_coverage" in run:
        files["gkg_archive_days.csv"] = csv_bytes(run["archive_coverage"], ("day", "paired_slots", "unpaired_files"))
    if "gkg_series" in run:
        files["gkg_series.csv"] = csv_bytes(run["gkg_series"], GKG_SERIES_COLUMNS)
        files["README.txt"] += (
            "gkg_series.csv содержит дневные, недельные и итоговые строки. Недели привязаны к сетке "
            "выпуска, первая и последняя могут покрывать часть недели. Сравнение по стране использует "
            "число уникальных URL в парных архивах. tone_n — число URL с валидным V2Tone. "
            "Без пары числитель и знаменатели пусты. 'CIS9' обозначает СНГ без России.\n"
        ).encode("utf-8")
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, value in files.items():
            archive.writestr(name, value)
    return stream.getvalue()
