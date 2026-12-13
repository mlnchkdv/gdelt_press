import unittest
import tempfile
from pathlib import Path
from zipfile import ZipFile

from archive_ingest import archives_for, ingest
from dictionary_revision import new_rules
from dictionary_revision_results import compare as compare_dictionary_versions
from expanded_fulltext_results import paired_positives
from fulltext_holdout_results import ROUTES as FULLTEXT_ROUTES, compare as compare_fulltext_routes
from fulltext_memory_rules import signals as fulltext_signals
from fulltext_memory_v2 import additional_signals
from fulltext_rules_results import ROUTES as RULES_ROUTES, scores as score_rule_versions
from semantic_memory import fixed_budget, passages, threshold_for_budget
from semantic_results import ROUTES as SEMANTIC_ROUTES, metrics as score_semantic
from local_controls import key_for, title_tk
from publication_lineage import original_link
from selection_quality import compare_coders
from review_second import RELEVANCE, adjudicate, compare, write_rows


class FollowupTests(unittest.TestCase):
    def test_semantic_comparison_preserves_workload_and_excludes_unavailable_texts(self):
        ranks = {key: {"margin": value} for key, value in (("b", 0.6), ("a", 0.6), ("c", 0.2))}
        self.assertEqual(fixed_budget(ranks, 1), {"a"})
        self.assertEqual(threshold_for_budget(ranks, 2), 0.4)
        default = dict.fromkeys(SEMANTIC_ROUTES, False)
        examples = [default | {"outcome": "yes", "semantic_budget": True},
                    default | {"outcome": "unknown", "rules": True}]
        self.assertEqual(score_semantic(examples)["routes"]["rules"]["yield"], 0)
        self.assertEqual(score_semantic(examples)["routes"]["semantic_budget"]["hits"], 1)

    def test_semantic_passages_preserve_the_end_of_long_articles(self):
        title, body = "Historical newspaper", "First " * 480 + "final witness"
        windows = passages(title, [body])
        self.assertEqual(windows[0], ("title", title))
        self.assertTrue(windows[-1][1].endswith("final witness"))

    def test_new_rules_require_context_within_two_paragraphs(self):
        self.assertIn("commemorative-object", additional_signals("BNM a emis o monedă comemorativă"))
        self.assertIn("memorial-visit", additional_signals("Vizită", ["Au vizitat memorialul.", "Au depus flori."]))
        self.assertNotIn("memorial-visit", additional_signals("Vizită", ["Au vizitat memorialul.", "Trafic aglomerat.",
                                                                        "Au depus flori."]))
        self.assertEqual(additional_signals("Новый исторический рекорд промышленности"), {})

    def test_new_rules_comparison_excludes_unavailable_and_prior_stories(self):
        base = dict.fromkeys((f"{route}_match" for route in RULES_ROUTES), False)
        rows = [base | {"outcome": "yes", "new_fulltext_match": True, "new_union_match": True},
                base | {"outcome": "unknown", "current_match": True, "new_union_match": True}]
        result = score_rule_versions(rows)
        self.assertEqual(result["readable"], 1)
        self.assertEqual(result["routes"]["old_union"]["missed"], 1)
        self.assertEqual(result["routes"]["new_union"]["hits"], 1)
        self.assertEqual(result["routes"]["new_union"]["false"], 0)

    def test_expanded_comparison_reports_all_match_overlaps_on_confirmed_texts(self):
        hits = [{"outcome": "yes", "current_match": left, "fulltext_match": right}
                for left, right in ((True, True), (True, False), (False, True), (False, False))]
        hits.append({"outcome": "unknown", "current_match": True, "fulltext_match": None})
        self.assertEqual(paired_positives(hits), {"both": 1, "only_current": 1, "only_fulltext": 1, "neither": 1})

    def test_paired_fulltext_counts_exclude_unavailable_pages_for_both_routes(self):
        first = dict.fromkeys((f"{route}_match" for route in FULLTEXT_ROUTES), False)
        rows = [first | {"outcome": "yes", "fulltext_match": True, "combined_match": True},
                first | {"outcome": "unknown", "current_match": True, "fulltext_match": None}]
        result = compare_fulltext_routes(rows)
        self.assertEqual(result["paired_readable"], 1)
        self.assertEqual(result["routes"]["current"]["retrieved"], 0)
        self.assertEqual(result["routes"]["fulltext"]["true_positive"], 1)

    def test_fulltext_identifies_title_inflections_and_signals_in_adjacent_paragraphs(self):
        self.assertEqual(fulltext_signals("Акция по посадке деревьев ко Дню памяти"),
                         {"commemorative-practice": "title"})
        self.assertEqual(fulltext_signals("Turkmenistan at 35: Afterword"), {})
        self.assertEqual(fulltext_signals("Turkmenistan at 35: Afterword",
                                          ["The series tells a then-and-now story.", "At the dawn of independence."]),
                         {"independence-retrospective": "body"})
        self.assertEqual(fulltext_signals("Report", ["An archive has opened.", "Latest news.",
                                                     "Tourism outlook.", "Study of the heritage."]), {})

    def test_revision_requires_a_public_practice_or_specific_cultural_series(self):
        self.assertIn("cultural-retelling", new_rules("Premiere of a historical film held in Baku"))
        self.assertIn("civic-retrospective", new_rules("One year ago today the peace agreement was signed"))
        self.assertIn("foundation-ceremony", new_rules("National Foundation Day celebrated in Ashgabat"))
        self.assertIn("opaque-cultural-series", new_rules("Samizdat club #7"))
        self.assertEqual(new_rules("Premiere of next season's entertainment show"), [])
        self.assertEqual(new_rules("Government publishes today's agenda for National Foundation Day"), [])

    def test_dictionary_comparison_keeps_unresolved_candidates_out_of_false_positives(self):
        rows = [
            {"previous": ["catalog"], "added": [], "outcome": "yes", "stratum": "retrieved"},
            {"previous": [], "added": ["revision"], "outcome": "yes", "stratum": "retrieved"},
            {"previous": [], "added": ["revision"], "outcome": "unknown", "stratum": "retrieved"},
            {"previous": [], "added": [], "outcome": "yes", "stratum": "outside"},
        ]
        result = compare_dictionary_versions(rows, {"outside": {"population": 1, "selected": 1}})
        self.assertEqual(result["previous"]["known_missed"], 2)
        self.assertEqual(result["revised"]["known_missed"], 1)
        self.assertEqual(result["revised"]["precision_range"], [2 / 3, 1])
        self.assertEqual(result["revised"]["recall_95"], [2 / 3, 3 / 4])

    def test_adjudication_preserves_sources_and_requires_complete_resolution(self):
        source = {"id": "article", "title": "Публикация", "url": "https://example.org/article"}
        first = {"article": {"label": "core", "published": "2026-08-03", "reason": "Первое чтение"}}
        second = {"article": {"label": "context", "published": "2026-08-03", "reason": "Второе чтение"}}
        assigned = {"article": source | first["article"]}
        result = compare("coverage", first, second, 1)
        with tempfile.TemporaryDirectory() as name:
            template, resolved = (Path(name) / leaf for leaf in ("dispute.csv", "resolved.csv"))
            adjudicate("coverage", assigned, first, second, result, template=template)
            self.assertNotIn("Первое чтение", template.read_text(encoding="utf-8-sig"))
            with self.assertRaises(ValueError):
                adjudicate("coverage", assigned, first, second, result, decisions=template, resolved=resolved)
            write_rows(template, RELEVANCE, [{"id": "article", "label": "core",
                                             "published": "2026-08-03", "reason": "Основание арбитража",
                                             "url": "https://example.org/unrelated"}])
            adjudicate("coverage", assigned, first, second, result, decisions=template, resolved=resolved)
            rendered = resolved.read_text(encoding="utf-8-sig")
            self.assertIn(source["url"], rendered)
            self.assertIn("adjudicated", rendered)
            self.assertNotIn("unrelated", rendered)
            self.assertEqual(result["adjudication"], {"resolved": 1, "disputes_resolved": 1})

    def test_import_only_exposes_a_valid_complete_pair(self):
        with tempfile.TemporaryDirectory() as name:
            root, source = (Path(name) / leaf for leaf in ("live", "source"))
            source.mkdir()
            when = "20260907024500"
            run = {"settings": {"start": "2026-09-07", "end": "2026-09-07"}}
            for suffix in ("", ".translation"):
                with ZipFile(source / f"{when}{suffix}.gkg.csv.zip", "w") as archive:
                    archive.writestr("records.csv", "\t".join([""] * 27) + "\n")
                if not suffix:
                    with self.assertRaises(FileNotFoundError):
                        ingest(root, source, when)
                    self.assertEqual(archives_for(root, run), [])
            location = ingest(root, source, when)
            self.assertEqual(ingest(root, source, when), location)
            self.assertEqual(len(archives_for(root, run)), 2)
            (location / f"{when}.gkg.csv.zip").write_bytes(b"bad")
            with self.assertRaises(ValueError):
                archives_for(root, run)
    def test_blind_agreement_records_unavailable_labels_separately(self):
        coders = {
            "first": {key: {"label": value} for key, value in {"a": "core", "b": "context", "c": "core"}.items()},
            "second": {key: {"label": value} for key, value in
                       {"a": "core", "b": "other", "c": "unavailable"}.items()},
        }
        result, = compare_coders(coders)
        self.assertEqual(result["n"], 2)
        self.assertEqual(result["agreement"], .5)
        self.assertEqual(result["totals_by_coder"], [3, 3])
        self.assertEqual(sum(pair["n"] for pair in result["cross_tab"]), 3)

    def test_archive_aliases_only_remove_publisher_variants(self):
        self.assertEqual(key_for("http://www.turkmenistan.gov.tm/index.php/tk/habar/1/example/"),
                         key_for("https://turkmenistan.gov.tm/tk/habar/1/example"))
        self.assertNotEqual(key_for("https://orient.tm/en/posts/106790"),
                            key_for("https://orient.tm/ru/posts/106790/translated"))
        rules = title_tk("Taryhy muzeýde Bitaraplyk gününe bagyşlanan sergi")
        self.assertIn("tk_museum_display", rules)
        self.assertEqual(title_tk("Halkara ulag sergisi açyldy"), [])

    def test_outbound_links_need_a_clear_publisher(self):
        base = "https://news.yam.md/ro/story/1"
        article = "https://moldova1.md/p/123"
        link = '<a href="' + article + '"><span>Citeşte toată ştirea</span></a>'
        self.assertEqual(original_link(link, base), article)
        self.assertEqual(original_link(link + '<a href="https://news.yam.md/ro/story/2">Citește toată știrea</a>', base), article)
        self.assertEqual(original_link(link + '<a href="https://example.org/a">Citește toată știrea</a>', base), "")
