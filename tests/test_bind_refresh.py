"""Writing test references, and re-rendering bodies without losing frontmatter.

Both operations touch specs that ownership and triage have already edited, so
the tests pin the invariant that matters: the frontmatter survives.
"""

import json
import tempfile
import textwrap
from pathlib import Path

from rail2git.bind import load_refs, plan_bind
from rail2git.importer import apply_refresh, plan_refresh
from rail2git.snapshot import Snapshot, _steps
from rail2git.model import TestRailCase

SPEC = textwrap.dedent(
    """\
    ---
    schema_version: 1
    id: TC-1000
    title: Example
    owner: '@ns-mhirwani'
    component: looker-events
    tags:
    - needs-steps
    automation_status: automated
    automation:
      test_refs: []
    traceability:
      covers:
      - C123
      jira: []
    ---

    ## Objective

    Old body.

    ## Notes

    Migrated from TestRail C123. Source section: A > B.
    """
)


def _write(root: Path, name: str = "TC-1000-example.md", text: str = SPEC) -> Path:
    directory = root / "advanced-analytics" / "alerts"
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / name
    path.write_text(text, encoding="utf-8")
    return path


# ---- bind ----------------------------------------------------------------

MAPPING = {
    "matched": [
        {"tr_ids": ["C123"], "tests": ["data_qe/tests/x.py::TestX::test_one"]},
    ],
    "flag_updates": [
        {"tr_ids": ["C123"], "tests": ["data_qe/tests/y.py::TestY::test_two"]},
    ],
    "coverage_gap": [{"tr_ids": ["C999"], "tests": []}],
}


def test_load_refs_collects_only_bound_buckets(tmp_path):
    path = tmp_path / "mapping.json"
    path.write_text(json.dumps(MAPPING), encoding="utf-8")
    refs = load_refs(path)
    assert "C999" not in refs
    assert [r["name"] for r in refs["C123"]] == ["TestX::test_one", "TestY::test_two"]


def test_bind_replaces_the_automation_block_and_keeps_frontmatter(tmp_path):
    spec = _write(tmp_path)
    updates, missing = plan_bind(tmp_path, {"C123": [{"path": "a/b.py", "name": "T::t"}]})
    assert missing == [] and len(updates) == 1

    text = updates[0][1]
    assert "test_refs: []" not in text
    assert "path: a/b.py" in text and "name: T::t" in text
    assert "owner: '@ns-mhirwani'" in text
    assert "tags:\n- needs-steps" in text
    assert "Old body." in text


# ---- refresh -------------------------------------------------------------

def case(**overrides):
    base = dict(
        tr_id="C123",
        title="Example",
        objective="New objective",
        preconditions="",
        steps=_steps("<p>1.Do the thing</p>", ""),
        section_path=("A", "B"),
        automation_type="pylark",
        automatable=True,
        automated=True,
        priority_id=3,
        jira_keys=(),
        updated_on="2026-01-01",
    )
    base.update(overrides)
    return TestRailCase(**base)


def test_refresh_rewrites_the_body_and_keeps_frontmatter(tmp_path):
    spec = _write(tmp_path)
    snapshot = Snapshot(host="h", project_id=1, suite_id=2, captured_at="x", cases=(case(),))

    updates, missing = plan_refresh(snapshot, specs_root=tmp_path)
    assert missing == [] and len(updates) == 1

    apply_refresh(updates)
    text = spec.read_text(encoding="utf-8")
    assert "New objective" in text
    assert "Old body." not in text
    # the numbering fix reaches the file through the re-render
    assert "| 1 | Do the thing | — |" in text
    # and nothing in the frontmatter moved
    assert "owner: '@ns-mhirwani'" in text
    assert "component: looker-events" in text
    assert "tags:\n- needs-steps" in text


def test_refresh_is_a_no_op_when_the_body_already_matches(tmp_path):
    snapshot = Snapshot(host="h", project_id=1, suite_id=2, captured_at="x", cases=(case(),))
    _write(tmp_path)
    plan_refresh(snapshot, specs_root=tmp_path)
    updates, _ = plan_refresh(snapshot, specs_root=tmp_path)
    assert len(updates) == 1  # first pass still differs from the stale body

    apply_refresh(updates)
    updates, _ = plan_refresh(snapshot, specs_root=tmp_path)
    assert updates == []
