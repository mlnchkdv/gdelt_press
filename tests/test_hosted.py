import hashlib
import io
import json
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlencode, urlsplit
from wsgiref.util import setup_testing_defaults

from build_site import EVIDENCE, REPORT, make_files
from gdelt_http import DocClient, RateDeferred, SharedRateLimit
from hosted import COOKIE, QUEUE_LIMIT, HostedSite, HostedWorkspace
from research import MODES, day_bounds, load_run, make_run, request_params, save_run
from server import workspace_lock

ORIGIN = "https://research.example.org"
KEY = "test" * 10
SETTINGS = {"topic_ids": ["i-01"], "start": "2025-11-07", "end": "2025-11-09", "modes": list(MODES)}
DOC_HEADERS = {"Content-Type": "application/json"}


class FixtureResponse(io.BytesIO):
    status = 200
    headers = DOC_HEADERS


def upstream(request, *, timeout):
    mode = parse_qs(urlsplit(request.full_url).query)["mode"][0]
    if mode == "ArtList":
        payload = {"articles": [{"url": "https://example.org/a", "title": "Article",
                                 "seendate": "20251107T123000Z"}]}
    else:
        value = {"TimelineVolRaw": 10, "TimelineSourceCountry": 4, "TimelineTone": -1.5}[mode]
        payload = {"timeline": [{"series": "Fixture", "data": [{"date": "20251107T120000Z",
                                                               "value": value, "norm": 200}]}]}
    return FixtureResponse(json.dumps(payload).encode())


class HostedTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        folder = tempfile.TemporaryDirectory()
        cls.addClassCleanup(folder.cleanup)
        cls.public = Path(folder.name)
        for name, body in make_files(EVIDENCE, REPORT).items():
            path = cls.public / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(body)

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.data = Path(folder.name)
        lower = patch("gdelt_http.MIN_INTERVAL", 0.01)
        lower.start()
        self.addCleanup(lower.stop)
        self.calls = []

    def opener(self, request, *, timeout):
        self.calls.append(request.full_url)
        return upstream(request, timeout=timeout)

    def app(self):
        workspace = HostedWorkspace(self.data, interval=0.01, opener=self.opener)
        return HostedSite(workspace, self.public, ORIGIN, KEY)

    @staticmethod
    def request(app, path, *, method="GET", body=b"", mime="application/json", headers=None):
        location = urlsplit(path)
        env = {"REQUEST_METHOD": method, "PATH_INFO": location.path, "QUERY_STRING": location.query,
               "HTTP_HOST": urlsplit(ORIGIN).netloc, "CONTENT_LENGTH": str(len(body)), "CONTENT_TYPE": mime,
               "wsgi.input": io.BytesIO(body)} | (headers or {})
        setup_testing_defaults(env)
        response = []
        content = b"".join(app(env, lambda status, values: response.extend([int(status.split()[0]), dict(values)])))
        return *response, content

    def login(self, app, path="/research/login"):
        status, headers, _ = self.request(app, path, method="POST",
                                          body=urlencode({"key": KEY}).encode(), mime="application/x-www-form-urlencoded",
                                          headers={"HTTP_ORIGIN": ORIGIN})
        self.assertEqual(status, 303)
        self.assertIn("HttpOnly; SameSite=Strict; Secure", headers["Set-Cookie"])
        return headers, {"HTTP_COOKIE": headers["Set-Cookie"].split(";", 1)[0], "HTTP_ORIGIN": ORIGIN}

    def test_public_report_manifest_and_protected_paths(self):
        app = self.app()
        status, _, report = self.request(app, "/report.html")
        self.assertEqual(status, 200)
        self.assertIn(b'href="/research/"', report)
        manifest = json.loads(self.request(app, "/release.json")[2])
        self.assertEqual(manifest["sha256"]["report.html"], hashlib.sha256(report).hexdigest())
        self.assertEqual(self.request(app, "/healthz")[0], 200)
        self.assertEqual(self.request(app, "/healthz", headers={"HTTP_HOST": "other.example"})[0], 400)
        self.assertEqual(self.request(app, "/api/runs")[0], 401)
        self.assertEqual(self.request(app, "/api/ops/status")[0], 401)
        self.assertEqual(self.request(app, "/data-hosted/doc-rate.sqlite3")[0], 404)
        self.assertEqual(self.request(app, "/research/login", method="POST")[0], 403)
        status, headers, _ = self.request(app, "/research/?topics=ii-01")
        self.assertEqual(status, 303)
        info, auth = self.login(app, headers["Location"])
        self.assertEqual(info["Location"], "/research/?topics=ii-01")
        self.assertEqual(self.request(app, "/api/runs", headers={"HTTP_COOKIE": auth["HTTP_COOKIE"] + "0"})[0], 401)
        self.assertEqual(self.request(app, "/api/runs", headers={"HTTP_COOKIE": f"{COOKIE}={app.signed('1')}"})[0], 401)
        status, headers, workspace = self.request(app, "/research/", headers=auth)
        self.assertEqual(status, 200)
        self.assertEqual(headers["Cache-Control"], "no-store")
        self.assertIn(b'id="hosting-limits"', workspace)
        status, headers, ops = self.request(app, "/api/ops/status", headers=auth)
        self.assertEqual(status, 200)
        self.assertEqual(headers["Cache-Control"], "no-store")
        self.assertEqual(json.loads(ops)["edition"], manifest["edition"])
        self.assertEqual(self.request(app, "/api/runs", method="POST", body=b"{}",
                                      headers=auth | {"HTTP_ORIGIN": "https://other.example"})[0], 403)
        status, headers, _ = self.request(app, "/research/logout", method="POST", headers=auth)
        self.assertEqual(status, 303)
        self.assertIn("Max-Age=0", headers["Set-Cookie"])
        self.assertEqual(self.calls, [])

    def test_all_doc_modes_and_reproducible_zip(self):
        app = self.app()
        _, auth = self.login(app)
        status, _, result = self.request(app, "/api/runs", method="POST",
                                         body=json.dumps(SETTINGS).encode(), headers=auth)
        self.assertEqual(status, 202)
        path = "/api/runs/" + json.loads(result)["id"]
        app.workspace.jobs.join()
        run = json.loads(self.request(app, path, headers=auth)[2])
        self.assertEqual(run["status"], "ok")
        self.assertEqual(len(self.calls), 4)
        self.assertEqual({row["mode"]: row["value"] for row in run["timeline"]},
                         {"TimelineVolRaw": 10, "TimelineSourceCountry": 4, "TimelineTone": -1.5})
        status, headers, package = self.request(app, path + "/export", headers=auth)
        self.assertEqual(status, 200)
        self.assertEqual(headers["Content-Type"], "application/zip")
        with zipfile.ZipFile(io.BytesIO(package)) as archive:
            self.assertIn("coverage.csv", archive.namelist())
            exported = json.loads(archive.read("run.json"))
            self.assertEqual(sum(bool(entry["payload"]) for entry in exported["observations"]), 4)
        status, _, result = self.request(app, "/api/runs", method="POST",
                                         body=json.dumps(SETTINGS).encode(), headers=auth)
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(result)["id"], run["id"])
        self.assertEqual(len(self.calls), 4)

    def test_archive_search_uses_local_zip_and_distinguishes_unavailable(self):
        source = self.data / "mount"
        source.mkdir()
        for marker in ("", ".translation"):
            with zipfile.ZipFile(source / f"20251107123000{marker}.gkg.csv.zip", "w") as archive:
                row = [""] * 27
                row[1:5] = ["20251107123000", "1", "example.org", "https://example.org/a"]
                row[15] = "3,4,1"
                row[26] = "<PAGE_TITLE>Петро Великий</PAGE_TITLE>"
                archive.writestr("source.csv", "\t".join(row) + "\n")
        workspace = HostedWorkspace(self.data, interval=0.01, opener=self.opener, archive_dir=source)
        workspace.limiter.postpone(60)
        app = HostedSite(workspace, self.public, ORIGIN, KEY)
        _, auth = self.login(app)
        for supplied, expected in ((SETTINGS, "ok"), (SETTINGS | {"start": "2025-11-08"}, "archive_unavailable")):
            status, _, response = self.request(app, "/api/runs", method="POST", headers=auth,
                                              body=json.dumps(supplied | {"source": "archive"}).encode())
            self.assertEqual(status, 202)
            workspace.archive_jobs.join()
            run = load_run(self.data, json.loads(response)["id"])
            self.assertEqual(run["status"], expected)
            self.assertEqual(run["settings"]["start"], supplied["start"])
            self.assertEqual(run["settings"]["end"], supplied["end"])
            if expected == "ok":
                self.assertEqual(run["articles"][0]["normalized_url"], "https://example.org/a")
                self.assertEqual(run["observations"][0]["origin"], "archive")
                self.assertEqual(len(run["settings"]["dictionary_sha256"]), 64)
                total = next(row for row in run["gkg_series"] if row["country_fips"] == "ALL" and row["grain"] == "all")
                self.assertEqual((total["paired_slots"], total["matched_urls"], total["baseline_urls"],
                                  total["tone_n"], total["tone_mean"]), (1, 1, 1, 1, 3))
                gap = next(row for row in run["gkg_series"] if row["country_fips"] == "ALL" and
                           row["grain"] == "day" and row["period_start_utc"] == "2025-11-08")
                self.assertEqual((gap["paired_slots"], gap["matched_urls"], gap["tone_n"]), (0, None, None))
                with zipfile.ZipFile(io.BytesIO(self.request(app, "/api/runs/" + run["id"] + "/export", headers=auth)[2])) as package:
                    self.assertIn("gkg_series.csv", package.namelist())
        self.assertEqual(self.calls, [])

    def test_full_queue_retains_pending_jobs(self):
        app = self.app()
        _, auth = self.login(app)
        workspace = app.workspace
        workspace.limiter.postpone(2.5)
        try:
            settings = SETTINGS | {"modes": ["TimelineTone"]}
            jobs = []
            for n in range(QUEUE_LIMIT):
                settings = settings | {"query": f"historical memory {n}"}
                jobs.append(workspace.submit(make_run(settings)))
            duplicate = workspace.submit(make_run(settings))
            self.assertTrue(duplicate["reused"])
            self.assertEqual(duplicate["id"], jobs[-1]["id"])
            status, _, queued = self.request(app, "/api/runs/" + jobs[-1]["id"], headers=auth)
            self.assertEqual(status, 200)
            self.assertEqual(json.loads(queued)["status"], "queued")
            status, headers, _ = self.request(app, "/api/runs", method="POST",
                                              body=json.dumps(settings | {"query": "different query"}).encode(),
                                              headers=auth)
            self.assertEqual(status, 429)
            self.assertGreater(int(headers["Retry-After"]), 0)
            oversized = settings | {"end": "2025-12-10"}
            self.assertEqual(self.request(app, "/api/runs", method="POST", headers=auth,
                                          body=json.dumps(oversized).encode())[0], 400)
            self.assertFalse(self.calls)
        finally:
            workspace.jobs.join()
        self.assertEqual(len(self.calls), QUEUE_LIMIT)

    def test_restart_recovers_running_job_and_uses_its_cache(self):
        run = make_run(SETTINGS | {"modes": ["TimelineTone"], "request_budget": 4})
        start, end = day_bounds(run["settings"]["start"], run["settings"]["end"])
        params = request_params(run["topics"][0]["query"], "TimelineTone", start, end)
        client = DocClient(self.data, opener=self.opener)
        self.assertEqual(client.fetch(params)["status"], "ok")
        client.limiter.postpone(0.1)
        save_run(self.data, run | {"status": "running"})
        app = self.app()
        app.workspace.jobs.join()
        recovered = load_run(self.data, run["id"])
        self.assertEqual(recovered["status"], "ok")
        self.assertEqual(recovered["observations"][0]["origin"], "cache")
        self.assertEqual(len(self.calls), 1)

    def test_long_quota_pause_does_not_block_cached_jobs(self):
        app = self.app()
        workspace = app.workspace
        cached = make_run(SETTINGS | {"modes": ["TimelineTone"], "query": "cached history"})
        span = day_bounds(cached["settings"]["start"], cached["settings"]["end"])
        workspace.client.fetch(request_params(cached["topics"][0]["query"], "TimelineTone", *span))
        workspace.limiter.postpone(180)
        missed = make_run(SETTINGS | {"modes": ["TimelineTone"], "query": "uncached history"})
        workspace.submit(missed)
        workspace.submit(cached)
        workspace.jobs.join()
        waiting = load_run(self.data, missed["id"])
        finished = load_run(self.data, cached["id"])
        self.assertEqual(waiting["status"], "queued")
        self.assertTrue(waiting["next_attempt_utc"])
        self.assertEqual(finished["status"], "ok")
        self.assertEqual(finished["observations"][0]["origin"], "cache")
        self.assertEqual(len(self.calls), 1)

    def test_partial_retry_retains_success_even_without_current_cache(self):
        run = make_run(SETTINGS | {"modes": ["TimelineTone", "TimelineVolRaw"], "request_budget": 4})
        start, end = day_bounds(run["settings"]["start"], run["settings"]["end"])
        params = request_params(run["topics"][0]["query"], "TimelineTone", start, end)
        client = DocClient(self.data, opener=upstream)
        observation = client.fetch(params)
        for file in client.cache.glob("*.json"):
            file.unlink()
        save_run(self.data, run | {"status": "partial", "observations": [observation]})
        app = self.app()
        _, auth = self.login(app)
        status, _, reply = self.request(app, "/api/runs/" + run["id"] + "/retry",
                                        method="POST", body=b"{}", headers=auth)
        self.assertEqual(status, 202)
        app.workspace.jobs.join()
        recovered = load_run(self.data, json.loads(reply)["id"])
        self.assertEqual(recovered["status"], "ok")
        self.assertEqual([entry["origin"] for entry in recovered["observations"]], ["resumed", "live"])
        self.assertEqual(len(self.calls), 1)

    def test_only_one_workspace_can_own_storage(self):
        with workspace_lock(self.data):
            with self.assertRaises(SystemExit):
                with workspace_lock(self.data):
                    self.fail("Opened a second worker on the same workspace")


class RateTests(unittest.TestCase):
    def test_hourly_and_daily_quota_survive_restart(self):
        with tempfile.TemporaryDirectory() as directory, patch("gdelt_http.time.time") as clock:
            path = Path(directory) / "rate.sqlite3"
            quotas = ((3600, 1), (86400, 2))
            clock.return_value = 10
            SharedRateLimit(path, quotas=quotas).acquire(max_wait=0)
            clock.return_value = 20
            limiter = SharedRateLimit(path, quotas=quotas)
            with self.assertRaises(RateDeferred) as limited:
                limiter.acquire(max_wait=0)
            self.assertEqual(limited.exception.ready, 3610)
            clock.return_value = 3610
            limiter.acquire(max_wait=0)
            clock.return_value = 7210
            with self.assertRaises(RateDeferred) as limited:
                limiter.acquire(max_wait=0)
            self.assertEqual(limited.exception.ready, 86410)

    def test_retry_after_is_persistent_and_429_does_not_repeat_immediately(self):
        with tempfile.TemporaryDirectory() as directory, patch("gdelt_http.time.time") as clock:
            path = Path(directory) / "doc-rate.sqlite3"

            def unavailable(request, *, timeout):
                raise HTTPError(request.full_url, 429, "Too Many Requests", {"Retry-After": "180"}, io.BytesIO(b"wait"))

            clock.return_value = 100
            limiter = SharedRateLimit(path, throttle_backoff=120)
            client = DocClient(directory, limiter=limiter, max_wait=25, opener=unavailable)
            result = client.fetch({"mode": "TimelineTone", "query": "history"})
            self.assertEqual(result["status"], "rate_limited")
            self.assertEqual(len(result["attempts"]), 1)
            self.assertEqual(result["retry_after_utc"], "1970-01-01T00:04:40+00:00")
            reopened = SharedRateLimit(path, throttle_backoff=120)
            self.assertEqual(reopened.next_ready(), 280)
            clock.return_value = 280
            reopened.postpone(60, throttled=True)
            self.assertEqual(reopened.next_ready(), 520)
