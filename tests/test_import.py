"""Snapshot -> plan -> specs.

The properties worth defending: planning writes nothing, applied specs are
always valid, and re-running the same snapshot is a no-op.
"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from rail2git import spec
from rail2git.ids import ProductRange
from rail2git.importer import apply_import, existing_covers, plan_import
from rail2git.snapshot import load_snapshot

FIXTURE = Path(__file__).parent / "fixtures" / "snapshot-suite-929.json"

PRODUCT = ProductRange(
    slug="advanced-analytics",
    display_name="Advanced Analytics",
    owner="@ns-qlo",
    low=1000,
    high=1999,
    testrail_project=17,
    testrail_suites=(929,),
)


class SnapshotTest(unittest.TestCase):
    def setUp(self) -> None:
        self.snapshot = load_snapshot(FIXTURE)

    def test_envelope_and_count(self) -> None:
        self.assertEqual(self.snapshot.suite_id, 929)
        self.assertEqual(self.snapshot.project_id, 17)
        self.assertEqual(len(self.snapshot), 3)

    def test_section_path_resolves(self) -> None:
        self.assertEqual(
            self.snapshot.cases[0].section_path, ("NAA Query Rewriter",)
        )

    def test_flags_distinguish_unset_from_zero(self) -> None:
        first, second, third = self.snapshot.cases
        self.assertIs(first.automated, True)
        self.assertIs(second.automated, False)
        self.assertIs(second.automatable, True)
        self.assertIs(third.automatable, False)

    def test_jira_and_priority(self) -> None:
        first = self.snapshot.cases[0]
        self.assertEqual(first.jira_keys, ("ENG-0000000", "DTE-000000"))
        self.assertEqual(first.priority_id, 3)

    def test_epoch_becomes_iso_date(self) -> None:
        self.assertRegex(self.snapshot.cases[0].updated_on, r"^\d{4}-\d{2}-\d{2}$")


class PlanTest(unittest.TestCase):
    def setUp(self) -> None:
        self.snapshot = load_snapshot(FIXTURE)
        self.schema = spec.load_schema()

    def test_plan_writes_nothing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            plan = plan_import(self.snapshot, specs_root=tmp, product=PRODUCT)
            self.assertEqual(plan.creates, 3)
            self.assertEqual(plan.skips, 0)
            self.assertEqual(list(Path(tmp).rglob("*.md")), [])

    def test_status_mapping_is_conservative(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            plan = plan_import(self.snapshot, specs_root=tmp, product=PRODUCT)
            statuses = [
                spec.parse_document(item.document)[0]["automation_status"]
                for item in plan.create
            ]
        # 1/1 is automated, 0/1 is backlog (whether it *should* be automated is
        # reconcile's job), and 0/0 is an explicit "never automatable".
        self.assertEqual(statuses, ["automated", "manual-backlog", "not-automatable"])

    def test_paths_use_product_slug_and_feature(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            plan = plan_import(self.snapshot, specs_root=tmp, product=PRODUCT)
            path = plan.create[0].path
        self.assertEqual(path.parts[0], "advanced-analytics")
        self.assertEqual(path.parts[1], "naa-query-rewriter")
        self.assertTrue(path.name.startswith("TC-1000-"))

    def test_limit_caps_the_batch(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            plan = plan_import(self.snapshot, specs_root=tmp, product=PRODUCT, limit=2)
        self.assertEqual(plan.creates, 2)

    def test_feature_override(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            plan = plan_import(
                self.snapshot, specs_root=tmp, product=PRODUCT, feature_override="Gateway"
            )
        self.assertTrue(all(item.path.parts[1] == "gateway" for item in plan.create))


class ApplyTest(unittest.TestCase):
    def setUp(self) -> None:
        self.snapshot = load_snapshot(FIXTURE)
        self.schema = spec.load_schema()

    def test_applied_specs_validate(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            plan = plan_import(self.snapshot, specs_root=tmp, product=PRODUCT)
            written = apply_import(plan, specs_root=tmp, schema=self.schema)
            self.assertEqual(len(written), 3)
            for path in written:
                self.assertTrue(path.is_file())
                self.assertEqual(spec.validate_document(path, self.schema), [])

    def test_reimport_is_a_noop(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            apply_import(
                plan_import(self.snapshot, specs_root=tmp, product=PRODUCT),
                specs_root=tmp,
                schema=self.schema,
            )
            second = plan_import(self.snapshot, specs_root=tmp, product=PRODUCT)
            self.assertEqual(second.creates, 0)
            self.assertEqual(second.skips, 3)

    def test_covers_records_the_legacy_id(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            apply_import(
                plan_import(self.snapshot, specs_root=tmp, product=PRODUCT),
                specs_root=tmp,
                schema=self.schema,
            )
            claims = existing_covers(tmp)
        self.assertIn("C51000001", claims)
        self.assertEqual(len(claims), 3)


if __name__ == "__main__":
    unittest.main()
