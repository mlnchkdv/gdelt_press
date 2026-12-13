import json
import unittest
from collections import Counter

from analyze_extended import Lexicon, aggregate, verified_tone
from catalog import ROOT, load_catalog
from collect_extended import plan


class ExtendedStudyTests(unittest.TestCase):
    def test_stratified_plan_pairs(self):
        chosen = list(plan())
        self.assertEqual(len(chosen), 224)
        self.assertTrue(all(size == 2 for size in Counter(a["start_utc"] for a in chosen).values()))
        self.assertTrue(all(size == 8 for size in Counter(a["day"] for a in chosen).values()))
        expanded = list(plan(2))
        self.assertEqual(len(expanded), 448)
        self.assertEqual(len({row["filename"] for row in expanded}), 448)
        self.assertEqual({row["filename"] for row in expanded if row["draw"] == 1}, {row["filename"] for row in chosen})
        self.assertTrue(all(size == 4 for size in Counter((row["day"], row["stratum_utc"]) for row in expanded).values()))

    def test_history_context_and_memory_cues(self):
        source = json.loads((ROOT / "extended_aliases.json").read_text(encoding="utf-8"))
        lexicon = Lexicon(load_catalog()["topics"], source)
        self.assertNotIn("iii-05", lexicon.find("Annexation of Crimea in 2014", "", "")[0])
        self.assertIn("iii-05", lexicon.find("Annexation of Crimea and the 1783 manifesto", "", "")[0])
        self.assertFalse(lexicon.find("", "Joseph;Stalin", "")[0])
        hits, cue = lexicon.find("Вшанування жертв Голодомору", "", "")
        self.assertIn("iii-15", hits)
        self.assertTrue(cue)

    def test_tone_range_and_identity(self):
        self.assertEqual(verified_tone("-3.5,1.5,5"), (-3.5, "ok"))
        self.assertEqual(verified_tone("0,0,0"), (0.0, "ok"))
        self.assertEqual(verified_tone("0,1.5,5"), (None, "inconsistent"))
        self.assertEqual(verified_tone("NaN,1,1"), (None, "invalid"))
        self.assertEqual(verified_tone(""), (None, "missing"))

    def test_same_country_denominator_and_unknown(self):
        day = "2026-11-13"
        records = {
            host: (day, "", "", host, code, code, "", "", 0)
            for host, code in (("x.example", "UP"), ("y.example", "UP"), ("z.example", "??"))
        }
        pairs = [{"topic_id": "iii-15", "first_day_utc": day, "sourcecountry": "UP", "tone": 0.0,
                  "domain": "x.example", "match_fields": "title", "title_cue": False}]
        topics = [{"id": "iii-15", "title": "Голодомор", "entity": "iii-15", "section": 3, "countries": ["UP", "RS"]}]
        _, series, tones, _, _ = aggregate(records, pairs, topics, [day, "2026-11-14"], {day: 4, "2026-11-14": 0})
        rows = {(row["period_start_utc"], row["country_fips"]): row for row in series if row["grain"] == "day"}
        self.assertEqual(rows[day, "UP"]["share_pct"], 50)
        self.assertEqual(rows[day, "??"]["share_pct"], 0)
        self.assertIsNone(rows[day, "RS"]["share_pct"])
        self.assertIsNone(rows["2026-11-14", "UP"]["matched_urls"])
        self.assertEqual([r["tone_mean"] for r in tones if r["grain"] == "day" and r["country_fips"] == "UP"], [0])
