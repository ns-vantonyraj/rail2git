"""JUnit -> _status -> runtime block.

The properties that matter: a run lands under the *spec* id (not the legacy case
id), re-ingesting the same run does not double-count, and rolling up twice is a
no-op.
"""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from rail2git import render, spec
from rail2git.indexer import scan_repo
from rail2git.junit import TestRun, parse_junit
from rail2git.model import TestRailCase
from rail2git.runtime import (
    case_to_spec,
    dangling_refs,
    ingest,
    match_runs,
    record,
    rollup,
    runtime_block,
)

FIXTURE_REPO = Path(__file__).parent / "fixtures" / "repo"
FIXTURE_JUNIT = Path(__file__).parent / "fixtures" / "junit.xml"


def write_spec(root: Path, tc_id: str, case_id: str) -> Path:
    """A real, schema-valid spec covering one legacy case."""
    case = TestRailCase(
        tr_id=case_id,
        title=f"Case {case_id}",
        objective="objective",
        preconditions="precondition",
        steps=(("act", "expect"),),
    )
    document = render.render_spec(
        case,
        spec_id=tc_id,
        product="Advanced Analytics",
        feature="Checkout",
        component="unassigned",
        owner="@ns-qlo",
        covers=(case_id,),
    )
    path = root / "advanced-analytics" / "checkout" / f"{tc_id}-{case_id.lower()}.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(document, encoding="utf-8")
    return path


class JUnitTest(unittest.TestCase):
    def test_parses_runs_and_outcomes(self) -> None:
        runs = parse_junit(FIXTURE_JUNIT)
        self.assertEqual(len(runs), 4)
        by_name = {run.name: run for run in runs}
        self.assertEqual(by_name["test_one"].result, "passed")
        self.assertEqual(by_name["test_parametrized[1]"].result, "failed")
        self.assertIn("assert 1 == 2", by_name["test_parametrized[1]"].message)


class MatchTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.index = scan_repo(FIXTURE_REPO)
        cls.runs = parse_junit(FIXTURE_JUNIT)
        cls.matched, cls.unmatched = match_runs(cls.runs, cls.index)

    def test_matches_across_frameworks(self) -> None:
        cases = {case for item in self.matched for case in item.case_ids}
        self.assertEqual(cases, {"C4002", "C4003", "C4005"})

    def test_parametrised_suffix_is_stripped(self) -> None:
        by_name = {item.run.name: item for item in self.matched}
        self.assertEqual(by_name["test_parametrized[1]"].case_ids, ("C4003",))

    def test_playwright_title_separator_is_normalised(self) -> None:
        by_name = {item.run.name: item for item in self.matched}
        self.assertIn("Checkout › rejects expired code", by_name)
        self.assertEqual(by_name["Checkout › rejects expired code"].case_ids, ("C4005",))

    def test_unbound_test_stays_unmatched(self) -> None:
        names = {run.name for run in self.unmatched}
        self.assertEqual(names, {"test_comment_only"})


class IngestTest(unittest.TestCase):
    def setUp(self) -> None:
        self.index = scan_repo(FIXTURE_REPO)
        self.runs = parse_junit(FIXTURE_JUNIT)
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        write_spec(self.root, "TC-2000", "C4002")
        write_spec(self.root, "TC-2001", "C4003")
        write_spec(self.root, "TC-2002", "C4005")

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_status_is_keyed_by_spec_id(self) -> None:
        self.assertEqual(case_to_spec(self.root), {"C4002": "TC-2000", "C4003": "TC-2001", "C4005": "TC-2002"})
        _, _, touched, orphaned = ingest(
            self.runs, self.index, self.root, commit="abc1234", at="2026-12-14T00:00:00Z"
        )
        self.assertEqual(touched, ["TC-2000", "TC-2001", "TC-2002"])
        self.assertEqual(orphaned, [])
        status = json.loads((self.root / "_status" / "TC-2001.json").read_text())
        self.assertEqual(status["last_result"], "failed")
        self.assertEqual(status["consecutive_failures"], 1)

    def test_reingesting_the_same_run_does_not_double_count(self) -> None:
        args = dict(commit="abc1234", at="2026-12-14T00:00:00Z")
        ingest(self.runs, self.index, self.root, **args)
        ingest(self.runs, self.index, self.root, **args)
        status = json.loads((self.root / "_status" / "TC-2000.json").read_text())
        self.assertEqual(status["window"]["runs"], 1)

    def test_a_second_run_opens_the_window(self) -> None:
        ingest(self.runs, self.index, self.root, commit="abc1234", at="2026-12-14T00:00:00Z")
        ingest(self.runs, self.index, self.root, commit="def5678", at="2026-12-15T00:00:00Z")
        status = json.loads((self.root / "_status" / "TC-2000.json").read_text())
        self.assertEqual(status["window"]["runs"], 2)
        # verified_commit is derived at rollup, not stored per run
        self.assertEqual(status["runs"][-1]["commit"], "def5678")

    def test_case_with_no_spec_is_reported(self) -> None:
        (self.root / "advanced-analytics" / "checkout" / "TC-2002-c4005.md").unlink()
        _, _, _, orphaned = ingest(self.runs, self.index, self.root, commit="abc1234", at="2026-12-14T00:00:00Z")
        self.assertEqual(orphaned, ["C4005"])


class RollupTest(unittest.TestCase):
    def setUp(self) -> None:
        self.index = scan_repo(FIXTURE_REPO)
        self.runs = parse_junit(FIXTURE_JUNIT)
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.spec_path = write_spec(self.root, "TC-2000", "C4002")
        ingest(self.runs, self.index, self.root, commit="abc1234", at="2026-12-14T00:00:00Z")

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_runtime_block_written(self) -> None:
        changed = rollup(self.root)
        self.assertEqual(changed, [self.spec_path])
        frontmatter, _ = spec.load_document(self.spec_path)
        runtime = frontmatter["runtime"]
        self.assertEqual(runtime["last_result"], "passed")
        self.assertEqual(runtime["verified_commit"], "abc1234")
        self.assertEqual(runtime["window"]["runs"], 1)

    def test_rollup_is_idempotent(self) -> None:
        rollup(self.root)
        self.assertEqual(rollup(self.root), [])

    def test_other_frontmatter_is_preserved(self) -> None:
        before, _ = spec.load_document(self.spec_path)
        rollup(self.root)
        after, _ = spec.load_document(self.spec_path)
        for key in ("id", "title", "owner", "traceability", "automation_status"):
            self.assertEqual(before[key], after[key])

    def test_spec_still_validates_after_rollup(self) -> None:
        rollup(self.root)
        self.assertEqual(spec.validate_document(self.spec_path, spec.load_schema()), [])

    def test_dry_run_writes_nothing(self) -> None:
        original = self.spec_path.read_text()
        changed = rollup(self.root, apply=False)
        self.assertEqual(len(changed), 1)
        self.assertEqual(self.spec_path.read_text(), original)


class DanglingRefTest(unittest.TestCase):
    def test_unresolvable_ref_is_reported(self) -> None:
        index = scan_repo(FIXTURE_REPO)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = write_spec(root, "TC-3000", "C9999")
            text = path.read_text().replace(
                "  test_refs: []",
                "  test_refs:\n  - path: nope/missing.py\n    name: gone",
            )
            path.write_text(text)
            problems = dangling_refs(root, index)
        self.assertEqual(len(problems), 1)
        self.assertEqual(problems[0][1]["path"], "nope/missing.py")


class ErroredRunTest(unittest.TestCase):
    """A test that could not run is "error" in JUnit and not green in the store.

    The schema allows passed | failed | skipped | not-run, so the summary maps
    it; the per-run entry keeps JUnit's word, and the message says why.
    """

    def test_run_entry_keeps_error_but_the_summary_says_failed(self) -> None:
        run = TestRun(
            classname="pkg.mod.Thing",
            name="test_setup",
            duration=0.5,
            result="error",
            message="Could not retrieve secret from the vault",
        )
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            record(root, "TC-2000", run, commit="abc1234", at="2026-12-15T00:00:00Z")
            status = json.loads((root / "_status" / "TC-2000.json").read_text())

        self.assertEqual(status["runs"][0]["result"], "error")
        self.assertEqual(status["last_result"], "failed")
        self.assertEqual(status["consecutive_failures"], 1)
        self.assertEqual(runtime_block(status)["last_result"], "failed")

    def test_a_status_file_written_before_the_mapping_still_rolls_up(self) -> None:
        status = {"last_result": "error", "last_run_at": "", "last_duration_sec": 0}
        self.assertEqual(runtime_block(status)["last_result"], "failed")


class FlakinessTest(unittest.TestCase):
    """Only a mixed window is flaky. Consistently failing is broken, not flaky."""

    def status(self, *results: str) -> dict:
        return {
            "runs": [
                {
                    "at": f"2026-12-{15 + i:02d}T00:00:00Z",
                    "commit": "abc",
                    "result": r,
                    "duration": 1.0,
                }
                for i, r in enumerate(results)
            ]
        }

    def test_one_failure_is_not_flakiness(self) -> None:
        self.assertEqual(runtime_block(self.status("failed"))["flakiness_score"], 0.0)

    def test_always_failing_is_not_flakiness(self) -> None:
        self.assertEqual(
            runtime_block(self.status("failed", "failed", "failed"))["flakiness_score"], 0.0
        )

    def test_a_mixed_window_measures_the_failure_rate(self) -> None:
        block = runtime_block(self.status("passed", "failed", "passed", "failed"))
        self.assertEqual(block["flakiness_score"], 0.5)

    def test_an_error_counts_as_a_failure_in_a_mixed_window(self) -> None:
        block = runtime_block(self.status("passed", "error"))
        self.assertEqual(block["flakiness_score"], 0.5)
        self.assertEqual(block["window"]["failures"], 1)


if __name__ == "__main__":
    unittest.main()
