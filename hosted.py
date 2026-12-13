"""Serve the public study and a protected research workspace with Waitress."""

import argparse
import hashlib
import hmac
import json
import logging
import math
import mimetypes
import os
import re
import threading
import time
from collections import Counter
from datetime import date, datetime, timezone
from http import HTTPStatus
from http.cookies import CookieError, SimpleCookie
from pathlib import Path
from shutil import disk_usage
from urllib.parse import parse_qs, quote, urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, build_opener

from build_site import DEFAULT_OUTPUT
from catalog import ROOT
from exports import json_bytes
from gdelt_http import DocClient, SharedRateLimit
from research import load_run, run_collection, save_run
from server import STATIC, Workspace, read_api, workspace_lock, write_api

MAX_TOPICS = 2
MAX_DAYS = 31
ARTLIST_BUDGET = 4
QUEUE_LIMIT = 4
JOBS_PER_HOUR = 8
SESSION_SECONDS = 12 * 3600
COOKIE = "gdelt_session"
BODY_LIMIT = 50_000
QUERY_LIMIT = 5_000
HOUR = 3600
RECENT_CACHE_SECONDS = HOUR


class Busy(Exception):
    def __init__(self, message, seconds):
        super().__init__(message)
        self.seconds = max(1, math.ceil(seconds))


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        # A redirect would issue an extra request outside the DOC quota.
        return None


class ResumingClient:
    def __init__(self, client, observations):
        self.client = client
        self.retained = {tuple(sorted(entry["request"].items())): entry for entry in observations
                         if entry.get("request") and entry.get("payload") is not None}

    def fetch(self, params):
        retained = self.retained.get(tuple(sorted(dict(params, format="json").items())))
        if retained is None:
            return self.client.fetch(params)
        return retained | {"status": "ok", "origin": "resumed", "attempts": []}


class HostedWorkspace(Workspace):
    def __init__(self, path, *, interval=10, hourly=40, daily=240, opener=None, archive_dir=None):
        self.admissions = {}
        self.admission_lock = threading.Lock()
        self.limiter = SharedRateLimit(Path(path) / "doc-rate.sqlite3", interval,
                                      quotas=((HOUR, hourly), (24 * HOUR, daily)), throttle_backoff=120)
        self.client = DocClient(path, attempts=2, limiter=self.limiter, max_wait=25,
                                recent_cache_ttl=RECENT_CACHE_SECONDS, opener=opener or build_opener(NoRedirect()).open)
        self.hourly, self.daily = hourly, daily
        super().__init__(path, attach_archives=False, archive_dir=archive_dir)

    def recover_run(self, run):
        submitted = datetime.fromisoformat(run["created_utc"]).timestamp()
        if submitted > time.time() - HOUR or run["status"] in {"queued", "running"}:
            self.admissions[run["id"]] = (submitted, run["settings"])
        if run["status"] == "running":
            save_run(self.path, run | {"status": "queued"})

    def enqueue(self, run):
        wait_until = run.get("next_attempt_utc")
        wait = datetime.fromisoformat(wait_until).timestamp() - time.time() if wait_until else 0
        if wait > 0 and "GKGMetadata" not in run["settings"]["modes"]:
            timer = threading.Timer(wait, super().enqueue, args=(run,))
            timer.daemon = True
            timer.start()
        else:
            super().enqueue(run)

    def collect(self, run):
        if "GKGMetadata" in run["settings"]["modes"]:
            return self.collect_archives(run)
        run.pop("next_attempt_utc", None)
        observations = run["observations"]
        if run.get("prior_run"):
            previous = load_run(self.path, run["prior_run"])
            if previous["status"] not in {"ok", "empty"}:
                observations = previous["observations"] + observations
        result = run_collection(run, self.path, client=ResumingClient(self.client, observations))
        deferred = next((entry["retry_after_utc"] for entry in result["observations"]
                         if entry.get("origin") == "local" and entry.get("status") == "rate_limited"
                         and entry.get("retry_after_utc")), None)
        if deferred:
            result.update(status="queued", finished_utc=None, next_attempt_utc=deferred)
            save_run(self.path, result)
            self.enqueue(result)
        return result

    def submit(self, run):
        settings = run["settings"]
        if len(settings["topic_ids"]) > MAX_TOPICS:
            raise ValueError(f"В одном запуске можно сравнить до {MAX_TOPICS} тем.")
        if (date.fromisoformat(settings["end"]) - date.fromisoformat(settings["start"])).days >= MAX_DAYS:
            raise ValueError(f"Выберите период до {MAX_DAYS} дней включительно.")
        if "ArtList" in settings["modes"] and settings["request_budget"] > ARTLIST_BUDGET:
            raise ValueError(f"Бюджет ArtList составляет до {ARTLIST_BUDGET} запросов на тему.")

        with self.admission_lock:
            now = time.time()
            recent, active = [], 0
            for identifier, (submitted, previous_settings) in list(self.admissions.items()):
                prior = load_run(self.path, identifier)
                pending = prior["status"] in {"queued", "running"}
                if submitted > now - HOUR:
                    recent.append(submitted)
                elif not pending:
                    del self.admissions[identifier]
                    continue
                active += pending
                if settings == previous_settings and (pending or self.reusable(prior, now)):
                    return {"id": identifier, "status": prior["status"], "reused": True}
            if active >= QUEUE_LIMIT:
                raise Busy("Очередь заполнена. Повторите отправку после завершения одного из запусков.",
                           max(30, self.limiter.next_ready() - now))
            if len(recent) >= JOBS_PER_HOUR:
                raise Busy("Исчерпан часовой бюджет запусков рабочей группы.", min(recent) + HOUR - now)
            run["created_utc"] = datetime.now(timezone.utc).isoformat()
            result = super().submit(run)
            self.recover_run(run)
            return result

    @staticmethod
    def reusable(run, now):
        return ("GKGMetadata" not in run["settings"]["modes"] and run["status"] in {"ok", "empty"} and run["finished_utc"]
                and datetime.fromisoformat(run["finished_utc"]).timestamp() >= now - 900)

    def retry_at(self):
        ready = self.limiter.next_ready()
        return datetime.fromtimestamp(ready, timezone.utc).isoformat() if ready > time.time() + 2 else None

    def limits(self):
        return {
            "topics": MAX_TOPICS, "days": MAX_DAYS, "artlist_budget": ARTLIST_BUDGET,
            "queue": QUEUE_LIMIT, "jobs_per_hour": JOBS_PER_HOUR,
            "interval_seconds": self.limiter.seconds, "requests_per_hour": self.hourly, "requests_per_day": self.daily,
            "archive_enabled": self.archive_dir is not None and self.archive_dir.is_dir(), "archive_limit": self.archive_limit,
        }

    def operations_status(self):
        recent = self.list_runs(limit=50)
        counts = Counter(run["status"] for run in recent)
        return {"limits": self.limits(), "doc_next_request_utc": self.retry_at(),
                "queued_doc": self.jobs.qsize(), "queued_gkg": self.archive_jobs.qsize(),
                "deferred_doc": sum(run["status"] == "queued" and run["next_attempt_utc"] is not None
                                    for run in recent),
                "recent_run_statuses": dict(counts), "recent_run_count": sum(counts.values()),
                "free_bytes": disk_usage(self.path).free}


def validated_origin(value):
    parsed = urlsplit(value)
    if (value != f"{parsed.scheme}://{parsed.netloc}" or not parsed.hostname
            or parsed.scheme not in {"https", "http"}
            or (parsed.scheme == "http" and parsed.hostname not in {"127.0.0.1", "localhost"})):
        raise ValueError("GDELT_PUBLIC_ORIGIN должен содержать HTTPS-домен без завершающего слеша.")
    if not re.fullmatch(r"[a-z0-9.-]+(?::[0-9]+)?", parsed.netloc) or parsed.port == 0:
        raise ValueError("Укажите домен в нижнем регистре и корректный порт, если он необходим.")
    return parsed


def validate_key(key):
    if not re.fullmatch(r"[a-zA-Z0-9_-]{32,128}", key):
        raise ValueError("Сгенерируйте ключ командой python -c \"import secrets; print(secrets.token_urlsafe(32))\".")
    return key.encode("ascii")


class HostedSite:
    def __init__(self, workspace, site_dir, origin, access_key):
        parsed = validated_origin(origin)
        self.origin, self.host = origin, parsed.netloc
        self.secure = parsed.scheme == "https"
        self.workspace = workspace
        self.key = validate_key(access_key)
        self.signing_key = hmac.digest(self.key, b"GDELT workspace session v1", "sha256")
        root = Path(site_dir).resolve()
        release_path = root / "release.json"
        if not release_path.is_file():
            raise ValueError("Соберите публичный сайт командой python build_site.py.")
        manifest_bytes = release_path.read_bytes()
        release = json.loads(manifest_bytes)
        self.edition = release.get("edition")
        self.public = {"/release.json": release_path}
        self.overlays = {}
        for name in release["sha256"]:
            file = root / name
            if not file.resolve().is_relative_to(root) or not file.is_file():
                raise ValueError("Публичная сборка повреждена. Выполните python build_site.py.")
            body = file.read_bytes()
            if hashlib.sha256(body).hexdigest() != release["sha256"][name]:
                raise ValueError(f"Контрольный хеш файла выпуска не совпал: {name}")
            self.public["/" + name] = file
            if file.suffix == ".html":
                body = body.replace(b"<!-- hosted-navigation -->", '<a href="/research/">Новый запрос</a>'.encode())
                body = body.replace(b"<!-- hosted-explore -->",
                                    '<p><a class="button secondary" href="/research/">Запустить поиск DOC или GKG</a></p>'.encode())
                self.overlays[file] = body
                release["sha256"][name] = hashlib.sha256(body).hexdigest()
        if not {"/index.html", "/explore.html", "/report.html"} <= self.public.keys():
            raise ValueError("Соберите публичный сайт командой python build_site.py.")
        self.overlays[release_path] = json_bytes(release | {
            "profile": "hosted", "snapshot_manifest_sha256": hashlib.sha256(manifest_bytes).hexdigest(),
        })
        self.private = {"/research" + route: file for route, file in STATIC.items()}

    def signed(self, expiry):
        signature = hmac.new(self.signing_key, expiry.encode("ascii"), hashlib.sha256).hexdigest()
        return f"{expiry}.{signature}"

    def authorized(self, value):
        try:
            entry = SimpleCookie(value).get(COOKIE)
        except CookieError:
            return False
        if not entry or not re.fullmatch(r"[0-9]{1,11}\.[0-9a-f]{64}", entry.value):
            return False
        expiry = entry.value.split(".", 1)[0]
        return int(expiry) > time.time() and hmac.compare_digest(entry.value, self.signed(expiry))

    def cookie(self, clear=False):
        life = 0 if clear else SESSION_SECONDS
        token = "" if clear else self.signed(str(int(time.time()) + life))
        return f"{COOKIE}={token}; Path=/; Max-Age={life}; HttpOnly; SameSite=Strict" + ("; Secure" if self.secure else "")

    def __call__(self, env, start_response):
        try:
            status, body, mime, extra = self.route(env)
        except Busy as exc:
            status, body, mime, extra = 429, {"error": str(exc)}, None, [("Retry-After", str(exc.seconds))]
        except FileNotFoundError:
            status, body, mime, extra = 404, {"error": "Запуск или файл не найден."}, None, []
        except (ValueError, KeyError, TypeError) as exc:
            status, body, mime, extra = 400, {"error": str(exc)}, None, []
        except Exception:
            logging.exception("Request could not be served")
            status, body, mime, extra = 500, {"error": "Внутренняя ошибка сервера."}, None, []
        if not isinstance(body, bytes):
            body = json_bytes(body)
        headers = [
            ("Content-Type", mime or "application/json; charset=utf-8"), ("Content-Length", str(len(body))),
            ("X-Content-Type-Options", "nosniff"), ("Referrer-Policy", "same-origin"),
            ("Content-Security-Policy", "default-src 'none'; script-src 'self'; style-src 'self'; "
             "img-src 'self' data: blob:; connect-src 'self'; object-src 'none'; frame-ancestors 'none'; "
             "base-uri 'none'; form-action 'self'"),
        ]
        if self.secure:
            headers.append(("Strict-Transport-Security", "max-age=31536000"))
        if not any(name == "Cache-Control" for name, _ in extra):
            headers.append(("Cache-Control", "no-store"))
        start_response(f"{status} {HTTPStatus(status).phrase}", headers + extra)
        return [b"" if env["REQUEST_METHOD"] == "HEAD" else body]

    def route(self, env):
        path, method = env["PATH_INFO"], env["REQUEST_METHOD"]
        if env.get("HTTP_HOST", "").lower() != self.host:
            return 400, {"error": "Некорректный адрес сервера."}, None, []
        if method not in {"GET", "HEAD", "POST"}:
            return 405, {"error": "Метод не поддерживается."}, None, [("Allow", "GET, HEAD, POST")]
        if method == "POST" and env.get("HTTP_ORIGIN") != self.origin:
            return 403, {"error": "Отправьте запрос со страницы исследовательского инструмента."}, None, []
        if path == "/healthz" and method != "POST":
            return 200, {"status": "ok"}, None, []
        if path == "/research":
            query = quote(env.get("QUERY_STRING", "")[:QUERY_LIMIT], safe="=&+%,-_.~")
            return self.redirect("/research/" + ("?" + query if query else ""))
        if path == "/research/login":
            return self.login(env)
        if path.startswith(("/research/", "/api/")):
            if not self.authorized(env.get("HTTP_COOKIE", "")):
                if path.startswith("/research/"):
                    destination = "/research/login"
                    # Preserve shared configuration on a fresh browser without accepting open redirects.
                    if path == "/research/" and env.get("QUERY_STRING"):
                        destination += "?" + urlencode({"config": env["QUERY_STRING"][:QUERY_LIMIT]})
                    return self.redirect(destination)
                return 401, {"error": "Сессия истекла. Войдите в исследовательский инструмент."}, None, []
            if path == "/research/logout" and method == "POST":
                return self.redirect("/research/login", self.cookie(clear=True))
            if path.startswith("/api/"):
                return self.api(env)
            if method != "POST" and path in self.private:
                return self.asset(self.private[path], private=True)
        if method != "POST" and (path == "/" or path in self.public):
            return self.asset(self.public["/index.html" if path == "/" else path])
        return 404, {"error": "Страница не найдена."}, None, []

    @staticmethod
    def redirect(location, cookie=None):
        headers = [("Location", location)]
        if cookie:
            headers.append(("Set-Cookie", cookie))
        return 303, b"", "text/plain; charset=utf-8", headers

    def login(self, env):
        if env["REQUEST_METHOD"] != "POST":
            return self.login_page()
        fields = parse_qs(self.body(env, "application/x-www-form-urlencoded", 1024).decode("utf-8"),
                          max_num_fields=4)
        candidate = fields.get("key", [""])[0].encode("utf-8")
        if not hmac.compare_digest(hashlib.sha256(candidate).digest(), hashlib.sha256(self.key).digest()):
            return self.login_page("Ключ не принят. Проверьте его и повторите вход.", status=401)
        config = parse_qs(env.get("QUERY_STRING", ""), max_num_fields=4).get("config", [""])[0]
        query = quote(config[:QUERY_LIMIT], safe="=&+%,-_.~")
        return self.redirect("/research/" + ("?" + query if query else ""), self.cookie())

    @staticmethod
    def login_page(error="", status=200):
        page = (ROOT / "web/login.html").read_bytes()
        return status, page.replace(b"<!-- login-error -->", error.encode("utf-8")), "text/html; charset=utf-8", []

    @staticmethod
    def body(env, mime, limit=BODY_LIMIT):
        length = int(env.get("CONTENT_LENGTH") or "0")
        if env.get("CONTENT_TYPE", "").partition(";")[0] != mime or not 1 <= length <= limit:
            raise ValueError("Неподдерживаемый тип или размер запроса.")
        return env["wsgi.input"].read(length)

    def api(self, env):
        path = env["PATH_INFO"]
        if path == "/api/ops/status":
            if env["REQUEST_METHOD"] == "POST":
                return 405, {"error": "Метод не поддерживается."}, None, [("Allow", "GET, HEAD")]
            return 200, self.workspace.operations_status() | {"edition": self.edition}, None, []
        if env["REQUEST_METHOD"] == "POST":
            body = json.loads(self.body(env, "application/json"))
            if not isinstance(body, dict):
                raise ValueError("Ожидается объект JSON.")
            if path == "/api/runs" and "request_budget" not in body:
                body["request_budget"] = ARTLIST_BUDGET
            status, value = write_api(self.workspace, path, body)
            return status, value, None, []
        preferred = parse_qs(env.get("QUERY_STRING", ""), max_num_fields=4).get("run", [None])[0]
        status, value, mime, filename = read_api(self.workspace, path, limit=50, preferred=preferred)
        if status == 200 and isinstance(value, dict) and value.get("status") == "queued":
            value["wait_until_utc"] = value.get("next_attempt_utc") or self.workspace.retry_at()
        extra = [("Content-Disposition", f'attachment; filename="{filename}"')] if filename else []
        return status, value, mime, extra

    def asset(self, file, private=False):
        body = self.overlays[file] if not private and file in self.overlays else file.read_bytes()
        mime = mimetypes.guess_type(file.name)[0] or "application/octet-stream"
        mime = {".geojson": "application/geo+json", ".md": "text/plain", ".js": "text/javascript",
                ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document"}.get(file.suffix, mime)
        if mime.startswith("text/"):
            mime += "; charset=utf-8"
        if private and file.suffix == ".html":
            options = self.workspace.limits()
            nav = ('<nav class="actions" aria-label="Разделы сайта"><a class="text-link" href="/explore.html">'
                   'Архив и отчёт</a><form method="post" action="/research/logout">'
                   '<button class="quiet" type="submit">Выйти</button></form></nav>')
            settings = json.dumps(options)
            banner = ('<p class="notice">За запуск можно выбрать до {topics} тем и период до {days} дня. До {artlist_budget} запросов '
                      'ArtList на тему. В очереди до {queue} запусков, включая выполняемый.</p>'
                      '<script type="application/json" id="hosting-limits">{settings}</script>').format(
                          **options, settings=settings)
            body = body.replace(b"<!-- hosted-masthead -->", nav.encode()).replace(b"<!-- hosted-limits -->", banner.encode())
        extra = [] if private else [("Cache-Control", "public, max-age=300")]
        if file.suffix in {".docx", ".zip"}:
            extra.append(("Content-Disposition", f'attachment; filename="{file.name}"'))
        return 200, body, mime, extra


def bounded_env(name, default, low, high):
    value = int(os.environ.get(name, default))
    if not low <= value <= high:
        raise ValueError(f"{name} должен составлять от {low} до {high}.")
    return value


def main():
    from waitress import serve

    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--listen", default="127.0.0.1")
    cli.add_argument("--port", type=int, default=8080)
    cli.add_argument("--data", type=Path, default=ROOT / "data-hosted")
    cli.add_argument("--site", type=Path, default=DEFAULT_OUTPUT)
    cli.add_argument("--archives-dir", type=Path, default=os.environ.get("GDELT_ARCHIVES_DIR") or None)
    args = cli.parse_args()
    try:
        origin = os.environ.get("GDELT_PUBLIC_ORIGIN", "")
        key = os.environ.get("GDELT_ACCESS_KEY", "")
        parsed = validated_origin(origin)
        validate_key(key)
        if parsed.scheme == "http" and args.listen != "127.0.0.1":
            raise ValueError("Тестовый HTTP-режим доступен только на 127.0.0.1.")
        interval = bounded_env("GDELT_REQUEST_INTERVAL", 10, 10, 600)
        hourly = bounded_env("GDELT_HOURLY_LIMIT", 40, 1, 40)
        daily = bounded_env("GDELT_DAILY_LIMIT", 240, 1, 240)
    except ValueError as exc:
        cli.error(str(exc))
    with workspace_lock(args.data):
        workspace = HostedWorkspace(args.data, interval=interval, hourly=hourly, daily=daily, archive_dir=args.archives_dir)
        site = HostedSite(workspace, args.site, origin, key)
        serve(site, host=args.listen, port=args.port, threads=4, max_request_header_size=16_384,
              max_request_body_size=BODY_LIMIT, channel_timeout=45, expose_tracebacks=False)


if __name__ == "__main__":
    main()
