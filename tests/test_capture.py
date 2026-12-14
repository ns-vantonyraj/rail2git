"""Raw TestRail output -> snapshot envelope.

The test that matters most is the round trip: a captured file must load back
through `snapshot.load_snapshot` with the section path resolved, because that is
the only thing standing between a raw API dump and a real import.
"""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from rail2git.capture import build, load_cases, load_sections, write_snapshot
from rail2git.snapshot import load_snapshot

FIXTURES = Path(__file__).parent / "fixtures"
CASES = FIXTURES / "tr-cases.json"
SECTIONS = FIXTURES / "tr-sections.json"


def captured(**kwargs):
    return build(
        load_cases(CASES),
        load_sections(SECTIONS),
        project_id=17,
        suite_id=929,
        host="https://example.testrail.net",
        captured_at="2026-12-14T00:00:00Z",
        **kwargs,
    )


class CaptureTest(unittest.TestCase):
    def setUp(self) -> None:
        self.envelope, self.report = captured()

    def test_envelope_shape(self) -> None:
        self.assertEqual(sorted(self.envelope), ["cases", "sections", "source"])
        source = self.envelope["source"]
        self.assertEqual(source["project_id"], 17)
        self.assertEqual(source["suite_id"], 929)
        self.assertEqual(source["captured_at"], "2026-12-14T00:00:00Z")
        self.assertEqual(len(self.envelope["cases"]), 4)
        self.assertEqual(len(self.envelope["sections"]), 3)

    def test_cases_are_verbatim(self) -> None:
        original = {case["id"]: case for case in load_cases(CASES)}
        for case in self.envelope["cases"]:
            self.assertEqual(case, original[case["id"]])

    def test_cases_sorted_by_id(self) -> None:
        ids = [case["id"] for case in self.envelope["cases"]]
        self.assertEqual(ids, sorted(ids))

    def test_section_parent_chain_is_preserved(self) -> None:
        nested = next(s for s in self.envelope["sections"] if s["id"] == 102)
        self.assertEqual(nested["parent_id"], 101)

    def test_missing_section_is_reported(self) -> None:
        self.assertTrue(
            any("section 999" in w for w in self.report.warnings),
            self.report.warnings,
        )

    def test_duplicate_title_is_reported(self) -> None:
        self.assertTrue(
            any("duplicate title" in w for w in self.report.warnings),
            self.report.warnings,
        )

    def test_bad_flag_value_is_reported(self) -> None:
        self.assertTrue(
            any("custom_automatable=2" in w for w in self.report.warnings),
            self.report.warnings,
        )

    def test_extra_sections_resolve_a_gap(self) -> None:
        env, report = captured(extra_sections=[{"id": 999, "name": "Late", "parent_id": None}])
        self.assertEqual(len(env["sections"]), 4)
        self.assertFalse(any("section 999" in w for w in report.warnings))

    def test_output_is_deterministic(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            first = write_snapshot(captured()[0], Path(tmp) / "a.json").read_text()
            second = write_snapshot(captured()[0], Path(tmp) / "b.json").read_text()
        self.assertEqual(first, second)


class RoundTripTest(unittest.TestCase):
    def test_captured_file_loads_with_section_path(self) -> None:
        envelope, _ = captured()
        with tempfile.TemporaryDirectory() as tmp:
            path = write_snapshot(envelope, Path(tmp) / "snapshot.json")
            snapshot = load_snapshot(path)

        self.assertEqual(snapshot.suite_id, 929)
        self.assertEqual(snapshot.project_id, 17)
        by_id = {case.tr_id: case for case in snapshot.cases}
        self.assertEqual(len(by_id), 4)

        nested = by_id["C51000001"]
        self.assertEqual(nested.section_path, ("Gateway", "Rewriter"))
        self.assertTrue(nested.automated)
        self.assertEqual(nested.jira_keys, ("ENG-0000000", "DTE-000000"))

        # an orphan section resolves to an empty path rather than exploding
        self.assertEqual(by_id["C51000004"].section_path, ())


class InputShapeTest(unittest.TestCase):
    def test_accepts_bare_list_and_envelope(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            bare = Path(tmp) / "bare.json"
            bare.write_text(json.dumps([{"id": 1, "title": "x", "section_id": None}]))
            wrapped = Path(tmp) / "wrapped.json"
            wrapped.write_text(json.dumps({"cases": [{"id": 1, "title": "x", "section_id": None}]}))
            self.assertEqual(load_cases(bare), load_cases(wrapped))


if __name__ == "__main__":
    unittest.main()
