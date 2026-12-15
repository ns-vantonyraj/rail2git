"""More than one automation repo: qualified refs, and specs that follow tests.

Two behaviours are pinned here.

* A reference names its repo only when the import covered more than one, so a
  single-repo store stays unqualified and re-binding it does not churn specs.
* In follow mode each spec lands in the repo that owns most of its tests, and
  cases with no test at all land in the home repo.
"""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

import yaml

from rail2git import spec
from rail2git.bind import load_refs
from rail2git.cli import _import_destinations
from rail2git.ids import ProductRange
from rail2git.importer import apply_import, plan_import, test_refs as build_refs
from rail2git.indexer import IndexResult, scan_repo
from rail2git.model import AutomatedTest
from rail2git.render import render_body
from rail2git.runtime import dangling_refs
from rail2git.select import SpecRow, node_ids, select as select_specs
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


def make_test(path: str, name: str, repo: str, *case_ids: str) -> AutomatedTest:
    return AutomatedTest(
        path=path,
        name=name,
        language="python",
        framework="pytest",
        repo=repo,
        case_ids=case_ids,
    )


def two_repo_index() -> IndexResult:
    return IndexResult(
        repo="alpha + beta",
        tests=[
            make_test("tests/alpha.py", "Alpha::a", "alpha", "C4003"),
            make_test("tests/beta.py", "Beta::b", "beta", "C4002"),
        ],
    )


class ScanRepoTest(unittest.TestCase):
    def test_every_test_knows_its_repo(self) -> None:
        index = scan_repo(FIXTURE_REPO)
        self.assertTrue(index.tests)
        self.assertEqual({t.repo for t in index.tests}, {FIXTURE_REPO.name})
        self.assertEqual(index.repo_names, [FIXTURE_REPO.name])


class RefShapeTest(unittest.TestCase):
    def test_repo_is_omitted_for_a_single_repo(self) -> None:
        refs = build_refs([make_test("a.py", "A::a", "alpha", "C1")])
        self.assertEqual(refs, ({"path": "a.py", "name": "A::a"},))

    def test_repo_is_written_when_asked_for(self) -> None:
        refs = build_refs([make_test("a.py", "A::a", "alpha", "C1")], include_repo=True)
        self.assertEqual(refs, ({"path": "a.py", "name": "A::a", "repo": "alpha"},))


class FollowModeTest(unittest.TestCase):
    def setUp(self) -> None:
        self.snapshot = load_snapshot(FIXTURE_SNAPSHOT)
        self.schema = spec.load_schema()
        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name)
        self.roots = {
            "alpha": base / "alpha" / "specs",
            "beta": base / "beta" / "specs",
        }

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def plan(self, index: IndexResult | None = None):
        return plan_import(
            self.snapshot,
            specs_root=self.roots["alpha"],
            product=PRODUCT,
            index=index or two_repo_index(),
            specs_roots=self.roots,
            home="alpha",
        )

    def by_case(self, plan) -> dict[str, str]:
        return {item.case.tr_id: item.root for item in plan.create}

    def test_spec_follows_the_repo_that_owns_the_test(self) -> None:
        plan = self.plan()
        roots = self.by_case(plan)
        self.assertEqual(roots["C4002"], "beta")
        self.assertEqual(roots["C4003"], "alpha")

    def test_a_case_with_no_test_goes_home(self) -> None:
        plan = self.plan()
        roots = self.by_case(plan)
        for case_id in ("C4001", "C4004", "C4006", "C4007"):
            self.assertEqual(roots[case_id], "alpha", case_id)

    def test_files_are_written_under_each_store(self) -> None:
        plan = self.plan()
        written = apply_import(
            plan,
            specs_root=self.roots["alpha"],
            schema=self.schema,
            specs_roots=self.roots,
        )
        self.assertEqual(len(written), plan.creates)
        for path in written:
            self.assertTrue(path.is_file())
            self.assertTrue(
                str(path).startswith(str(self.roots["alpha"]))
                or str(path).startswith(str(self.roots["beta"]))
            )
        beta = [p for p in written if str(p).startswith(str(self.roots["beta"]))]
        self.assertEqual(len(beta), 1)
        self.assertIn("TC-", beta[0].name)

    def test_refs_are_repo_qualified_when_several_repos_were_indexed(self) -> None:
        plan = self.plan()
        beta = next(item for item in plan.create if item.case.tr_id == "C4002")
        self.assertIn("repo: beta", beta.document)

    def test_a_repo_without_a_store_falls_back_home(self) -> None:
        index = IndexResult(
            repo="gamma", tests=[make_test("tests/g.py", "Gamma::g", "gamma", "C4002")]
        )
        plan = self.plan(index)
        self.assertEqual(self.by_case(plan)["C4002"], "alpha")

    def test_an_unknown_home_is_rejected(self) -> None:
        with self.assertRaises(ValueError):
            plan_import(
                self.snapshot,
                specs_root=self.roots["alpha"],
                product=PRODUCT,
                specs_roots=self.roots,
                home="nowhere",
            )


class PrimaryModeTest(unittest.TestCase):
    def test_omitting_specs_roots_writes_everything_to_one_tree(self) -> None:
        snapshot = load_snapshot(FIXTURE_SNAPSHOT)
        with tempfile.TemporaryDirectory() as tmp:
            plan = plan_import(
                snapshot, specs_root=tmp, product=PRODUCT, index=two_repo_index()
            )
            self.assertEqual({item.root for item in plan.create}, {""})

    def test_a_single_repo_index_writes_unqualified_refs(self) -> None:
        snapshot = load_snapshot(FIXTURE_SNAPSHOT)
        index = IndexResult(
            repo="alpha", tests=[make_test("a.py", "A::a", "alpha", "C4002")]
        )
        with tempfile.TemporaryDirectory() as tmp:
            plan = plan_import(snapshot, specs_root=tmp, product=PRODUCT, index=index)
        doc = next(item.document for item in plan.create if item.case.tr_id == "C4002")
        self.assertNotIn("repo:", doc)


class DestinationsTest(unittest.TestCase):
    def args(self, **over):
        base = dict(specs=None, specs_mode=None, repo=[], home_repo=None)
        base.update(over)
        return SimpleNamespace(**base)

    def test_naming_specs_means_primary(self) -> None:
        roots, home, specs_roots = _import_destinations(self.args(specs="../store"))
        self.assertEqual(roots, {"": Path("../store")})
        self.assertIsNone(specs_roots)

    def test_omitting_specs_means_follow(self) -> None:
        roots, home, specs_roots = _import_destinations(self.args(repo=["/x/alpha", "/x/beta"]))
        self.assertEqual(sorted(roots), ["alpha", "beta"])
        self.assertEqual(roots["alpha"], Path("/x/alpha/specs"))
        self.assertEqual(home, "alpha")
        self.assertIsNotNone(specs_roots)

    def test_follow_without_a_repo_is_an_error(self) -> None:
        with self.assertRaises(ValueError):
            _import_destinations(self.args())

    def test_home_repo_can_be_named(self) -> None:
        _, home, _ = _import_destinations(
            self.args(repo=["/x/alpha", "/x/beta"], home_repo="beta")
        )
        self.assertEqual(home, "beta")


class BindRepoTest(unittest.TestCase):
    def mapping(self, tmp: str, repos: list[str]) -> Path:
        path = Path(tmp) / "mapping.json"
        path.write_text(
            json.dumps(
                {
                    "repos": repos,
                    "matched": [
                        {
                            "tr_ids": ["C123"],
                            "spec_id": "TC-1000",
                            "kind": "1:1",
                            "confidence": 1.0,
                            "rationale": "",
                            "tests": ["tests/x.py::T::t"],
                            "test_repos": [repos[0]],
                        }
                    ],
                }
            ),
            encoding="utf-8",
        )
        return path

    def test_one_repo_leaves_the_ref_unqualified(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            refs = load_refs(self.mapping(tmp, ["alpha"]))
        self.assertEqual(refs["C123"], [{"path": "tests/x.py", "name": "T::t"}])

    def test_several_repos_qualify_the_ref(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            refs = load_refs(self.mapping(tmp, ["alpha", "beta"]))
        self.assertEqual(
            refs["C123"], [{"path": "tests/x.py", "name": "T::t", "repo": "alpha"}]
        )


def row(spec_id: str, *refs: dict[str, str]) -> SpecRow:
    return SpecRow(
        spec_id=spec_id,
        title="t",
        priority="P1",
        status="automated",
        component="looker-events",
        feature="alerts",
        refs=refs,
    )


class SelectRepoTest(unittest.TestCase):
    rows = [
        row("TC-1000", {"path": "a.py", "name": "A::a", "repo": "alpha"}),
        row("TC-1001", {"path": "b.py", "name": "B::b", "repo": "beta"}),
        row("TC-1002", {"path": "c.py", "name": "C::c"}),
    ]

    def test_no_filter_keeps_everything(self) -> None:
        self.assertEqual(len(select_specs(self.rows)), 3)

    def test_repo_filter_keeps_only_that_repo(self) -> None:
        chosen = select_specs(self.rows, repos=["beta"])
        self.assertEqual([r.spec_id for r in chosen], ["TC-1001"])

    def test_unqualified_refs_match_in_a_single_repo_store(self) -> None:
        rows = [row("TC-1002", {"path": "c.py", "name": "C::c"})]
        chosen = select_specs(rows, repos=["alpha"])
        self.assertEqual([r.spec_id for r in chosen], ["TC-1002"])

    def test_unqualified_refs_are_stale_in_a_multi_repo_store(self) -> None:
        chosen = select_specs(self.rows, repos=["alpha"])
        self.assertEqual([r.spec_id for r in chosen], ["TC-1000"])

    def test_node_ids_drop_the_other_repos_tests(self) -> None:
        self.assertEqual(node_ids(self.rows, repos=["beta"]), ["b.py::B::b"])


class TemplateTest(unittest.TestCase):
    def test_template_replaces_sections(self) -> None:
        snapshot = load_snapshot(FIXTURE_SNAPSHOT)
        case = snapshot.cases[0]
        body = render_body(case, "## What and why\n\n{{objective}}\n\n{{notes}}\n")
        self.assertIn("## What and why", body)
        self.assertNotIn("## Preconditions", body)
        self.assertIn(case.tr_id, body)

    def test_unknown_placeholder_is_an_error(self) -> None:
        snapshot = load_snapshot(FIXTURE_SNAPSHOT)
        with self.assertRaises(ValueError) as raised:
            render_body(snapshot.cases[0], "{{nope}}")
        self.assertIn("nope", str(raised.exception))

    def test_default_body_is_unchanged(self) -> None:
        snapshot = load_snapshot(FIXTURE_SNAPSHOT)
        body = render_body(snapshot.cases[0])
        self.assertEqual(
            body.splitlines()[:1], ["## Objective"]
        )
        for heading in ("## Preconditions", "## Test Data", "## Steps", "## Expected Results", "## Notes"):
            self.assertIn(heading, body)


def spec_document(body: str, refs: list[dict[str, str]] | None = None) -> str:
    frontmatter = {
            "schema_version": 1,
            "id": "TC-1000",
            "title": "Example spec title",
            "product": "Advanced Analytics",
            "feature": "Alerts",
            "component": "unassigned",
            "owner": "@ns-mhirwani",
            "priority": "P2",
            "category": ["functional"],
            "test_layer": "e2e",
            "automation_status": "automated",
        "automation": {"test_refs": refs or []},
        "traceability": {"covers": ["C1234"], "jira": []},
    }
    return "---\n" + yaml.safe_dump(frontmatter, sort_keys=False) + "---\n\n" + body


class DanglingRepoTest(unittest.TestCase):
    def write_spec(self, root: Path, refs: list[dict[str, str]]) -> None:
        directory = root / "advanced-analytics" / "alerts"
        directory.mkdir(parents=True, exist_ok=True)
        (directory / "TC-1000-example.md").write_text(
            spec_document("## Objective\n\nx\n", refs), encoding="utf-8"
        )

    def test_a_ref_from_another_repo_does_not_resolve(self) -> None:
        index = IndexResult(
            repo="alpha + beta",
            tests=[make_test("a.py", "A::a", "alpha", "C123"), make_test("b.py", "B::b", "beta", "C123")],
        )
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.write_spec(root, [{"path": "b.py", "name": "B::b", "repo": "alpha"}])
            problems = dangling_refs(root, index)
        self.assertEqual(len(problems), 1)

    def test_a_matching_repo_resolves(self) -> None:
        index = IndexResult(repo="beta", tests=[make_test("b.py", "B::b", "beta", "C123")])
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.write_spec(root, [{"path": "b.py", "name": "B::b", "repo": "beta"}])
            self.assertEqual(dangling_refs(root, index), [])


class StoreTemplateTest(unittest.TestCase):
    def test_a_template_declares_the_required_sections(self) -> None:
        required = spec.required_sections_from("## Why\n\nx\n\n## How\n\ny\n")
        self.assertEqual(required, ("## Why", "## How"))

    def test_a_store_without_a_template_keeps_the_canonical_sections(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(spec.required_sections(tmp), spec.REQUIRED_BODY_SECTIONS)

    def test_a_store_template_relaxes_validation(self) -> None:
        schema = spec.load_schema()
        document = spec_document("## Why\n\nx\n\n## How\n\ny\n")
        self.assertTrue(spec.validate_text(document, schema))
        self.assertEqual(
            spec.validate_text(document, schema, required=("## Why", "## How")), []
        )

    def test_the_template_is_read_from_the_store(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "_meta").mkdir()
            (root / "_meta" / "spec-template.md").write_text("## Why\n\n## How\n")
            self.assertEqual(spec.required_sections(root), ("## Why", "## How"))


if __name__ == "__main__":
    unittest.main()
