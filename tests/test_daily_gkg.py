import json
import tempfile
import unittest
from datetime import date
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


if __name__ == "__main__":
    unittest.main()
