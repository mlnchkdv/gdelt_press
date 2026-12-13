import unittest

from selection_quality import count_interval
from source_stability import story_groups


class ResearchValidationTests(unittest.TestCase):
    def test_exact_finite_population_bounds(self):
        self.assertEqual(count_interval(67, 67, 3, 0.025, False), 3)
        self.assertEqual(count_interval(67, 67, 3, 0.025, True), 3)
        self.assertEqual(count_interval(5, 1, 0, 0.25, False), 0)
        self.assertEqual(count_interval(5, 1, 0, 0.25, True), 3)
        self.assertEqual(count_interval(5, 1, 1, 0.25, False), 2)

    def test_grouping_similar_headlines_does_not_chain_across_days(self):
        heading = "Выставка изучает историю старинного местного ткачества северного региона"
        rows = [{"id": name, "first_day_utc": f"2026-11-{day}", "title": title}
                for name, day, title in (
                    ("anchor", 15, heading), ("variant", 17, heading + " сегодня"),
                    ("later", 19, heading), ("short", 16, "Выставка ткачества региона"),
                )]
        self.assertEqual(story_groups(rows), {"anchor": "anchor", "variant": "anchor",
                                              "later": "later", "short": "short"})
