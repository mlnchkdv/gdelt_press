import csv
import hashlib
import io
import json
import statistics
import tempfile
import unittest
import zipfile
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import unquote, urlsplit

from build_site import EVIDENCE, REPORT, make_files
from quality_summary import from_archive


class PublicLinks(HTMLParser):
    def __init__(self):
        super().__init__()
        self.references = []

    def handle_starttag(self, tag, attrs):
        for key, value in attrs:
            if (tag, key) in {("a", "href"), ("link", "href"), ("script", "src")} and value:
                self.references.append(value)


class PublicSiteTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.files = make_files(EVIDENCE, REPORT)
        cls.study = json.loads(cls.files["data/study.json"])

    def test_release_links_are_portable(self):
        for artifact in ("index.html", "explore.html", "report.html", "reviewed.html", "about.html"):
            page = PublicLinks()
            markup = self.files[artifact].decode("utf-8")
            page.feed(markup)
            self.assertNotIn("{{", markup)
            for url in page.references:
                parts = urlsplit(url)
                if not parts.scheme and parts.path:
                    self.assertFalse(parts.path.startswith("/"))
                    self.assertIn(unquote(parts.path), self.files)
        for name in self.files:
            self.assertNotIn(Path(name).suffix, {".sqlite3", ".py"})

    def test_release_digests_and_study_coverage(self):
        release = json.loads(self.files["release.json"])
        self.assertEqual(release["study"], self.study["version"])
        for artifact in ("about.html", "downloads/citation.txt"):
            self.assertIn(release["edition"].encode("ascii"), self.files[artifact])
        self.assertEqual(set(release["sha256"]), set(self.files) - {"release.json"})
        for name, digest in release["sha256"].items():
            self.assertEqual(hashlib.sha256(self.files[name]).hexdigest(), digest)
        stats = self.study["statistics"]
        self.assertEqual(len(self.study["cards"]), 96)
        self.assertEqual(self.study["baselines"]["ALL"]["all"], stats["baseline_urls"])
        candidates = set()
        for card in self.study["cards"]:
            payload = json.loads(self.files[f"data/topics/{card['id']}.json"])
            self.assertEqual(len(payload["articles"]), card["matches"])
            candidates.update(article["id"] for article in payload["articles"])
        self.assertEqual(len(candidates), stats["candidate_urls"])
        for _, _, _, _, ids in json.loads(self.files["data/places.json"]):
            self.assertTrue(set(ids) <= candidates)

    def test_wrong_report_cannot_be_packaged(self):
        with tempfile.TemporaryDirectory() as temp:
            wrong = Path(temp) / "old.docx"
            with zipfile.ZipFile(wrong, "w") as archive:
                archive.writestr("word/document.xml", "<document>another run</document>")
            with self.assertRaisesRegex(ValueError, "DOCX"):
                make_files(EVIDENCE, wrong)

    def test_audit_and_reviewed_view_share_the_same_decisions(self):
        manifest = json.loads(self.files["release.json"])
        audit = json.loads(self.files["downloads/research-audit.json"])
        reviewed = json.loads(self.files["data/reviewed.json"])
        self.assertEqual(manifest["audit"], audit["audit_id"])
        self.assertEqual(sum(row["urls"] for row in audit["sources"]), self.study["baselines"]["CIS9"]["all"])
        selected = {row["id"]: row for row in reviewed["rows"] if row["included"]}
        published = json.loads(self.files["downloads/research-validation.json"])
        cases = published["stability"]["text_cases"]
        self.assertEqual(set(selected), {row["id"] for row in cases})
        self.assertEqual(len({row["story"] for row in selected.values()}), published["stability"]["text_story_count"])
        probability = {row["id"] for row in published["quality"]["rows"] if row["review_origin"] == "new"
                       and not row["focused"] and not row["catalog"] and row["outcome"] == "yes"}
        self.assertEqual(probability, {row["id"] for row in selected.values() if row["scope"] == "Вероятностная проверка"})
        redirects = [row for row in reviewed["rows"] if row["category"] == "duplicate"]
        self.assertTrue(all(row["story"] in {case["story"] for case in selected.values()} for row in redirects))
        self.assertTrue(all(row["stance"] and row["places"] for row in selected.values()))
        blinded = list(csv.DictReader(io.StringIO(self.files["downloads/research-blind-sample.csv"].decode("utf-8-sig"))))
        self.assertEqual(len(blinded), audit["sample_total"])
        self.assertTrue(all(set(row) == {"id", "title", "url", "label", "reason", "published"} and
                            not (row["label"] or row["reason"] or row["published"]) for row in blinded))

    def test_followup_manifest_and_blind_export(self):
        manifest = json.loads(self.files["release.json"])
        if not manifest["followup"]:
            self.skipTest("Independent-period package has not been built")
        study = json.loads(self.files["downloads/research-followup.json"])
        self.assertEqual(manifest["followup"], study["followup_id"])
        blinded = list(csv.DictReader(io.StringIO(self.files["downloads/holdout-blind-review.csv"].decode("utf-8-sig"))))
        self.assertEqual({row["id"] for row in blinded}, {row["id"] for row in study["holdout"]["rows"]})
        self.assertTrue(all(not row["label"] and not row["reason"] and not row["published"] for row in blinded))
        self.assertEqual(sum(r["population"] for r in study["holdout"]["strata"].values()), study["holdout"]["population"])

    def test_quality_checks_use_the_published_evidence(self):
        with zipfile.ZipFile(EVIDENCE) as archive:
            expected = from_archive(archive)
            self.assertEqual(json.loads(archive.read("quality-summary.json")), expected)
        self.assertEqual(self.study["quality"], expected)
        self.assertEqual(self.study["checks"]["candidate_raw_tones_verified"], expected["tone"]["url_count"])
        self.assertIn("Чувствительность к справочнику страны", self.files["report.html"].decode())

    def test_cis_pools_matching_countries_and_document_tone(self):
        cis = self.study["quality"]["cis"]
        members = set(cis["members"])
        baseline = self.study["baselines"]
        self.assertEqual(len(members), 10)
        for region, selected, total in (("CIS", members, cis["total"]), ("CIS9", members - {"RS"}, cis["without_russia"])):
            self.assertEqual(baseline[region]["all"], sum(baseline[code]["all"] for code in selected))
            global_urls = {}
            for card in self.study["cards"]:
                topic = json.loads(self.files[f'data/topics/{card["id"]}.json'])
                articles = [row for row in topic["articles"] if row["country"] in selected]
                global_urls.update((row["id"], row) for row in articles)
                for grain in ("day", "week"):
                    counts = topic["count"].get(region, {}).get(grain, {})
                    tone = topic["tone"].get(region, {}).get(grain, {})
                    for slot, period in enumerate(self.study["dates"][grain]):
                        rows = [row for row in articles if period["start"] <= row["day"] <= period["end"]]
                        self.assertEqual(counts.get(str(slot), 0), len(rows))
                        values = [row["tone"] for row in rows if row["tone"] is not None]
                        observed = tone.get(str(slot))
                        self.assertEqual(observed, [len(values), statistics.fmean(values)] if values else None)
            self.assertEqual(total["candidates"], len(global_urls))
        weekly = cis["without_russia_weekly"]
        self.assertEqual([row["baseline"] for row in weekly], baseline["CIS9"]["week"])
        self.assertEqual(sum(row["candidates"] for row in weekly), cis["without_russia"]["candidates"])
        self.assertIn(b"explore.html?country=CIS", self.files["report.html"])
        self.assertIn(b"country=CIS9", self.files["report.html"])

    def test_fulltext_review_covers_the_cis9_corpus_and_keeps_publication_dates(self):
        audit = self.study["quality"]["cis"]["fulltext"]
        counts = {row["code"]: (row["count"], row["in_period"]) for row in audit["categories"]}
        self.assertEqual(audit["reviewed"], 21)
        self.assertEqual(audit["published_in_period"], 19)
        self.assertEqual(counts["memory_core"], (3, 2))
        with zipfile.ZipFile(EVIDENCE) as archive:
            content = json.loads(archive.read("cis-fulltext-review.json"))
            self.assertEqual(content["summary"], audit)
            self.assertEqual(archive.read("cis-fulltext-review.csv"), self.files["downloads/cis-fulltext-review.csv"])
        self.assertEqual(len({row["id"] for row in content["rows"]}), audit["reviewed"])
        older = [row for row in content["rows"] if not row["in_publication_window"]]
        self.assertEqual({row["published"] for row in older}, {"2021-12-14", "2022-05-09"})

    def test_focused_search_delivers_disjoint_review_and_traceable_counts(self):
        with zipfile.ZipFile(EVIDENCE) as archive:
            focused = json.loads(archive.read("cis-memory-search.json"))
            previous = json.loads(archive.read("cis-fulltext-review.json"))
            candidates = list(csv.DictReader(archive.read("cis-memory-candidates.csv").decode("utf-8-sig").splitlines()))
            for name in ("cis-memory-search.csv", "cis-memory-candidates.csv"):
                self.assertEqual(archive.read(name), self.files[f"downloads/{name}"])
        reviewed = {row["id"] for row in focused["rows"]}
        self.assertEqual(focused["run_id"], self.study["version"])
        self.assertEqual(focused["scanned"], self.study["baselines"]["CIS9"]["all"])
        self.assertEqual(focused["summary"]["hits"], len(candidates))
        self.assertEqual(reviewed, {row["id"] for row in candidates if row["selected"] == "True"})
        self.assertEqual(len(reviewed), focused["summary"]["reviewed"])
        self.assertFalse(reviewed & {row["id"] for row in previous["rows"]})
        included = [row for row in focused["rows"] if row["included"]]
        self.assertEqual(len(included), focused["summary"]["included"])
        self.assertEqual(sum(row["included"] for row in focused["countries"]), len(included))
        for row in included:
            self.assertEqual(row["category"], "memory_core")
            self.assertTrue(row["places"])
            self.assertTrue(focused["from"] <= row["published"] <= focused["through"])
        self.assertIn(focused["release_id"].encode(), self.files["report.html"])

    def test_turkmenistan_supplement_contributes_verified_gkg_to_the_corpus(self):
        with zipfile.ZipFile(EVIDENCE) as archive:
            focused = json.loads(archive.read("cis-memory-search.json"))
            raw_ledger = archive.read("turkmenistan-gkg-audit.json")
            ledger = json.loads(raw_ledger)
            requests = json.loads(archive.read("turkmenistan-doc-search.json"))
        supplement = [row for row in focused["rows"] if row["route"] == "targeted_gkg"]
        included = [row for row in supplement if row["included"]]
        self.assertTrue(included)
        self.assertEqual(len(included), focused["summary"]["targeted_included"])
        self.assertEqual(focused["summary"]["source_countries"], 9)
        original = next(row for row in focused["countries"] if row["country"] == "TX")
        self.assertEqual((original["baseline"], original["hits"] - original["targeted_hits"]), (27, 0))
        for row in supplement:
            entry = ledger["archives"][row["title_archive"]]
            self.assertEqual(len(entry["sha256"]), 64)
            self.assertTrue(any(gkg["record_id"] == row["gkg_record"] and gkg["url"] == row["url"]
                                for gkg in entry["records"]))
        self.assertEqual(sum(len(row["attempts"]) for row in requests), focused["doc_api_requests"])
        self.assertEqual(raw_ledger, self.files["downloads/turkmenistan-gkg-audit.json"])

    def test_turkmenistan_source_review_keeps_external_publications_out_of_count(self):
        with zipfile.ZipFile(EVIDENCE) as archive:
            focused = json.loads(archive.read("cis-memory-search.json"))
            for name in ("turkmenistan-gal-audit.json", "turkmenistan-gfg-audit.json"):
                self.assertEqual(archive.read(name), self.files[f"downloads/{name}"])
        review = focused["turkmen_diversity"]
        included = {row["read_url"] for row in focused["rows"] if row["included"]}
        self.assertEqual(review["period_count"],
                         sum(row["included"] and row["country"] == "TX" for row in focused["rows"]))
        for row in review["external_cases"]:
            self.assertNotIn(row["url"], included)
            self.assertIn(row["url"].encode(), self.files["report.html"])
