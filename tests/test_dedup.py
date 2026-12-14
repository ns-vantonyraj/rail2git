"""Dedup clustering on a fixture repo built to separate the two recommendations.

`a` and `b` bind the same case id — one of those tests is redundant (merge).
`b` and `c` share a test name but bind different cases — one parameterized test
would express both (parameterize).
"""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from rail2git.dedup import find_clusters, to_markdown, write_report
from rail2git.indexer import scan_repo

FIXTURE_REPO = Path(__file__).parent / "fixtures" / "dedup-repo"


class DedupTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.index = scan_repo(FIXTURE_REPO)
        cls.clusters = find_clusters(cls.index)

    def test_owner_attribution(self) -> None:
        owners = {test.owner for test in self.index.tests}
        self.assertEqual(owners, {"@team-a", "@team-b"})

    def test_two_clusters(self) -> None:
        self.assertEqual(len(self.clusters), 2)

    def test_shared_case_recommends_merge(self) -> None:
        merges = [c for c in self.clusters if c.recommendation == "merge"]
        self.assertEqual(len(merges), 1)
        cases = {case for test in merges[0].tests for case in test.case_ids}
        self.assertEqual(cases, {"C7001"})
        self.assertEqual(len(merges[0].tests), 2)

    def test_same_leaf_different_case_recommends_parameterize(self) -> None:
        params = [c for c in self.clusters if c.recommendation == "parameterize"]
        self.assertEqual(len(params), 1)
        cases = {case for test in params[0].tests for case in test.case_ids}
        self.assertEqual(cases, {"C7002", "C7003"})

    def test_cross_owner_filter_drops_intra_team_cluster(self) -> None:
        cross = find_clusters(self.index, cross_owner_only=True)
        self.assertEqual(len(cross), 1)
        self.assertEqual(cross[0].recommendation, "merge")  # @team-a vs @team-b

    def test_clusters_report_signal_kinds(self) -> None:
        kinds = {signal.kind for cluster in self.clusters for signal in cluster.signals}
        self.assertIn("shared_case", kinds)
        self.assertIn("same_leaf", kinds)

    def test_report_is_markdown_and_says_report_only(self) -> None:
        text = to_markdown(self.clusters)
        self.assertIn("# Dedup report", text)
        self.assertIn("Report only", text)
        self.assertIn("merge", text)
        self.assertIn("parameterize", text)


class DedupOutputTest(unittest.TestCase):
    def test_writes_both_files(self) -> None:
        clusters = find_clusters(scan_repo(FIXTURE_REPO))
        with tempfile.TemporaryDirectory() as tmp:
            markdown, data = write_report(clusters, tmp)
            self.assertTrue(markdown.is_file())
            payload = json.loads(data.read_text())
        self.assertEqual(len(payload["clusters"]), 2)
        self.assertTrue(all(c["recommendation"] in {"merge", "parameterize", "review"} for c in payload["clusters"]))


class NonDuplicatesTest(unittest.TestCase):
    def setUp(self) -> None:
        self.index = scan_repo(Path(__file__).parent / "fixtures" / "repo")
        self.clusters = find_clusters(self.index)

    def test_shared_case_is_a_merge(self) -> None:
        merges = [c for c in self.clusters if c.recommendation == "merge"]
        self.assertEqual(len(merges), 1)
        self.assertEqual(
            {t.name for t in merges[0].tests},
            {"test_rejects_expired_code", "test_duplicate_binding"},
        )

    def test_cross_layer_same_name_is_only_a_review(self) -> None:
        # the Python API test and the Playwright test share an intent, not a
        # duplicate — and a weak signal must not absorb it into the merge cluster
        reviews = [c for c in self.clusters if c.recommendation == "review"]
        self.assertEqual(len(reviews), 1)
        self.assertEqual(
            {t.name for t in reviews[0].tests},
            {"test_rejects_expired_code", "Checkout::rejects expired code"},
        )
        self.assertTrue(all(s.kind == "name_similarity" for s in reviews[0].signals))


if __name__ == "__main__":
    unittest.main()
