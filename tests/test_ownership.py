"""Applying owners.yaml to a spec tree.

The rewrite is deliberately surgical, and a family left unassigned is
deliberately fatal — writing TBD into a spec would look like accountability and
be its absence.
"""

import tempfile
import textwrap
from pathlib import Path

from rail2git.ownership import (
    Family,
    family_for,
    load_families,
    plan_ownership,
    rewrite_document,
    section_path,
)

SPEC = textwrap.dedent(
    """\
    ---
    schema_version: 1
    id: TC-1000
    title: Example
    product: Advanced Analytics
    feature: Alerts
    component: unassigned
    owner: '@ns-qlo'
    priority: P2
    ---

    ## Objective

    Example.

    ## Notes

    Migrated from TestRail C123. Source section: Looker functionality > Events > Alerts.
    """
)

FAMILIES = [
    Family("looker-events", ("Looker functionality", "Events"), "looker-events", "@ns-mhirwani", 1),
    Family("looker-all", ("Looker functionality",), "looker-misc", "@ns-mhirwani", 0),
]


def test_section_path_reads_the_notes_line():
    _, body = SPEC.split("---\n\n", 1)
    assert section_path(body) == ("Looker functionality", "Events", "Alerts")


def test_section_path_is_empty_when_the_line_is_absent():
    assert section_path("## Notes\n\nnothing here\n") == ()


def test_first_match_wins_so_order_is_specificity():
    assert family_for(("Looker functionality", "Events", "Alerts"), FAMILIES).key == "looker-events"
    assert family_for(("Looker functionality", "MISC"), FAMILIES).key == "looker-all"


def test_rewrite_changes_only_the_owner_line():
    updated = rewrite_document(SPEC, owner="@ns-mhirwani")
    assert "owner: '@ns-mhirwani'" in updated
    assert updated.replace("'@ns-mhirwani'", "'@ns-qlo'") == SPEC


def test_rewrite_can_set_the_component():
    updated = rewrite_document(SPEC, owner="@ns-mhirwani", component="looker-events")
    assert "component: looker-events" in updated


def test_unassigned_family_blocks_the_plan(tmp_path):
    spec_dir = tmp_path / "advanced-analytics" / "alerts"
    spec_dir.mkdir(parents=True)
    (spec_dir / "TC-1000-example.md").write_text(SPEC, encoding="utf-8")

    families = [
        Family("looker-events", ("Looker functionality", "Events"), "x", "TBD", 1),
    ]
    plan = plan_ownership(tmp_path, families)
    assert plan.unassigned == ["looker-events"]
    assert plan.updates == []


def test_a_spec_matching_no_family_is_reported_not_guessed(tmp_path):
    spec_dir = tmp_path / "advanced-analytics" / "orphan"
    spec_dir.mkdir(parents=True)
    body = SPEC.replace("Source section: Looker functionality > Events > Alerts.", "")
    (spec_dir / "TC-1001-orphan.md").write_text(body, encoding="utf-8")

    plan = plan_ownership(tmp_path, FAMILIES)
    assert len(plan.unmapped) == 1
    assert plan.updates == []


def test_already_correct_specs_are_counted_as_unchanged(tmp_path):
    spec_dir = tmp_path / "advanced-analytics" / "alerts"
    spec_dir.mkdir(parents=True)
    (spec_dir / "TC-1000-example.md").write_text(
        SPEC.replace("'@ns-qlo'", "'@ns-mhirwani'"), encoding="utf-8"
    )
    plan = plan_ownership(tmp_path, FAMILIES)
    assert plan.unchanged == 1
    assert plan.updates == []


def test_load_families_rejects_a_family_without_a_prefix(tmp_path):
    path = tmp_path / "owners.yaml"
    path.write_text("families:\n  - key: broken\n    owner: '@x'\n", encoding="utf-8")
    try:
        load_families(path)
    except ValueError as exc:
        assert "no section_prefix" in str(exc)
    else:
        raise AssertionError("expected ValueError")
