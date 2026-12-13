"""Repeatable DOC collection, corpus cleaning, and run metadata."""

import hashlib
import json
import re
import unicodedata
import uuid
from collections import defaultdict
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from catalog import PROFILES, load_catalog
from gdelt_http import DocClient, utc_now, write_json

MODES = ("ArtList", "TimelineVolRaw", "TimelineSourceCountry", "TimelineTone")
TRACKERS = {"fbclid", "gclid", "dclid", "mc_cid", "mc_eid", "msclkid"}
COLUMNS = ("id", "topic_id", "title", "url", "normalized_url", "domain", "sourcecountry", "language",
           "seen_utc", "published_utc", "publication_time_source", "story_candidate", "url_occurrences", "evidence")
VERDICTS = {"memory", "mention_only", "irrelevant", "unavailable", "uncertain"}


def normalize_url(value):
    try:
        parts = urlsplit(value.strip())
        host, port = parts.hostname, parts.port
    except ValueError:
        return ""
    if parts.scheme not in {"http", "https"} or not host or parts.username or parts.password:
        return ""
    host = host.lower()
    if host.startswith("www."):
        host = host[4:]
    if ":" in host:
        host = f"[{host}]"
    if port and (parts.scheme, port) not in {("http", 80), ("https", 443)}:
        host += f":{port}"
    query = [(key, item) for key, item in parse_qsl(parts.query, keep_blank_values=True)
             if not (key.lower().startswith("utm_") or key.lower() in TRACKERS)]
    return urlunsplit(("https", host, parts.path or "/", urlencode(sorted(query)), ""))


def story_key(title):
    words = re.sub(r"[\W_]+", " ", unicodedata.normalize("NFKC", title).casefold()).strip()
    return hashlib.sha256(words.encode()).hexdigest()[:14] if len(words) >= 20 else ""


def iso_timestamp(value):
    if not value:
        return ""
    for form in ("%Y%m%dT%H%M%SZ", "%Y%m%d%H%M%S", "%Y-%m-%dT%H:%M:%SZ"):
        try:
            return datetime.strptime(value, form).replace(tzinfo=timezone.utc).isoformat()
        except ValueError:
            continue
    return ""


def corpus_rows(records, topic_id, evidence="DOC ArtList"):
    index = {}
    for item in records:
        url = str(item.get("url") or "")
        normalized = normalize_url(url)
        if not normalized:
            continue
        title = str(item.get("title") or "").strip()
        seen = iso_timestamp(str(item.get("seendate") or ""))
        row = {
            "id": hashlib.sha256(normalized.encode()).hexdigest()[:24], "topic_id": topic_id,
            "title": title, "url": url, "normalized_url": normalized,
            "domain": item.get("domain", ""), "sourcecountry": item.get("sourcecountry", ""),
            "language": item.get("language", ""), "seen_utc": seen, "published_utc": "",
            "publication_time_source": "", "story_candidate": story_key(title),
            "url_occurrences": 1, "evidence": evidence,
        }
        if normalized in index:
            previous = index[normalized]
            row["url_occurrences"] += previous["url_occurrences"]
            if previous["seen_utc"] and (not seen or previous["seen_utc"] <= seen):
                row = previous | {"url_occurrences": row["url_occurrences"]}
        index[normalized] = row
    return sorted(index.values(), key=lambda row: (row["seen_utc"], row["normalized_url"]))


def day_bounds(start, end):
    low, high = date.fromisoformat(start), date.fromisoformat(end)
    if low < date(2017, 1, 1) or high < low or high > datetime.now(timezone.utc).date():
        raise ValueError("Укажите последовательные даты UTC с 01.01.2017 по сегодняшний день.")
    if (high - low).days > 3660:
        raise ValueError("Выберите период не длиннее десяти лет.")
    return datetime.combine(low, time(), timezone.utc), datetime.combine(high + timedelta(days=1), time(), timezone.utc)


def request_params(query, mode, start, end):
    return {"query": query, "mode": mode, "startdatetime": start.strftime("%Y%m%d%H%M%S"),
            "enddatetime": (end - timedelta(seconds=1)).strftime("%Y%m%d%H%M%S")}


def validated_settings(supplied):
    registry = load_catalog()
    topics = {topic["id"]: topic for topic in registry["topics"]}
    topic_ids = supplied.get("topic_ids", [])
    if not isinstance(topic_ids, list) or not 1 <= len(topic_ids) <= 8 or any(t not in topics for t in topic_ids):
        raise ValueError("Можно выбрать от одной до восьми тем сравнения.")
    source = supplied.get("source", "doc")
    if source not in ("doc", "archive"):
        raise ValueError("Выберите DOC API или архивы GKG.")
    start, end = supplied.get("start", ""), supplied.get("end", "")
    day_bounds(start, end)
    if source == "archive":
        if any(supplied.get(key) for key in ("countries", "language", "query")):
            raise ValueError("Архивный поиск использует варианты названий из карточек.")
        return {"topic_ids": list(dict.fromkeys(topic_ids)), "profile": "archive", "modes": ["GKGMetadata"],
                "start": start, "end": end, "countries": [], "language": "", "registry_version": registry["version"]}
    profile = supplied.get("profile", "mentions")
    if profile not in PROFILES:
        raise ValueError("Неизвестный тип запроса.")
    modes = supplied.get("modes", list(MODES))
    if not isinstance(modes, list) or not modes or any(mode not in MODES for mode in modes):
        raise ValueError("Укажите поддерживаемый режим DOC API.")
    countries = supplied.get("countries", [])
    if not isinstance(countries, list) or len(countries) > 10 or any(c not in registry["countries"] for c in countries):
        raise ValueError("Выберите коды стран из реестра.")
    lang = str(supplied.get("language", "")).strip().lower()
    if lang and not re.fullmatch(r"[a-z]{3}", lang):
        raise ValueError("Язык задаётся трёхбуквенным кодом GDELT.")
    override = str(supplied.get("query", "")).strip()
    if override and (len(topic_ids) != 1 or len(override) > 450 or any(ord(ch) < 32 for ch in override)):
        raise ValueError("Пользовательский запрос до 450 знаков применяется к одной теме.")
    if not override and any(profile not in topics[t]["queries"] for t in topic_ids):
        raise ValueError("У одной или нескольких тем отсутствует этот вариант запроса.")
    sort = supplied.get("sort", "DateAsc")
    if sort not in {"DateAsc", "DateDesc", "HybridRel"}:
        raise ValueError("Неизвестная сортировка.")
    maxrecords, budget, min_minutes = (int(supplied.get(k, default)) for k, default in
                                       (("maxrecords", 250), ("request_budget", 12), ("min_minutes", 60)))
    if not 1 <= maxrecords <= 250 or not 1 <= budget <= 120 or not 60 <= min_minutes <= 1440:
        raise ValueError("Проверьте лимит записей, бюджет и минимальный интервал.")
    return {
        "topic_ids": list(dict.fromkeys(topic_ids)), "profile": profile, "modes": list(dict.fromkeys(modes)),
        "countries": list(dict.fromkeys(countries)), "start": start, "end": end, "language": lang,
        "query": override, "sort": sort, "maxrecords": maxrecords, "request_budget": budget,
        "min_minutes": min_minutes, "registry_version": registry["version"],
    }


def search_query(base, countries, language):
    tokens = [base]
    scoped = [f"sourcecountry:{code}" for code in countries]
    if scoped:
        tokens.append("(" + " OR ".join(scoped) + ")" if len(scoped) > 1 else scoped[0])
    if language:
        tokens.append("sourcelang:" + language)
    return " ".join(tokens)


def make_run(settings):
    settings = validated_settings(settings)
    topics = {topic["id"]: topic for topic in load_catalog()["topics"]}
    archive = settings["profile"] == "archive"
    selection = []
    for topic_id in settings["topic_ids"]:
        topic = topics[topic_id]
        base = " / ".join(topic["aliases"]) if archive else settings["query"] or topic["queries"][settings["profile"]]
        selection.append({"id": topic_id, "entity": topic["entity"], "title": topic["title"],
                          "section": topic["section"], "base": base,
                          "query": search_query(base, settings["countries"], settings["language"])})
    return {"id": uuid.uuid4().hex, "source": "GDELT GKG 2.1 — архивы метаданных" if archive else "GDELT DOC 2.0 API",
            "settings": settings, "topics": selection,
            "created_utc": utc_now(), "finished_utc": None, "status": "queued", "results": {},
            "articles": [], "timeline": [], "observations": [], "geography": None}


def retry_run(original):
    if "GKGMetadata" in original["settings"]["modes"] or original["status"] in {"queued", "running"}:
        raise ValueError("Повтор доступен для завершённых запусков DOC API.")
    return {key: original[key] for key in ("source", "settings", "topics")} | {
        "id": uuid.uuid4().hex, "prior_run": original["id"], "created_utc": utc_now(), "finished_utc": None,
        "status": "queued", "results": {}, "articles": [], "timeline": [], "observations": [], "geography": None,
    }


def observation(result, topic, mode, start, end, rows, status=None):
    return result | {"topic_id": topic, "mode": mode, "start_utc": start.isoformat(), "end_exclusive_utc": end.isoformat(),
                     "row_count": rows, "status": status or result["status"]}


def collect_articles(client, topic, start, end, settings, log):
    pending = []
    current = start
    while current < end:
        boundary = min(end, current + timedelta(days=28))
        pending.append((current, boundary))
        current = boundary
    results = []
    while pending and len(results) < settings["request_budget"]:
        low, high = pending.pop(0)
        params = request_params(topic["query"], "ArtList", low, high)
        params.update(maxrecords=settings["maxrecords"], sort=settings["sort"])
        received = client.fetch(params)
        rows = (received["payload"] or {}).get("articles", [])
        status = received["status"]
        if status == "ok":
            status = "limit" if len(rows) >= settings["maxrecords"] else "ok" if rows else "empty"
        entry = observation(received, topic["id"], "ArtList", low, high, len(rows), status)
        log(entry)
        can_split = high - low >= timedelta(minutes=2 * settings["min_minutes"])
        index = len(results)
        results.append({"observation": entry, "rows": rows})
        if status == "rate_limited":
            break
        if status == "limit" and can_split and len(results) + len(pending) + 2 <= settings["request_budget"]:
            midpoint = low + (high - low) // 2
            midpoint = midpoint.replace(second=0, microsecond=0)
            results[index]["children"] = (low.isoformat(), midpoint.isoformat(), high.isoformat())
            pending[0:0] = [(low, midpoint), (midpoint, high)]
    postponed = results and results[-1]["observation"]["status"] == "rate_limited"
    for low, high in pending:
        entry = observation({"status": "deferred" if postponed else "budget", "url": "", "attempts": [],
                             "error": "Сбор отложен из-за лимита API." if postponed else "Исчерпан бюджет запросов.",
                             "payload": None, "origin": "local"}, topic["id"], "ArtList", low, high, 0)
        log(entry)
        results.append({"observation": entry, "rows": []})
    # Keep useful parent rows if a child failed. Omit a capped parent only when both branches are resolved.
    complete_intervals, records, statuses = set(), [], []
    for item in reversed(results):
        entry = item["observation"]
        interval = (entry["start_utc"], entry["end_exclusive_utc"])
        if "children" in item:
            low, middle, high = item["children"]
            if (low, middle) in complete_intervals and (middle, high) in complete_intervals:
                complete_intervals.add(interval)
                continue
        if entry["status"] in {"empty", "ok"}:
            complete_intervals.add(interval)
        statuses.append(entry["status"])
        records.extend(item["rows"])
    if "rate_limited" in statuses and not records:
        return records, "rate_limited"
    return records, combine_status(statuses)


def combine_status(statuses):
    if not statuses:
        return "not_requested"
    if all(s == "empty" for s in statuses):
        return "empty"
    if all(s in {"ok", "empty"} for s in statuses):
        return "ok"
    if len(set(statuses)) == 1:
        return statuses[0]
    return "partial"


def extract_timeline(entry):
    points = []
    mode = entry["mode"]
    for series in (entry["payload"] or {}).get("timeline", []):
        for point in series["data"]:
            position = iso_timestamp(point["date"])
            if not position:
                continue
            value, norm = point.get("value"), point.get("norm")
            points.append({
                "topic_id": entry["topic_id"], "mode": mode, "series": series.get("series", ""),
                "time_utc": position, "value": value, "denominator": norm if mode == "TimelineVolRaw" else None,
                "global_share_pct": 100 * value / norm if mode == "TimelineVolRaw"
                and type(norm) in (int, float) and norm > 0 and type(value) in (int, float) else None,
            })
    return sorted(points, key=lambda row: (row["series"], row["time_utc"]))


def save_run(data_dir, run):
    write_json(Path(data_dir) / "runs" / f"{run['id']}.json", run)


def run_collection(run, data_dir, client=None):
    settings = run["settings"]
    client = client or DocClient(data_dir)
    start, end = day_bounds(settings["start"], settings["end"])
    run.update(status="running", results={}, articles=[], timeline=[], observations=[])
    save_run(data_dir, run)

    def log(entry):
        run["observations"].append(entry)
        save_run(data_dir, run)

    rate_limited = False
    for topic in run["topics"]:
        modes = {}
        for mode in settings["modes"]:
            if rate_limited:
                modes[mode] = {"status": "deferred", "records": 0}
                continue
            if mode == "ArtList":
                articles, status = collect_articles(client, topic, start, end, settings, log)
                cleaned = corpus_rows(articles, topic["id"])
                run["articles"].extend(cleaned)
                modes[mode] = {"status": status, "records": len(cleaned)}
                rate_limited = any(o["status"] == "rate_limited" for o in run["observations"])
                continue
            received = client.fetch(request_params(topic["query"], mode, start, end))
            entry = observation(received, topic["id"], mode, start, end, 0)
            points = extract_timeline(entry)
            if entry["status"] == "ok" and not points:
                entry["status"] = "empty"
            entry["row_count"] = len(points)
            log(entry)
            run["timeline"].extend(points)
            modes[mode] = {"status": entry["status"], "records": len(points)}
            rate_limited = entry["status"] == "rate_limited"
        run["results"][topic["id"]] = modes
    run.update(status=combine_status([m["status"] for modes in run["results"].values() for m in modes.values()]),
               finished_utc=utc_now())
    save_run(data_dir, run)
    return run


def load_run(data_dir, run_id):
    if not re.fullmatch(r"[a-f0-9]{32}", run_id):
        raise ValueError("Некорректный идентификатор запуска.")
    return json.loads((Path(data_dir) / "runs" / f"{run_id}.json").read_text(encoding="utf-8"))


def annotation_sample(run, n_per_stratum=5, seed="historical-memory", known_urls=()):
    strata = defaultdict(list)
    for row in run["articles"]:
        strata[(row["topic_id"], row.get("sourcecountry") or "?", row.get("language") or "?")].append(row)
    selected = []
    for key, rows in sorted(strata.items()):
        selected.extend(sorted(rows, key=lambda row: hashlib.sha256(
            (seed + row["id"]).encode()).hexdigest())[:n_per_stratum])
    available = {row["normalized_url"] for row in run["articles"]}
    known = [{"url": url, "found": normalize_url(url) in available} for url in known_urls]
    return {"seed": seed, "per_stratum": n_per_stratum, "strata": len(strata), "sample": selected, "known_urls": known}
