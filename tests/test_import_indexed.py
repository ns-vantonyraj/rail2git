"""Import driven by the code index rather than TestRail's flags.

The rule under test: when an index is supplied, "automated" means a test binds
the case, and nothing else. A flag alone no longer earns the word.
"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from rail2git import spec
from rail2git.ids import ProductRange
from rail2git.importer import apply_import, plan_import
from rail2git.indexer import merge, scan_repo
from rail2git.snapshot import load_snapshot

FIXTURE_REPO = Path(__file__).parent / "fixtures" / "repo"
FIXTURE_SNAPSHOT = Path(__file__).parent / "fixtures" / "snapshot-reconcile.json"

PRODUCT = ProductRange(
    slug="advanced-analytics",
    display_name="Advanced Analytics",
    owner="@ns-qlo",
    low=1000,
    high=1999,
    testrail_project=17,
    testrail_suites=(929,),
)


class IndexedImportTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.snapshot = load_snapshot(FIXTURE_SNAPSHOT)
        cls.index = scan_repo(FIXTURE_REPO)
        cls.schema = spec.load_schema()

    def _plan(self, tmp: str):
        return plan_import(self.snapshot, specs_root=tmp, product=PRODUCT, index=self.index)

    def test_bound_case_is_automated_with_refs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            plan = plan_import(self.snapshot, specs_root=tmp, product=PRODUCT, index=self.index)
            by_id = {item.case.tr_id: item for item in plan.create}
            frontmatter, _ = spec.parse_document(by_id["C4001"].document)
        self.assertEqual(frontmatter["automation_status"], "automated")
        self.assertEqual(len(frontmatter["automation"]["test_refs"]), 2)  # bound twice

    def test_unbound_case_is_manual_backlog_despite_the_flag(self) -> None:
        # C4004 is flagged automated 1/1 but only appears in a comment
        with tempfile.TemporaryDirectory() as tmp:
            plan = plan_import(self.snapshot, specs_root=tmp, product=PRODUCT, index=self.index)
            by_id = {item.case.tr_id: item for item in plan.create}
            frontmatter, _ = spec.parse_document(by_id["C4004"].document)
        self.assertEqual(frontmatter["automation_status"], "manual-backlog")
        self.assertEqual(frontmatter["automation"]["test_refs"], [])

    def test_disagreements_are_reported(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            plan = plan_import(self.snapshot, specs_root=tmp, product=PRODUCT, index=self.index)
        self.assertEqual(plan.flagged_but_unbound, ["C4004"])

    def test_without_index_flags_still_decide(self) -> None:
        # the pre-connection behaviour, kept for a suite whose code is unindexed
        with tempfile.TemporaryDirectory() as tmp:
            plan = plan_import(self.snapshot, specs_root=tmp, product=PRODUCT)
            by_id = {item.case.tr_id: item for item in plan.create}
            frontmatter, _ = spec.parse_document(by_id["C4004"].document)
        self.assertEqual(frontmatter["automation_status"], "automated")
        self.assertEqual(plan.flagged_but_unbound, [])

    def test_indexed_specs_still_validate(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            plan = plan_import(self.snapshot, specs_root=tmp, product=PRODUCT, index=self.index)
            written = apply_import(plan, specs_root=tmp, schema=self.schema)
            for path in written:
                self.assertEqual(spec.validate_document(path, self.schema), [])

    def test_regression_statuses_across_the_fixture(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            plan = plan_import(self.snapshot, specs_root=tmp, product=PRODUCT, index=self.index)
            statuses = {
                item.case.tr_id: spec.parse_document(item.document)[0]["automation_status"]
                for item in plan.create
            }
        self.assertEqual(
            statuses,
            {
                "C4001": "automated",   # bound twice
                "C4002": "automated",   # bound via class decorator
                "C4003": "automated",   # bound via param mark
                "C4004": "manual-backlog",  # flagged automated, comment-only
                "C4006": "manual-backlog",
                "C4007": "not-automatable",  # custom_automatable=0 survives even unbound
            },
        )


class MergeTest(unittest.TestCase):
    def test_merge_combines_tests_and_bindings(self) -> None:
        first = scan_repo(FIXTURE_REPO)
        merged = merge([first, first])
        self.assertEqual(len(merged.tests), 2 * len(first.tests))
        self.assertEqual(merged.files_scanned, 2 * first.files_scanned)
        self.assertIn(" + ", merged.repo)


if __name__ == "__main__":
    unittest.main()
