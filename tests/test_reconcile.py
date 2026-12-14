"""Bucket assignment against a fixture snapshot and a fixture repo.

The fixture is deliberately adversarial: one case bound twice, one bound but
flagged 0/0, one bound with the wrong flags, one automated-but-unbound, one
automatable gap, one manual case, and one case id that exists in code but not
in TestRail.
"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from rail2git.indexer import scan_repo
from rail2git.reconcile import reconcile, write_report
from rail2git.snapshot import load_snapshot

FIXTURE_REPO = Path(__file__).parent / "fixtures" / "repo"
FIXTURE_SNAPSHOT = Path(__file__).parent / "fixtures" / "snapshot-reconcile.json"


def ids(entries) -> set[str]:
    return {entry.tr_ids[0] for entry in entries}


class ReconcileTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.snapshot = load_snapshot(FIXTURE_SNAPSHOT)
        cls.index = scan_repo(FIXTURE_REPO)
        cls.report = reconcile(cls.snapshot, cls.index)

    def test_matched(self) -> None:
        self.assertEqual(ids(self.report.matched), {"C4001"})

    def test_bound_but_mis_flagged(self) -> None:
        self.assertEqual(ids(self.report.flag_updates), {"C4002", "C4003"})

    def test_coverage_buckets(self) -> None:
        self.assertEqual(ids(self.report.coverage_gap), {"C4006"})
        self.assertEqual(ids(self.report.coverage_manual), {"C4007"})

    def test_reverse_orphan(self) -> None:
        # C4004 appears only in a comment, which is weak — it does not bind
        self.assertEqual(ids(self.report.reverse_orphans), {"C4004"})

    def test_duplicate_detected(self) -> None:
        self.assertEqual(ids(self.report.duplicates), {"C4001"})
        self.assertEqual(len(self.report.duplicates[0].automated_tests), 2)
        self.assertEqual(self.report.matched[0].kind, "1:N")

    def test_orphan_case_id(self) -> None:
        orphan_ids = {binding.case_id for binding in self.report.orphan_ids}
        self.assertEqual(orphan_ids, {"C4005"})
        self.assertTrue(all(b.strong for b in self.report.orphan_ids))

    def test_suggestion_is_title_similarity_only(self) -> None:
        suggestions = {s.case_id: s for s in self.report.suggestions}
        self.assertIn("C4006", suggestions)
        self.assertEqual(suggestions["C4006"].score, 1.0)
        self.assertIn("valid", suggestions["C4006"].shared)
        # an already-bound case must never be re-suggested
        self.assertNotIn("C4001", suggestions)

    def test_no_suggestion_for_unrelated_titles(self) -> None:
        suggested = {s.case_id for s in self.report.suggestions}
        self.assertNotIn("C4007", suggested)
        self.assertNotIn("C4004", suggested)

    def test_summary_counts(self) -> None:
        summary = self.report.summary()
        self.assertEqual(summary["cases"], 6)
        self.assertEqual(summary["tests"], 8)
        self.assertEqual(summary["matched"], 1)
        self.assertEqual(summary["flag_updates"], 2)
        self.assertEqual(summary["orphan_ids"], 1)


class ReportOutputTest(unittest.TestCase):
    def test_writes_markdown_and_json(self) -> None:
        snapshot = load_snapshot(FIXTURE_SNAPSHOT)
        index = scan_repo(FIXTURE_REPO)
        report = reconcile(snapshot, index)
        with tempfile.TemporaryDirectory() as tmp:
            markdown, mapping = write_report(report, tmp)
            self.assertTrue(markdown.is_file())
            self.assertTrue(mapping.is_file())
            text = markdown.read_text()
            self.assertIn("# Reconcile report", text)
            self.assertIn("reverse_orphans", text)
            self.assertIn("Suggested bindings", text)


if __name__ == "__main__":
    unittest.main()
