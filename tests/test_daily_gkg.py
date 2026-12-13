import json
import tempfile
import unittest
from datetime import date
from pathlib import Path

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


if __name__ == "__main__":
    unittest.main()
