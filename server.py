"""Run the historical-memory research workspace on localhost."""

import argparse
import io
import json
import mimetypes
import queue
import re
import sqlite3
import threading
import zipfile
from contextlib import closing, contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

from archive_ingest import archives_for
from catalog import ROOT, build
from exports import ANNOTATION_COLUMNS, bundle, csv_bytes, json_bytes
from gdelt_http import utc_now, write_json
from gkg import attach_geography
from gkg_analysis import collect_paired
from research import VERDICTS, annotation_sample, load_run, make_run, retry_run, run_collection, save_run

STATIC = {"/": ROOT / "gdelt_queries.html", "/gdelt_queries.html": ROOT / "gdelt_queries.html",
          "/gdelt_queries.md": ROOT / "gdelt_queries.md"}
STATIC |= {"/web/" + name: ROOT / "web" / name for name in ("app.js", "style.css", "land.geojson")}


def read_annotations(data_dir, identifier):
    path = Path(data_dir) / "annotations" / f"{identifier}.json"
    return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else []


class Workspace:
    def __init__(self, path, *, attach_archives=True, archive_dir=None, archive_limit=32):
        self.path = Path(path)
        self.path.mkdir(exist_ok=True, parents=True)
        self.attach_archives = attach_archives
        self.archive_dir = Path(archive_dir) if archive_dir else self.path / "archives" if attach_archives else None
        self.archive_limit = archive_limit
        self.jobs = queue.Queue()
        self.archive_jobs = queue.Queue()
        self.notes_lock = threading.Lock()
        pending = []
        for file in (self.path / "runs").glob("*.json"):
            if re.fullmatch(r"[a-f0-9]{32}", file.stem):
                run = load_run(self.path, file.stem)
                self.recover_run(run)
                if run["status"] in {"queued", "running"}:
                    pending.append(run)
        for run in sorted(pending, key=lambda row: (row["created_utc"], row["id"])):
            self.enqueue(run)
        for jobs in (self.jobs, self.archive_jobs):
            threading.Thread(target=self.worker, args=(jobs,), daemon=True).start()

    def enqueue(self, run):
        jobs = self.archive_jobs if "GKGMetadata" in run["settings"]["modes"] else self.jobs
        jobs.put(("collect", run["id"]))

    def recover_run(self, run):
        pass

    def collect(self, run):
        if "GKGMetadata" in run["settings"]["modes"]:
            return self.collect_archives(run)
        return run_collection(run, self.path)

    def collect_archives(self, run):
        paths = archives_for(self.archive_dir, run) if self.archive_dir is not None else []
        if not paths or len(paths) > self.archive_limit:
            run.update(status="archive_limit" if paths else "archive_unavailable",
                       finished_utc=utc_now(), available_archives=len(paths), maximum_archives=self.archive_limit)
            save_run(self.path, run)
            return run
        run["status"] = "running"
        save_run(self.path, run)
        return collect_paired(self.path, paths, run)

    def worker(self, jobs):
        while True:
            action, run_id = jobs.get()
            try:
                run = load_run(self.path, run_id)
                if action == "collect":
                    run = self.collect(run)
                if self.attach_archives and "GKGMetadata" not in run["settings"]["modes"]:
                    attach_geography(self.path, run)
            except Exception as exc:
                print(f"{action} {run_id} failed: {exc}", flush=True)
                try:
                    failed = load_run(self.path, run_id)
                    failed["job_error"] = str(exc)
                    if action == "collect":
                        failed.update(status="service_error", finished_utc=utc_now())
                    else:
                        failed["geography"] = {"status": "service_error", "features": [], "error": str(exc)}
                    save_run(self.path, failed)
                except (OSError, ValueError):
                    pass
            finally:
                jobs.task_done()

    def list_runs(self, limit=None, preferred=None):
        rows = []
        files = sorted((self.path / "runs").glob("*.json"), key=lambda f: f.stat().st_mtime, reverse=True)
        files = files[:limit]
        if preferred and re.fullmatch(r"[a-f0-9]{32}", preferred):
            preferred_file = self.path / "runs" / f"{preferred}.json"
            if preferred_file.is_file() and preferred_file not in files:
                files.append(preferred_file)
        for file in files:
            run = load_run(self.path, file.stem)
            selected = ("id", "source", "settings", "topics", "status", "created_utc", "finished_utc", "next_attempt_utc")
            rows.append({key: run.get(key) for key in selected} | {
                "label": run.get("label"), "articles": len(run.get("articles", [])),
                "points": len((run.get("geography") or {}).get("features", []))
            })
        return rows

    def submit(self, run):
        save_run(self.path, run)
        self.enqueue(run)
        return {"id": run["id"], "status": run["status"]}

    def annotation(self, run, body):
        verdict, coder = body.get("verdict"), str(body.get("coder", "")).strip()
        if verdict not in VERDICTS or not 1 <= len(coder) <= 80:
            raise ValueError("Укажите код разметчика и допустимую оценку.")
        article = next((a for a in run["articles"]
                        if a["id"] == body.get("article_id") and a["topic_id"] == body.get("topic_id")), None)
        if article is None:
            raise ValueError("Статья не входит в этот запуск.")
        new = {key: article[key] for key in ANNOTATION_COLUMNS if key in article}
        new.update(coder=coder, verdict=verdict, frame=str(body.get("frame") or "")[:200],
                   note=str(body.get("note") or "")[:2000], edited_utc=utc_now())
        with self.notes_lock:
            annotation = read_annotations(self.path, run["id"])
            key = (new["id"], new["topic_id"], new["coder"])
            annotation = [row for row in annotation if (row["id"], row["topic_id"], row["coder"]) != key]
            annotation.append(new)
            write_json(self.path / "annotations" / f"{run['id']}.json", annotation)
        return new


def compact_run(run):
    return run | {
        "observations": [{key: value for key, value in o.items() if key not in {"payload", "response_text"}}
                         for o in run["observations"]],
        "geography_records": [],
    }


RUN_PATH = re.compile(r"/api/runs/([a-f0-9]{32})(?:/(export|sample|annotations|geography|retry))?")


def read_api(workspace, path, *, limit=None, preferred=None):
    if path == "/api/runs":
        return 200, workspace.list_runs(limit, preferred), None, None
    match = RUN_PATH.fullmatch(path)
    if not match or match[2] in {"geography", "retry"}:
        return 404, {"error": "Страница не найдена."}, None, None
    run = load_run(workspace.path, match[1])
    operation = match[2]
    if operation == "sample":
        sample = csv_bytes(annotation_sample(run)["sample"], ANNOTATION_COLUMNS)
        return 200, sample, "text/csv; charset=utf-8", f"sample-{run['id']}.csv"
    if operation is None:
        return 200, compact_run(run), None, None
    annotations = read_annotations(workspace.path, run["id"])
    if operation == "annotations":
        return 200, annotations, None, None
    extended = workspace.path / "extended"
    study = extended / "statistics.json"
    package = extended / "GDELT_Extended_Evidence.zip"
    if study.is_file() and package.is_file() and json.loads(study.read_text(encoding="utf-8"))["run_id"] == run["id"]:
        contents = package.read_bytes()
        if annotations:
            copy = io.BytesIO(contents)
            with zipfile.ZipFile(copy, "a", zipfile.ZIP_DEFLATED) as output:
                output.writestr("workspace_annotations.csv", csv_bytes(annotations, ANNOTATION_COLUMNS))
            contents = copy.getvalue()
        return 200, contents, "application/zip", package.name
    return 200, bundle(run, annotations), "application/zip", f"gdelt-{run['id']}.zip"


def write_api(workspace, path, body):
    if path == "/api/runs":
        result = workspace.submit(make_run(body))
        return 200 if result.get("reused") else 202, result
    match = RUN_PATH.fullmatch(path)
    if not match or match[2] not in {"annotations", "geography", "sample", "retry"}:
        return 404, {"error": "Страница не найдена."}
    run = load_run(workspace.path, match[1])
    operation = match[2]
    if operation == "annotations":
        return 200, workspace.annotation(run, body)
    if operation == "sample":
        urls = body.get("known_urls", [])
        if not isinstance(urls, list) or len(urls) > 200 or any(not isinstance(url, str) for url in urls):
            raise ValueError("Передайте список контрольных URL.")
        return 200, annotation_sample(run, known_urls=urls)
    if operation == "retry":
        result = workspace.submit(retry_run(run))
        return 200 if result.get("reused") else 202, result
    if not workspace.attach_archives:
        raise ValueError("К серверу подключён опубликованный архив GKG. Откройте раздел «Инструмент».")
    if run["status"] in {"running", "queued"} or "GKGMetadata" in run["settings"]["modes"]:
        raise ValueError("Привязка архивов доступна для завершённого запуска DOC.")
    workspace.jobs.put(("geography", run["id"]))
    return 202, {"id": run["id"], "status": "queued"}


class Handler(BaseHTTPRequestHandler):
    workspace: Workspace

    def response(self, status, value, mime="application/json; charset=utf-8", filename=None):
        body = value if isinstance(value, bytes) else json_bytes(value)
        self.send_response(status)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Cache-Control", "no-store")
        if filename:
            self.send_header("Content-Disposition", f'attachment; filename="{filename}"')
        self.end_headers()
        self.wfile.write(body)

    def body_json(self):
        origin = self.headers.get("Origin")
        port = self.server.server_port
        if origin and origin not in {f"http://127.0.0.1:{port}", f"http://localhost:{port}"}:
            raise ValueError("Обращайтесь к API из локальной страницы проекта.")
        if self.headers.get("Content-Type", "").split(";")[0] != "application/json":
            raise ValueError("Ожидается JSON-запрос.")
        size = int(self.headers.get("Content-Length", "0"))
        if not 0 < size <= 50000:
            raise ValueError("Некорректный размер запроса.")
        value = json.loads(self.rfile.read(size))
        if not isinstance(value, dict):
            raise ValueError("Ожидается объект JSON.")
        return value

    def do_GET(self):
        path = urlsplit(self.path).path
        try:
            if path in STATIC:
                file = STATIC[path]
                mime = mimetypes.guess_type(file.name)[0] or "application/octet-stream"
                if file.suffix == ".geojson":
                    mime = "application/geo+json"
                self.response(200, file.read_bytes(), mime + "; charset=utf-8")
                return
            status, value, mime, filename = read_api(self.workspace, path)
            self.response(status, value, mime or "application/json; charset=utf-8", filename)
        except FileNotFoundError:
            self.response(404, {"error": "Запуск или файл не найден."})

    def do_POST(self):
        path = urlsplit(self.path).path
        try:
            status, value = write_api(self.workspace, path, self.body_json())
            self.response(status, value)
        except FileNotFoundError:
            self.response(404, {"error": "Запуск не найден."})
        except (ValueError, KeyError, TypeError) as exc:
            self.response(400, {"error": str(exc)})


@contextmanager
def workspace_lock(data_dir):
    data_dir.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(data_dir / "worker.sqlite3", timeout=1)) as lock:
        try:
            lock.execute("CREATE TABLE IF NOT EXISTS worker (flag INTEGER)")
            lock.execute("BEGIN EXCLUSIVE")
        except sqlite3.OperationalError as exc:
            raise SystemExit("Хранилище недоступно или уже обслуживается другим процессом.") from exc
        yield


def serve(port, data_dir):
    build(check=True)
    with workspace_lock(data_dir):
        Handler.workspace = Workspace(data_dir)
        with ThreadingHTTPServer(("127.0.0.1", port), Handler) as http:
            print(f"http://127.0.0.1:{http.server_port}", flush=True)
            try:
                http.serve_forever()
            except KeyboardInterrupt:
                pass


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--port", type=int, default=8765)
    cli.add_argument("--data", type=Path, default=ROOT / "data")
    arguments = cli.parse_args()
    serve(arguments.port, arguments.data)
