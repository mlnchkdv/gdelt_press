import json
import tempfile
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path
from unittest.mock import patch

import daily_gkg


class DailyGkgTest(unittest.TestCase):
    def test_pause_is_retained_across_invocations(self):
        first = date(2026, 12, 12)
        today = date(2026, 12, 13)
        calls = []

        def throttled(item, path):
            calls.append(path.name)
            return {"status": "http_error", "http_status": 429}, 600

        with tempfile.TemporaryDirectory() as work:
            root = Path(work)
            state, scratch = root / "state", root / "scratch"
            self.assertEqual(daily_gkg.collect(state, scratch, first, today, downloader=throttled), 1)
            self.assertEqual(daily_gkg.collect(state, scratch, first, today, downloader=throttled), 0)
            self.assertEqual(len(calls), 1)
            status = json.loads((state / "status.json").read_text(encoding="utf-8"))
            self.assertIsNotNone(status["retry_utc"])
            self.assertIsNone(status["days"][0]["summary"])
            self.assertEqual(status["days"][0]["pairs"], 0)
            self.assertEqual(status["days"][1]["state"], "planned")

    def test_failed_refetch_keeps_original_hash_and_accepts_restored_cache(self):
        first = date(2026, 12, 12)
        today = date(2026, 12, 13)
        entry = daily_gkg.archive_plan(first)[0]
        content = b"previously verified archive bytes"

        def missing(item, path):
            return {"status": "http_error", "http_status": 404}, 0

        with tempfile.TemporaryDirectory() as work, patch.object(daily_gkg, "INTERVAL_SECONDS", 0):
            root = Path(work)
            state, scratch = root / "state", root / "scratch"
            scratch.mkdir()
            path = scratch / entry["filename"]
            path.write_bytes(content)
            checksum = daily_gkg.checksum(path)
            with patch.object(daily_gkg, "inspect_zip"):
                self.assertEqual(daily_gkg.collect(state, scratch, first, today, limit=0), 0)
            path.unlink()
            self.assertEqual(daily_gkg.collect(state, scratch, first, today, downloader=missing), 16)
            ledger = json.loads((state / "ledger.json").read_bytes())
            recorded = ledger["days"][first.isoformat()]["files"][entry["filename"]]
            self.assertEqual(recorded["sha256"], checksum)
            self.assertEqual(recorded["status"], "http_error")
            path.write_bytes(content)
            self.assertEqual(daily_gkg.collect(state, scratch, first, today, limit=0), 0)
            ledger = json.loads((state / "ledger.json").read_bytes())
            restored = ledger["days"][first.isoformat()]["files"][entry["filename"]]
            self.assertEqual(restored["sha256"], checksum)
            self.assertEqual(restored["status"], "ok")

    def test_backfill_keeps_pilot_denominator_and_continuous_requires_scheduled_run(self):
        first = date(2026, 12, 12)
        gap = first - timedelta(days=1)
        end = first + timedelta(days=8)
        with tempfile.TemporaryDirectory() as work:
            root = Path(work)
            state, scratch = root / "state", root / "scratch"
            daily_gkg.collect(state, scratch, first, first + timedelta(days=1), limit=0, backfill=[gap])
            status = json.loads((state / "status.json").read_bytes())
            self.assertEqual(len(status["days"]), 7)
            self.assertEqual(status["extra_days"][0]["day"], gap.isoformat())
            ledger_path = state / "ledger.json"
            ledger = json.loads(ledger_path.read_bytes())
            for offset in range(7):
                ledger["days"][(first + timedelta(days=offset)).isoformat()] = {"files": {}, "state": "complete"}
            daily_gkg.write_json(ledger_path, ledger)
            daily_gkg.collect(state, scratch, first, end, limit=0)
            self.assertFalse(json.loads((state / "status.json").read_bytes())["continuous"])
            daily_gkg.collect(state, scratch, first, end, limit=0, event="recovery")
            self.assertFalse(json.loads((state / "status.json").read_bytes())["continuous"])
            daily_gkg.collect(state, scratch, first, end, limit=0, event="schedule", run_id=1234, cron="23 15 * * *")
            status = json.loads((state / "status.json").read_bytes())
            self.assertTrue(status["continuous"])
            self.assertEqual(status["last_scheduled_run"], {"event": "schedule", "run_id": 1234, "cron": "23 15 * * *"})
            self.assertEqual(status["extra_days"][-1]["day"], "2026-12-19")

            ledger.pop("last_scheduled_utc", None)
            ledger.pop("last_scheduled_run", None)
            ledger["days"].pop(gap.isoformat())
            daily_gkg.write_json(ledger_path, ledger)
            slot = "2026-12-14T15:23:00+00:00"
            with patch.object(daily_gkg, "datetime", wraps=datetime) as clock:
                clock.now.return_value = datetime.fromisoformat("2026-12-20T16:08:00+00:00")
                daily_gkg.collect(state, scratch, first, end, limit=1, event="workflow_dispatch", run_id=1235,
                                  fallback_for=slot, downloader=lambda *_: ({"status": "http_error", "http_status": 404}, 0))
            status = json.loads((state / "status.json").read_bytes())
            self.assertTrue(status["continuous"])
            self.assertIsNone(status["last_scheduled_run"])
            self.assertEqual(status["last_fallback_run"]["fallback_for"], slot)
            self.assertEqual(status["last_fallback_run"]["run_id"], 1235)

    def test_corrupt_archive_does_not_create_coverage_and_closed_day_can_be_reopened(self):
        first = date(2026, 12, 12)

        def corrupt(item, path):
            path.write_bytes(b"not a zip")
            return {"status": "ok", "http_status": 200, "sha256": daily_gkg.checksum(path), "bytes": 9}, 0

        with tempfile.TemporaryDirectory() as work, patch.object(daily_gkg, "INTERVAL_SECONDS", 0):
            root = Path(work)
            state, scratch = root / "state", root / "scratch"
            daily_gkg.collect(state, scratch, first, first + timedelta(days=1), limit=1, downloader=corrupt)
            status = json.loads((state / "status.json").read_bytes())
            initial = status["days"][0]
            self.assertIsNone(initial["summary"])
            self.assertEqual(next(iter(initial["last_attempts"].values()))["status"], "invalid_archive")
            self.assertEqual(list(scratch.iterdir()), [])
            today = first + timedelta(days=11)
            daily_gkg.collect(state, scratch, first, today, limit=1, downloader=corrupt, retry_day=None)
            closed = json.loads((state / "status.json").read_bytes())
            self.assertEqual(closed["days"][0]["state"], "incomplete")
            self.assertEqual(daily_gkg.collect(state, scratch, first, today, limit=1, downloader=corrupt,
                                               retry_day=first), 1)
            reopened = json.loads((state / "ledger.json").read_bytes())
            self.assertIn(first.isoformat(), reopened["reopened_days"])
            self.assertEqual(next(iter(reopened["days"][first.isoformat()]["files"].values()))["misses"], 1)

    def test_interruption_leaves_next_request_slot_in_journal(self):
        first = date(2026, 12, 12)
        start = 1_800_000_000

        def interrupted(item, path):
            raise KeyboardInterrupt

        with tempfile.TemporaryDirectory() as work, patch.object(daily_gkg.time, "time", return_value=start):
            state = Path(work) / "state"
            with self.assertRaises(KeyboardInterrupt):
                daily_gkg.collect(state, Path(work) / "scratch", first, first + timedelta(days=1), downloader=interrupted)
            ledger = json.loads((state / "ledger.json").read_bytes())
            self.assertEqual(ledger["next_request"], start + daily_gkg.INTERVAL_SECONDS)


if __name__ == "__main__":
    unittest.main()
