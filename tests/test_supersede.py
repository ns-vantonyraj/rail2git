"""Retiring a duplicate spec into the one that survives.

The point of the command is provenance: the retired file leaves the backlog but
still says which spec replaced it, and a spec retired earlier keeps the reason
it was retired for.
"""

import textwrap
from pathlib import Path

from rail2git.supersede import plan_supersede, rewrite

SPEC = textwrap.dedent(
    """\
    ---
    schema_version: 1
    id: TC-1001
    title: Events report renders
    product: Advanced Analytics
    feature: Reports
    component: unassigned
    owner: '@ns-mhirwani'
    priority: P2
    category:
    - functional
    test_layer: e2e
    automation_status: manual-backlog
    automation:
      test_refs: []
    traceability:
      covers:
      - C123
      jira: []
    ---

    ## Objective

    The events report renders.

    ## Notes

    Migrated from TestRail C123.
    """
)

DEPRECATED_SPEC = textwrap.dedent(
    """\
    ---
    schema_version: 1
    id: TC-0999
    title: Old thing
    product: Advanced Analytics
    feature: Reports
    component: unassigned
    owner: '@ns-mhirwani'
    priority: P2
    category:
    - functional
    test_layer: e2e
    automation_status: deprecated
    deprecated:
      reason: 'TestRail Deprecated section'
      since: '2026-03-04'
    traceability:
      covers:
      - C999
      jira: []
    ---

    ## Objective

    Old.
    """
)


SURVIVOR = SPEC.replace("TC-1001", "TC-2083").replace("C123", "C456")

def write_tree(tmp_path: Path, **files: str) -> Path:
    root = tmp_path / "specs" / "advanced-analytics" / "reports"
    root.mkdir(parents=True)
    (root / "TC-2083-survivor.md").write_text(SURVIVOR, encoding="utf-8")
    for name, text in files.items():
        (root / f"{name}.md").write_text(text, encoding="utf-8")
    return tmp_path / "specs"


# ---- rewriting -----------------------------------------------------------

def test_live_spec_becomes_deprecated_and_names_the_survivor():
    updated, already = rewrite(SPEC, survivor_tc="TC-2083", since="2026-12-15")
    lines = updated.splitlines()
    assert already is False
    assert "automation_status: deprecated" in lines
    start = lines.index("deprecated:")
    assert lines[start + 1] == "  reason: 'duplicate of TC-2083'"
    assert lines[start + 2] == "  since: '2026-12-15'"
    assert lines[start + 3] == "  superseded_by: TC-2083"
    # still before automation, so a later rewrite does not reshuffle the file
    assert start < lines.index("automation:")
    assert "## Objective" in updated  # the body is untouched


def test_already_deprecated_keeps_its_original_reason_and_date():
    updated, already = rewrite(DEPRECATED_SPEC, survivor_tc="TC-1587", since="2026-12-15")
    lines = updated.splitlines()
    assert already is True
    start = lines.index("deprecated:")
    assert lines[start + 1] == "  reason: 'TestRail Deprecated section'"
    assert lines[start + 2] == "  since: '2026-03-04'"
    assert lines[start + 3] == "  superseded_by: TC-1587"
    assert lines.count("automation_status: deprecated") == 1


def test_a_custom_reason_is_used_when_given():
    updated, _ = rewrite(SPEC, survivor_tc="TC-2083", since="2026-12-15", reason="same steps")
    assert "  reason: 'same steps'" in updated


def test_rewrite_is_idempotent():
    once, _ = rewrite(SPEC, survivor_tc="TC-2083", since="2026-12-15")
    twice, _ = rewrite(once, survivor_tc="TC-2083", since="2026-12-15")
    assert once == twice


# ---- planning ------------------------------------------------------------

def test_plan_resolves_the_case_that_claims_it(tmp_path):
    root = write_tree(tmp_path, **{"TC-1001-events-report": SPEC})
    results, missing = plan_supersede(
        root, case_ids=["C123"], survivor_tc="TC-2083", since="2026-12-15"
    )
    assert missing == []
    assert len(results) == 1
    assert results[0].case_id == "C123"
    assert results[0].path.name == "TC-1001-events-report.md"
    assert "superseded_by: TC-2083" in results[0].text


def test_an_unclaimed_case_is_reported_not_guessed(tmp_path):
    root = write_tree(tmp_path, **{"TC-1001-events-report": SPEC})
    results, missing = plan_supersede(
        root, case_ids=["C404"], survivor_tc="TC-2083", since="2026-12-15"
    )
    assert results == []
    assert missing == ["C404"]


def test_the_survivor_cannot_be_retired_into_itself(tmp_path):
    root = write_tree(tmp_path, **{"TC-1001-events-report": SPEC})
    try:
        plan_supersede(root, case_ids=["C123"], survivor_tc="TC-1001", since="2026-12-15")
    except ValueError as exc:
        assert "already the survivor" in str(exc)
    else:
        raise AssertionError("expected ValueError")


def test_the_survivor_must_exist(tmp_path):
    root = write_tree(tmp_path, **{"TC-1001-events-report": SPEC})
    try:
        plan_supersede(root, case_ids=["C123"], survivor_tc="TC-7777", since="2026-12-15")
    except ValueError as exc:
        assert "no spec is named" in str(exc)
    else:
        raise AssertionError("expected ValueError")


def test_the_survivor_must_look_like_a_tc_id(tmp_path):
    root = write_tree(tmp_path, **{"TC-1001-events-report": SPEC})
    try:
        plan_supersede(root, case_ids=["C123"], survivor_tc="2083", since="2026-12-15")
    except ValueError as exc:
        assert "TC id" in str(exc)
    else:
        raise AssertionError("expected ValueError")
