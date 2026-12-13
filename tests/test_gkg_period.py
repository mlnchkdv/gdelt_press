import tempfile
import unittest
from pathlib import Path
from zipfile import ZipFile

from audit_gkg_period import audit


class GkgPeriodTests(unittest.TestCase):
    def test_normalized_url_is_counted_once_across_days_and_streams(self):
        with tempfile.TemporaryDirectory() as temporary:
            folder = Path(temporary)
            paths = {}
            for day in ("2026-12-09", "2026-12-10"):
                paths[day] = []
                stamp = day.replace("-", "") + "120000"
                for suffix, url in (
                    ("", "https://astanatv.kz/memory?id=12"),
                    (".translation", "http://www.astanatv.kz/memory?utm_source=gdelt&id=12#story"),
                ):
                    path = folder / f"{stamp}{suffix}.gkg.csv.zip"
                    row = [""] * 27
                    row[:5] = [stamp + "-1", stamp, "1", "astanatv.kz", url]
                    row[15] = "2,3,1"
                    row[26] = "<PAGE_TITLE>Memorial to Islam Karimov</PAGE_TITLE>"
                    with ZipFile(path, "w") as archive:
                        archive.writestr("gkg.csv", "\t".join(row) + "\n")
                    paths[day].append(path)
            result = audit(paths)
            self.assertEqual(result["baseline_period_urls"], 1)
            self.assertEqual(result["baseline_sum_of_daily_unique"], 2)
            self.assertEqual(result["candidates_period_urls"], 1)
            self.assertEqual(result["candidates_sum_of_daily_unique"], 2)
            self.assertEqual(result["candidates_matched_in_both_streams"], 1)
            row = result["cis9_sources"]
            self.assertEqual((row["candidates"], row["tone_n"], row["tone_mean"]), (1, 1, 2))
            self.assertIsNone(row["excluded_domains"]["astanatv.kz"]["tone_mean"])
