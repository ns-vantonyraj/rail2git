"""Indexer behaviour on a fixture repo shaped like the real ones.

The cases worth pinning: class-level decorators cascade, param marks count,
comment refs are weak, and a sibling describe block does not leak into the
next suite's path.
"""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from rail2git.indexer import scan_repo, write_index

FIXTURE_REPO = Path(__file__).parent / "fixtures" / "repo"


class IndexerTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.result = scan_repo(FIXTURE_REPO)
        cls.by_name = {test.name: test for test in cls.result.tests}

    def test_finds_every_test_and_nothing_else(self) -> None:
        self.assertEqual(len(self.result.tests), 8)  # 5 python + 3 typescript
        self.assertNotIn("not_a_test", self.by_name)
        self.assertNotIn("helper", self.by_name)
        self.assertFalse(any("beforeEach" in name for name in self.by_name))

    def test_marker_binding(self) -> None:
        test = self.by_name["test_rejects_expired_code"]
        self.assertEqual(test.case_ids, ("C4001",))
        self.assertEqual(test.framework, "pytest")

    def test_class_decorator_cascades_to_methods(self) -> None:
        test = self.by_name["TestLegacy::test_one"]
        self.assertEqual(test.case_ids, ("C4002",))

    def test_param_marks_are_found(self) -> None:
        test = self.by_name["test_parametrized"]
        self.assertEqual(test.case_ids, ("C4003",))
        sources = {b.case_id: b.source for b in self.result.bindings}
        self.assertEqual(sources["C4003"], "decorator")

    def test_comment_refs_are_weak_not_bindings(self) -> None:
        test = self.by_name["test_comment_only"]
        self.assertEqual(test.case_ids, ())
        weak = {b.case_id for b in self.result.weak}
        self.assertIn("C4004", weak)
        strong = {b.case_id for b in self.result.bindings}
        self.assertNotIn("C4004", strong)

    def test_ts_binding_and_name(self) -> None:
        test = self.by_name["Checkout::rejects expired code"]
        self.assertEqual(test.case_ids, ("C4005",))
        self.assertEqual(test.framework, "playwright")

    def test_sibling_describe_does_not_leak(self) -> None:
        test = self.by_name["Promotions::applies a percentage discount"]
        self.assertTrue(test.name.startswith("Promotions::"), test.name)
        self.assertNotIn("Checkout", test.name)

    def test_duplicates_detected(self) -> None:
        duplicates = self.result.duplicates()
        self.assertIn("C4001", duplicates)
        self.assertEqual(len(duplicates["C4001"]), 2)

    def test_summary_shape(self) -> None:
        summary = self.result.summary()
        self.assertEqual(summary["tests"], 8)
        self.assertEqual(summary["unique_case_ids"], 4)  # C4001..C4003, C4005
        self.assertEqual(summary["weak_refs"], 1)
        self.assertEqual(summary["duplicate_case_ids"], 1)

    def test_json_output_round_trips(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = write_index(self.result, Path(tmp) / "index.json")
            data = json.loads(path.read_text())
        self.assertEqual(data["summary"]["tests"], 8)
        self.assertEqual(len(data["tests"]), 8)
        self.assertIsInstance(data["bindings"], list)


if __name__ == "__main__":
    unittest.main()
