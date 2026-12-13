"""Use official GKG 2.1 archives for metadata search and mention geography."""

import argparse
import hashlib
import html
import json
import re
import shutil
import uuid
import zipfile
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlsplit
from urllib.request import Request, urlopen

from catalog import ROOT, load_catalog
from gdelt_http import USER_AGENT, utc_now
from research import corpus_rows, day_bounds, load_run, normalize_url, save_run

ARCHIVE_ROOT = "https://data.gdeltproject.org/gdeltv2/"
ARCHIVE_NAME = re.compile(r"(\d{14})(\.translation)?\.gkg\.csv\.zip$")
TITLE = re.compile(r"<PAGE_TITLE>(.*?)</PAGE_TITLE>", flags=re.IGNORECASE | re.DOTALL)
LOCATION_TYPES = {"1": "страна", "2": "регион первого уровня (США)", "3": "населённый пункт (США)",
                  "4": "населённый пункт", "5": "регион первого уровня"}


def archive_info(path):
    match = ARCHIVE_NAME.fullmatch(Path(path).name)
    if not match:
        raise ValueError(f"Имя не соответствует архиву GKG 2.1: {Path(path).name}")
    bucket = datetime.strptime(match[1], "%Y%m%d%H%M%S").replace(tzinfo=timezone.utc)
    if bucket.minute % 15 or bucket.second:
        raise ValueError("GKG публикует 15-минутные архивы.")
    return {"file": Path(path).name, "url": ARCHIVE_ROOT + Path(path).name, "timestamp_utc": bucket.isoformat(),
            "variant": "translated" if match[2] else "main"}


def download_archive(data_dir, name):
    meta = archive_info(name)
    target = Path(data_dir) / "archives" / meta["file"]
    if target.is_file() and zipfile.is_zipfile(target):
        return target
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_name("." + target.name + "." + uuid.uuid4().hex)
    try:
        request = Request(meta["url"], headers={"User-Agent": USER_AGENT})
        with urlopen(request, timeout=30) as response, temporary.open("wb") as file:
            length = response.headers.get("Content-Length")
            if length and int(length) > 160 * 1024 * 1024:
                raise ValueError("Архив слишком велик для интерактивной загрузки.")
            shutil.copyfileobj(response, file, 256 * 1024)
        if not zipfile.is_zipfile(temporary):
            raise ValueError("Поставщик вернул ответ без ZIP-архива.")
        temporary.replace(target)
    finally:
        temporary.unlink(missing_ok=True)
    return target


def read_gkg(path):
    with zipfile.ZipFile(path) as archive:
        files = [item for item in archive.infolist() if item.filename.lower().endswith(".csv")]
        if len(files) != 1 or files[0].file_size > 500 * 1024 * 1024:
            raise ValueError(f"Неожиданное содержимое архива {Path(path).name}")
        with archive.open(files[0]) as stream:
            for line in stream:
                yield line.decode("utf-8", errors="replace").rstrip("\r\n").split("\t")


def parse_places(value):
    places = []
    for location in value.split(";"):
        fields = location.split("#")
        if len(fields) != 9 or not fields[1]:
            continue
        kind, name, country, adm1, adm2, lat, lon, feature, offset = fields
        try:
            lat, lon = float(lat), float(lon)
        except ValueError:
            continue
        # GKG may encode places at the centre of administrative units. Retain the resolution.
        if -90 <= lat <= 90 and -180 <= lon <= 180 and (lat or lon):
            places.append({"name": name, "country": country, "adm1": adm1, "adm2": adm2,
                           "latitude": lat, "longitude": lon, "feature": feature,
                           "resolution": LOCATION_TYPES.get(kind, "неизвестно"), "type": kind, "offset": offset})
    return places


def public_record(row, archive_file):
    title_match = TITLE.search(row[26])
    language = re.search(r"(?:^|;)srclc:([a-z]{2,3})", row[25], re.I)
    tone = row[15].split(",")[0]
    return {"gkg_id": row[0], "seendate": row[1], "domain": row[3], "url": row[4],
            "title": html.unescape(title_match[1]).strip() if title_match else "", "language": language[1] if language else "",
            "sourcecountry": "", "names": row[11], "organizations": row[13], "themes": row[7],
            "tone": float(tone) if re.fullmatch(r"-?\d+(?:\.\d+)?", tone) else None,
            "places": parse_places(row[10]), "archive": archive_file}


def geography(records, archives, source, requested_articles):
    points = {}
    seen = set()
    url_matches = set()
    record_urls = set()
    for record in records:
        url = normalize_url(record["url"])
        if not url:
            continue
        record_urls.add(url)
        for loc in record["places"]:
            key = (loc["name"], loc["country"], loc["type"], loc["latitude"], loc["longitude"])
            place_key = (url, key, loc["offset"])
            if place_key in seen:
                continue
            seen.add(place_key)
            url_matches.add(url)
            point = points.setdefault(key, {"location": {k: v for k, v in loc.items() if k != "offset"},
                                            "articles": set(), "mentions": 0})
            point["articles"].add(url)
            point["mentions"] += 1
    features = []
    for point in sorted(points.values(), key=lambda p: (-len(p["articles"]), p["location"]["name"])):
        loc = point["location"]
        features.append({"type": "Feature", "geometry": {"type": "Point", "coordinates": [loc["longitude"], loc["latitude"]]},
                         "properties": loc | {"articles": len(point["articles"]), "mentions": point["mentions"],
                                              "article_urls": sorted(point["articles"])}})
    status = "not_requested" if not archives else "ok" if features else "empty"
    return {"type": "FeatureCollection", "features": features, "status": status, "source": source, "archives": archives,
            "corpus_urls": requested_articles, "joined_urls": len(record_urls), "geocoded_urls": len(url_matches)}


def archive_scan(paths, topics=(), restrict_urls=None, lexicon=None):
    """Scan official GKG data. The keyword route uses titles and extracted names only."""
    rules = {t["id"]: [(term, re.compile(r"(?<!\w)" + re.escape(term) + r"(?!\w)", re.I))
                      for term in t["aliases"]] for t in topics}
    archive_stats, matches = [], []
    for path in sorted(set(map(Path, paths))):
        meta = archive_info(path)
        with path.open("rb") as stream:
            checksum = hashlib.file_digest(stream, "sha256").hexdigest()
        meta |= {"size": path.stat().st_size, "sha256": checksum, "rows": 0, "valid_urls": 0, "bad_rows": 0}
        for row in read_gkg(path):
            meta["rows"] += 1
            if len(row) != 27:
                meta["bad_rows"] += 1
                continue
            if not row[4].startswith(("http://", "https://")):
                continue
            if lexicon is not None and row[2] != "1":
                continue
            meta["valid_urls"] += 1
            if restrict_urls is not None:
                if normalize_url(row[4]) in restrict_urls:
                    matches.append(public_record(row, meta["file"]))
                continue
            title_match = TITLE.search(row[26])
            fields = ((html.unescape(title_match[1]) if title_match else ""), row[11], row[13])
            if lexicon is not None:
                hits, _ = lexicon.find(*fields)
                passages = {topic["id"]: sorted({term for _, term in hits[topic["entity"]]})
                            for topic in topics if topic["entity"] in hits}
            else:
                passages = {topic: sorted({term for term, expression in patterns if any(expression.search(s) for s in fields)})
                            for topic, patterns in rules.items()}
            if any(passages.values()):
                record = public_record(row, meta["file"])
                record["matched"] = {topic: terms for topic, terms in passages.items() if terms}
                matches.append(record)
        archive_stats.append(meta)
    return archive_stats, matches


def matching_archives(data_dir, run, archive_dir=None):
    low, high = day_bounds(run["settings"]["start"], run["settings"]["end"])
    archives = []
    for path in (Path(archive_dir) if archive_dir is not None else Path(data_dir) / "archives").glob("*.gkg.csv.zip"):
        stamp = datetime.fromisoformat(archive_info(path)["timestamp_utc"])
        if low <= stamp < high:
            archives.append(path)
    return sorted(archives)


def attach_geography(data_dir, run, paths=None):
    by_url = {article["normalized_url"] for article in run["articles"]}
    paths = matching_archives(data_dir, run) if paths is None else paths
    sources, rows = archive_scan(paths, restrict_urls=by_url) if by_url else ([], [])
    run["geography"] = geography(rows, sources, "GKG 2.1, точное соединение с URL корпуса", len(by_url))
    run["geography_records"] = rows
    save_run(data_dir, run)
    return run


def gkg_run(data_dir, paths, topic_ids, label="Пилот по метаданным GKG", run_id=None, queued=None):
    registry = load_catalog()
    topics = [t for t in registry["topics"] if t["id"] in topic_ids]
    if not paths or len(topics) != len(set(topic_ids)):
        raise ValueError("Требуются архивы и существующие идентификаторы тем.")
    lexicon = None
    alias_metadata = {}
    if queued:
        from analyze_extended import Lexicon

        data = (ROOT / "extended_aliases.json").read_bytes()
        alias_source = json.loads(data)
        entities = {t["entity"] for t in topics}
        lexicon = Lexicon([t for t in registry["topics"] if t["entity"] in entities], alias_source)
        alias_metadata = {"dictionary_version": alias_source["version"], "dictionary_sha256": hashlib.sha256(data).hexdigest()}
    sources, matches = archive_scan(paths, topics, lexicon=lexicon)
    stamps = [datetime.fromisoformat(item["timestamp_utc"]) for item in sources]
    settings = {"start": min(stamps).date().isoformat(), "end": max(stamps).date().isoformat(), "profile": "archive",
                "modes": ["GKGMetadata"], "topic_ids": topic_ids, "coverage": "Перечисленные 15-минутные архивы",
                "countries": [], "language": "", "registry_version": registry["version"]} | alias_metadata
    if queued:
        settings |= queued["settings"]
    articles, results, timeline = [], {}, []
    for topic in topics:
        records = [row for row in matches if topic["id"] in row["matched"]]
        rows = corpus_rows(records, topic["id"], "GKG 2.1 — совпадение в метаданных")
        articles.extend(rows)
        results[topic["id"]] = {
            "GKGMetadata": {"status": "ok" if rows else "empty", "records": len(rows)},
        }
        for meta in sources:
            unique = {normalize_url(row["url"]) for row in records if row["archive"] == meta["file"]}
            timeline.append({"topic_id": topic["id"], "mode": "GKGMetadata", "series": meta["variant"],
                             "time_utc": meta["timestamp_utc"], "value": len(unique - {""}),
                             "denominator": None, "global_share_pct": None})
    gps = geography(matches, sources, "GKG 2.1, упоминания внутри найденных документов", len({a["normalized_url"] for a in articles}))
    bucket_counts = Counter(rec["archive"] for rec in matches)
    observations = [{"topic_id": "", "mode": "GKGMetadata", "url": meta["url"],
                     "start_utc": meta["timestamp_utc"], "end_exclusive_utc": (
                         datetime.fromisoformat(meta["timestamp_utc"]) + timedelta(minutes=15)).isoformat(),
                     "row_count": bucket_counts[meta["file"]], "status": "ok", "origin": "archive",
                     "response_sha256": meta["sha256"], "archive_rows": meta["rows"]}
                    for meta in sources]
    run = {"id": queued["id"] if queued else run_id or uuid.uuid4().hex, "label": label,
           "source": "GDELT GKG 2.1 — архивы метаданных",
           "created_utc": queued["created_utc"] if queued else utc_now(), "finished_utc": utc_now(),
           "status": "ok" if articles else "empty",
           "settings": settings, "topics": [
               {"id": t["id"], "title": t["title"], "section": t["section"],
                "query": " / ".join(rule["phrase"] for rule in lexicon.rules[t["entity"]]),
                "rules": lexicon.rules[t["entity"]]} if lexicon else
               {"id": t["id"], "title": t["title"], "section": t["section"], "query": " / ".join(t["aliases"])}
               for t in topics],
           "results": results, "articles": articles, "timeline": timeline, "observations": observations,
           "geography": gps, "geography_records": matches, "archives": sources}
    save_run(data_dir, run)
    return run


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--data", default="data", type=Path)
    command = cli.add_subparsers(dest="action", required=True)
    search = command.add_parser("search")
    search.add_argument("--topics", nargs="+", required=True)
    search.add_argument("--files", nargs="+", required=True)
    search.add_argument("--label", default="Пилот по метаданным GKG")
    join = command.add_parser("attach")
    join.add_argument("run_id")
    join.add_argument("--files", nargs="+", required=True)
    arguments = cli.parse_args()
    files = [Path(name) if Path(name).is_file() else download_archive(arguments.data, name) for name in arguments.files]
    if arguments.action == "search":
        print(gkg_run(arguments.data, files, arguments.topics, arguments.label)["id"])
    else:
        existing = load_run(arguments.data, arguments.run_id)
        keep = set(map(Path, matching_archives(arguments.data, existing)))
        for file in files:
            low, high = day_bounds(existing["settings"]["start"], existing["settings"]["end"])
            stamp = datetime.fromisoformat(archive_info(file)["timestamp_utc"])
            if not low <= stamp < high:
                cli.error(f"Архив {file.name} находится за пределами периода корпуса.")
            keep.add(file)
        resulting = attach_geography(arguments.data, existing, keep)
        print(resulting["geography"]["joined_urls"])
