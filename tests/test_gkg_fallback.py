import unittest
from datetime import datetime

from gkg_fallback import backup_slot, decision


NOW = datetime.fromisoformat("2026-12-15T16:08:00+00:00")
SLOT = datetime.fromisoformat("2026-12-15T15:23:00+00:00")
PENDING = {"days": [{"day": "2026-12-14", "state": "planned"}]}


class FallbackTest(unittest.TestCase):
    def test_waits_until_evening_slot_and_dispatches_for_missing_coverage(self):
        self.assertEqual(backup_slot(NOW), SLOT)
        self.assertEqual(backup_slot(NOW.replace(minute=7)).hour, 5)
        self.assertTrue(decision(PENDING, [], SLOT, NOW)[0])
        self.assertFalse(decision({"days": [{"day": "2026-12-14", "state": "complete"}]}, [], SLOT, NOW)[0])

    def test_skips_busy_collector_successful_schedule_and_duplicate_dispatch(self):
        run = {"id": 123, "event": "schedule", "status": "in_progress", "conclusion": None,
               "created_at": "2026-12-15T15:23:25Z"}
        self.assertFalse(decision(PENDING, [run], SLOT, NOW)[0])
        complete = run | {"status": "completed", "conclusion": "success"}
        self.assertFalse(decision(PENDING, [complete], SLOT, NOW)[0])
        self.assertTrue(decision(PENDING, [complete | {"conclusion": "failure"}], SLOT, NOW)[0])
        self.assertFalse(decision(PENDING, [complete | {"event": "workflow_dispatch"}], SLOT, NOW)[0])

    def test_respects_pause_and_collects_new_completed_day_after_pilot(self):
        self.assertFalse(decision(PENDING | {"retry_utc": "2026-12-15T16:30:00Z"}, [], SLOT, NOW)[0])
        ongoing = {"days": [], "continuous": True, "last_complete_day": "2026-12-13"}
        self.assertTrue(decision(ongoing, [], SLOT, NOW)[0])
