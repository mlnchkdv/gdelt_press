import csv
import io
import json
import tempfile
import unittest
import zipfile
from pathlib import Path

from catalog import load_catalog, validate_catalog
from exports import bundle
from gdelt_http import validate_body
from gkg import gkg_run
from research import (annotation_sample, corpus_rows, day_bounds, extract_timeline,
                      make_run, run_collection, search_query)


class FixtureClient:
    def __init__(self, examples):
        self.examples = iter(examples)
        self.requests = []

    def fetch(self, params):
        self.requests.append(params)
        status, articles = next(self.examples)
        return {"status": status, "url": "https://example.org/doc", "attempts": [],
                "payload": {"articles": articles} if status == "ok" else None}


class ResearchTests(unittest.TestCase):
    def test_registry(self):
        registry = load_catalog()
        validate_catalog(registry)
        topics = {t["id"]: t for t in registry["topics"]}
        self.assertEqual(len(topics), 96)
        self.assertEqual(topics["iv-24"]["queries"]["mentions"], topics["iii-15"]["queries"]["mentions"])
        self.assertEqual(topics["i-25"]["countries"], [])

    def test_normalization_and_sampling(self):
        rows = corpus_rows([
            {"url": "http://www.example.org/x?utm_source=a&article=7", "title": "Первое название публикации",
             "seendate": "20261126T070000Z"},
            {"url": "https://example.org/x?article=7#foo", "title": "Первое название публикации",
             "seendate": "20261126T060000Z"},
            {"url": "https://elsewhere.org/copy", "title": "Первое название публикации"},
            {"url": "javascript:alert(1)", "title": "Invalid"},
        ], "i-01")
        self.assertEqual(len(rows), 2)
        self.assertEqual(len({row["story_candidate"] for row in rows}), 1)
        self.assertEqual(rows[1]["seen_utc"], "2026-11-26T06:00:00+00:00")
        self.assertEqual(rows[1]["url_occurrences"], 2)
        sample = annotation_sample({"articles": rows}, 1, known_urls=["http://example.org/x?article=7"])
        self.assertEqual(len(sample["sample"]), 1)
        self.assertTrue(sample["known_urls"][0]["found"])

    def test_query_and_bounds(self):
        self.assertEqual(search_query("Holodomor", ["UP", "RS"], "ukr"),
                         "Holodomor (sourcecountry:UP OR sourcecountry:RS) sourcelang:ukr")
        low, high = day_bounds("2026-11-26", "2026-11-27")
        self.assertEqual(high.isoformat(), "2026-11-28T00:00:00+00:00")
        self.assertLess(low, high)

    def test_invalid_is_not_empty_and_denominator_is_explicit(self):
        for bad in [b"{}", b"html", b'{"articles":["x"]}']:
            with self.assertRaises(ValueError):
                validate_body(bad, "ArtList")
        self.assertEqual(validate_body(b'{"articles":[]}', "ArtList"), {"articles": []})
        rows = extract_timeline({"mode": "TimelineVolRaw", "topic_id": "i-01", "payload": {"timeline": [
            {"series": "raw", "data": [{"date": "20261126T000000Z", "value": 3, "norm": 1000},
                                       {"date": "20261127T000000Z", "value": 0, "norm": 500},
                                       {"date": "20261128T000000Z", "value": None, "norm": 0}]}
        ]}})
        self.assertEqual([x["global_share_pct"] for x in rows], [.3, 0, None])

    def test_split_saves_children_and_keeps_raw_evidence(self):
        example = [{"url": "https://example.org/a"}, {"url": "https://example.org/b"}]
        client = FixtureClient([("ok", example), ("ok", example[:1]), ("ok", example[1:])])
        run = make_run({"topic_ids": ["i-01"], "start": "2026-11-26", "end": "2026-11-27",
                        "modes": ["ArtList"], "maxrecords": 2, "request_budget": 3})
        with tempfile.TemporaryDirectory() as data:
            result = run_collection(run, data, client)
            self.assertEqual(result["status"], "ok")
            self.assertEqual(len(result["articles"]), 2)
            self.assertEqual([a["status"] for a in result["observations"]], ["limit", "ok", "ok"])
            self.assertEqual(client.requests[1]["enddatetime"], "20261126235959")
            self.assertEqual(client.requests[2]["startdatetime"], "20261127000000")

    def test_rate_limit_stops_other_modes(self):
        client = FixtureClient([("rate_limited", [])])
        run = make_run({"topic_ids": ["i-01"], "start": "2026-11-26", "end": "2026-11-27"})
        with tempfile.TemporaryDirectory() as data:
            result = run_collection(run, data, client)
            self.assertEqual(result["results"]["i-01"]["ArtList"]["status"], "rate_limited")
            self.assertEqual(result["results"]["i-01"]["TimelineVolRaw"]["status"], "deferred")
            self.assertEqual(len(client.requests), 1)

    def test_archive_geography_and_offline_bundle(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "20261126120000.gkg.csv.zip"
            row = [""] * 27
            row[0], row[1], row[3], row[4] = "id", "20261126120000", "example.org", "https://example.org/a"
            row[10] = "4#Kyiv#UP#UP13#0#50.45#30.52#id#5;4#Kyiv#UP#UP13#0#50.45#30.52#id#12"
            row[26] = "<PAGE_TITLE>Holodomor in the memorial calendar</PAGE_TITLE>"
            with zipfile.ZipFile(path, "w") as archive:
                archive.writestr("gkg.csv", "\t".join(row) + "\n")
            run = gkg_run(directory, [path], ["iii-15", "i-01"])
            self.assertEqual(len(run["articles"]), 1)
            self.assertEqual(run["results"]["i-01"]["GKGMetadata"]["status"], "empty")
            self.assertEqual(run["geography"]["features"][0]["properties"]["mentions"], 2)
            self.assertEqual(run["geography"]["features"][0]["properties"]["articles"], 1)
            with zipfile.ZipFile(io.BytesIO(bundle(run, []))) as archive:
                self.assertEqual(json.loads(archive.read("run.json"))["id"], run["id"])
                self.assertEqual(len(list(csv.DictReader(archive.read("articles.csv").decode("utf-8-sig").splitlines()))), 1)
                self.assertIn("mentions.geojson", archive.namelist())


if __name__ == "__main__":
    unittest.main()
