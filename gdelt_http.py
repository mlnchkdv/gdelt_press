"""Rate-limited access to the public GDELT DOC API."""

import hashlib
import json
import math
import os
import sqlite3
import time
import uuid
from contextlib import closing
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode
from urllib.request import Request, urlopen

DOC_URL = "https://api.gdeltproject.org/api/v2/doc/doc"
USER_AGENT = "Historical-Memory-Research/1.0 (small, cached academic queries)"
MIN_INTERVAL = 8.0
MAX_RESPONSE = 25 * 1024 * 1024


def utc_now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def write_json(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    try:
        temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


class RateDeferred(Exception):
    def __init__(self, ready):
        self.ready = ready


class SharedRateLimit:
    def __init__(self, path, seconds=MIN_INTERVAL, quotas=(), throttle_backoff=0):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.seconds = max(MIN_INTERVAL, seconds)
        self.quotas = tuple(quotas)
        self.throttle_backoff = throttle_backoff
        with closing(sqlite3.connect(self.path, timeout=30)) as db, db:
            db.execute("CREATE TABLE IF NOT EXISTS schedule (id INTEGER PRIMARY KEY CHECK(id=1), ready REAL)")
            db.execute("INSERT OR IGNORE INTO schedule VALUES (1, 0)")
            if self.quotas:
                db.execute("CREATE TABLE IF NOT EXISTS request_starts (started REAL NOT NULL)")
                db.execute("CREATE INDEX IF NOT EXISTS request_time ON request_starts (started)")
            if self.throttle_backoff:
                db.execute("CREATE TABLE IF NOT EXISTS throttle (id INTEGER PRIMARY KEY CHECK(id=1), hits INTEGER)")
                db.execute("INSERT OR IGNORE INTO throttle VALUES (1, 0)")

    def _ready(self, db, now):
        ready = db.execute("SELECT ready FROM schedule WHERE id=1").fetchone()[0]
        for window, limit in self.quotas:
            hit = db.execute(
                "SELECT started FROM request_starts WHERE started > ? "
                "ORDER BY started DESC LIMIT 1 OFFSET ?", (now - window, limit - 1)
            ).fetchone()
            if hit:
                ready = max(ready, hit[0] + window)
        return ready

    def next_ready(self):
        with closing(sqlite3.connect(self.path, timeout=30)) as db:
            return self._ready(db, time.time())

    def acquire(self, max_wait=None):
        deadline = None if max_wait is None else time.time() + max_wait
        while True:
            with closing(sqlite3.connect(self.path, timeout=30)) as db, db:
                db.execute("BEGIN IMMEDIATE")
                now = time.time()
                ready = self._ready(db, now)
                wait = ready - now
                if wait <= 0:
                    db.execute("UPDATE schedule SET ready=? WHERE id=1", (now + self.seconds,))
                    if self.quotas:
                        db.execute("DELETE FROM request_starts WHERE started <= ?",
                                   (now - max(window for window, _ in self.quotas),))
                        db.execute("INSERT INTO request_starts VALUES (?)", (now,))
                    return
                if deadline is not None and ready > deadline:
                    raise RateDeferred(ready)
            time.sleep(min(wait, 30))

    def postpone(self, seconds, *, throttled=False):
        with closing(sqlite3.connect(self.path, timeout=30)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            if throttled and self.throttle_backoff:
                db.execute("UPDATE throttle SET hits=min(hits+1, 6) WHERE id=1")
                hits = db.execute("SELECT hits FROM throttle WHERE id=1").fetchone()[0]
                seconds = max(seconds, min(3600, self.throttle_backoff * 2 ** (hits - 1)))
            db.execute("UPDATE schedule SET ready=max(ready, ?) WHERE id=1", (time.time() + seconds,))

    def succeeded(self):
        if self.throttle_backoff:
            with closing(sqlite3.connect(self.path, timeout=30)) as db, db:
                db.execute("UPDATE throttle SET hits=0 WHERE id=1")


def retry_after(value, fallback):
    try:
        seconds = float(value)
        return max(fallback, seconds) if math.isfinite(seconds) and seconds <= 10**11 else fallback
    except (ValueError, TypeError):
        try:
            return max(fallback, parsedate_to_datetime(value).timestamp() - time.time())
        except (ValueError, TypeError, OverflowError):
            return fallback


def validate_body(body, mode):
    value = json.loads(body)
    if not isinstance(value, dict):
        raise ValueError("GDELT вернул JSON неожиданной структуры.")
    if mode == "ArtList":
        if not isinstance(value.get("articles"), list):
            raise ValueError("В ответе GDELT отсутствует массив articles.")
        if any(not isinstance(article, dict) or not isinstance(article.get("url"), str) or not article["url"]
               for article in value["articles"]):
            raise ValueError("GDELT вернул записи без URL статьи.")
    else:
        if not isinstance(value.get("timeline"), list):
            raise ValueError("В ответе GDELT отсутствует массив timeline.")
        for series in value["timeline"]:
            if not isinstance(series, dict) or not isinstance(series.get("data"), list):
                raise ValueError("GDELT вернул временной ряд неожиданной структуры.")
            if any(not isinstance(point, dict) or not isinstance(point.get("date"), str)
                   or (point.get("value") is not None and type(point["value"]) not in (int, float))
                   for point in series["data"]):
                raise ValueError("В ответе GDELT есть некорректные точки ряда.")
    return value


class DocClient:
    def __init__(self, data_dir, attempts=3, timeout=20, *, limiter=None, max_wait=None, recent_cache_ttl=None,
                 opener=None):
        self.cache = Path(data_dir) / "cache" / "doc"
        self.limiter = limiter or SharedRateLimit(Path(data_dir) / "doc-rate.sqlite3")
        self.attempts = attempts
        self.timeout = timeout
        self.max_wait = max_wait
        self.recent_cache_ttl = recent_cache_ttl
        self.opener = opener

    def fetch(self, params, refresh=False):
        params = dict(params, format="json")
        url = DOC_URL + "?" + urlencode(sorted(params.items()), quote_via=quote)
        key = hashlib.sha256(url.encode()).hexdigest()
        cache_file = self.cache / (key + ".json")
        if not refresh and cache_file.is_file():
            cached = json.loads(cache_file.read_text(encoding="utf-8"))
            # Keep provisional responses fresh when GDELT was still indexing the requested days.
            fetched = datetime.fromisoformat(cached["fetched_utc"]).timestamp()
            end = params.get("enddatetime")
            end_time = datetime.strptime(end, "%Y%m%d%H%M%S").replace(tzinfo=timezone.utc).timestamp() if end else fetched
            if (self.recent_cache_ttl is None or end_time <= fetched - 3 * 86400
                    or time.time() - fetched < self.recent_cache_ttl):
                return cached | {"origin": "cache", "attempts": []}

        attempts = []
        for attempt in range(self.attempts):
            try:
                self.limiter.acquire(self.max_wait)
            except RateDeferred as exc:
                if attempts:
                    return result | {"retry_after_utc": datetime.fromtimestamp(exc.ready, timezone.utc).isoformat()}
                return {"mode": params["mode"], "url": url, "request": params, "fetched_utc": None,
                        "origin": "local", "status": "rate_limited", "http_status": None, "attempts": [],
                        "payload": None, "error": "Действует общий лимит сервера.",
                        "retry_after_utc": datetime.fromtimestamp(exc.ready, timezone.utc).isoformat()}
            started = utc_now()
            retry = False
            pause = min(90, 12 * 2 ** attempt)
            body = b""
            status, code, error, content_type, payload = "service_error", None, "", "", None
            try:
                request = Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"})
                with (self.opener or urlopen)(request, timeout=self.timeout) as response:
                    code = response.status
                    content_type = response.headers.get("Content-Type", "")
                    body = response.read(MAX_RESPONSE + 1)
                if len(body) > MAX_RESPONSE:
                    raise ValueError("Ответ превышает допустимый размер.")
                payload = validate_body(body, params["mode"])
                status = "ok"
            except HTTPError as exc:
                code = exc.code
                with exc:
                    body = exc.read(1024)
                content_type = exc.headers.get("Content-Type", "")
                retry = code in {408, 429, 500, 502, 503, 504}
                if code == 429:
                    status = "rate_limited"
                    pause = max(pause, 60)
                if retry:
                    pause = retry_after(exc.headers.get("Retry-After"), pause)
                error = f"HTTP {code}"
            except (TimeoutError, URLError, OSError) as exc:
                status, error, retry = "network_error", str(exc), True
            except ValueError as exc:
                status, error = "invalid_response", str(exc)
            attempts.append({"started_utc": started, "http_status": code, "status": status, "error": error})
            result = {
                "mode": params["mode"], "url": url, "request": params, "fetched_utc": utc_now(), "origin": "live",
                "status": status, "http_status": code, "content_type": content_type, "attempts": attempts,
                "response_sha256": hashlib.sha256(body).hexdigest() if body else None, "payload": payload,
                "response_text": body.decode("utf-8", "replace") if status == "ok" else body[:600].decode("utf-8", "replace"),
                "error": error,
            }
            if status == "ok":
                self.limiter.succeeded()
                write_json(cache_file, result)
                return result
            if not retry:
                break
            self.limiter.postpone(pause, throttled=code == 429)
            if status == "rate_limited":
                result["retry_after_utc"] = datetime.fromtimestamp(self.limiter.next_ready(), timezone.utc).isoformat()
            # A long Retry-After is respected by other jobs, while this request remains retryable later.
            if pause > 120:
                break
        return result
