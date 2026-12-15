import unittest
from datetime import datetime

from monitor_gkg import check, expected_run


class ScheduledCollectionTests(unittest.TestCase):
    def test_deadline_grace_period(self):
        self.assertEqual(expected_run(datetime.fromisoformat("2026-12-14T07:28:00+00:00")).day, 13)
        self.assertEqual(expected_run(datetime.fromisoformat("2026-12-14T07:29:00+00:00")).day, 14)
        self.assertEqual(expected_run(datetime.fromisoformat("2026-12-14T17:22:00+00:00")).hour, 5)
        self.assertEqual(expected_run(datetime.fromisoformat("2026-12-14T17:23:00+00:00")).hour, 15)

    def test_manual_run_does_not_count_as_schedule(self):
        now = datetime.fromisoformat("2026-12-14T08:37:00+00:00")
        info = {"pilot_finished": False, "first_run_utc": "2026-12-13T16:38:00+00:00",
                "last_run_utc": "2026-12-14T08:00:00+00:00"}
        with self.assertRaisesRegex(ValueError, "по расписанию"):
            check(info, now)
        self.assertIn("подтверждён", check(info | {"last_scheduled_utc": "2026-12-14T05:55:00+00:00"}, now))
        self.assertIn("резервный запуск № 1235", check(info | {"last_fallback_run": {
            "fallback_for": "2026-12-14T05:29:00+00:00", "run_id": 1235,
        }}, now))
