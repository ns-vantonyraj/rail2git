"""Triage rules and the line-level edits they make.

The edits land in files a reviewer reads by hand, so the tests pin both the
result and its position: `deprecated:` belongs before `automation:`, and `tags:`
before `test_layer:`, so a later rewrite does not reshuffle the file.
"""

import tempfile
import textwrap
from pathlib import Path

from rail2git import frontmatter as fm
from rail2git.model import TestRailCase
from rail2git.triage import Rule, load_rules, plan_triage, rewrite

SPEC = textwrap.dedent(
    """\
    ---
    schema_version: 1
    id: TC-1000
    title: Example
    product: Advanced Analytics
    feature: Alerts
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

    Example.

    ## Notes

    Migrated from TestRail C123. Source section: Looker functionality > Events > Alerts.
    """
)


def case(**overrides):
    base = dict(
        tr_id="C123",
        title="t",
        objective="",
        preconditions="",
        steps=(("do", ""),),
        section_path=("Looker functionality", "Events", "Alerts"),
        automation_type="pylark",
        automatable=True,
        automated=False,
        priority_id=3,
        jira_keys=(),
        updated_on="2026-03-04",
    )
    base.update(overrides)
    return TestRailCase(**base)


# ---- frontmatter helpers -------------------------------------------------

def test_set_scalar_replaces_only_that_line():
    frontmatter, _ = fm.split(SPEC)
    updated = fm.set_scalar(frontmatter, "automation_status", "deprecated")
    assert "automation_status: deprecated" in updated
    assert updated.replace("deprecated", "manual-backlog") == frontmatter


def test_add_list_item_creates_the_key_before_test_layer():
    frontmatter, _ = fm.split(SPEC)
    updated = fm.add_list_item(frontmatter, "tags", "needs-steps", {"test_layer"})
    lines = updated.splitlines()
    assert lines[lines.index("tags:") + 1] == "- needs-steps"
    test_layer_at = next(i for i, line in enumerate(lines) if line.startswith("test_layer:"))
    assert lines.index("tags:") < test_layer_at


def test_add_list_item_is_idempotent():
    frontmatter, _ = fm.split(SPEC)
    once = fm.add_list_item(frontmatter, "tags", "needs-steps", {"test_layer"})
    twice = fm.add_list_item(once, "tags", "needs-steps", {"test_layer"})
    assert once == twice


# ---- actions -------------------------------------------------------------

def test_deprecate_sets_status_and_block_before_automation():
    updated = rewrite(SPEC, action="deprecate", reason="TestRail Deprecated section", since="2026-03-04")
    lines = updated.splitlines()
    assert "automation_status: deprecated" in lines
    start = lines.index("deprecated:")
    assert lines[start + 1] == "  reason: 'TestRail Deprecated section'"
    assert lines[start + 2] == "  since: '2026-03-04'"  # quoted, or YAML makes it a date
    assert start < lines.index("automation:")


def test_tag_adds_only_a_tag():
    updated = rewrite(SPEC, action="tag", tag="needs-steps")
    assert "- needs-steps" in updated
    assert updated.replace("\ntags:\n- needs-steps", "") == SPEC


# ---- rules ---------------------------------------------------------------

def test_section_prefix_rule_claims_the_whole_subtree():
    assert Rule("r", {"section_prefix": ["Deprecated"]}, "deprecate", reason="x").matches(
        case(section_path=("Deprecated", "Old", "Thing"))
    )


def test_steps_none_rule_ignores_cases_with_steps():
    rule = Rule("r", {"steps": "none"}, "tag", tag="needs-steps")
    assert not rule.matches(case(steps=(("do", ""),)))
    assert rule.matches(case(steps=()))


def test_updated_before_is_an_upper_bound():
    rule = Rule("r", {"updated_before": "2025-01-01"}, "tag", tag="x")
    assert rule.matches(case(updated_on="2024-06-01"))
    assert not rule.matches(case(updated_on="2025-01-01"))


def test_load_rules_rejects_an_unknown_action(tmp_path):
    path = tmp_path / "triage.yaml"
    path.write_text("rules:\n  - name: bad\n    action: delete\n", encoding="utf-8")
    try:
        load_rules(path)
    except ValueError as exc:
        assert "unknown action" in str(exc)
    else:
        raise AssertionError("expected ValueError")


# ---- planning ------------------------------------------------------------

def test_only_gap_cases_are_touched(tmp_path):
    spec_dir = tmp_path / "advanced-analytics" / "alerts"
    spec_dir.mkdir(parents=True)
    (spec_dir / "TC-1000-example.md").write_text(SPEC, encoding="utf-8")

    rules = [Rule("r", {"steps": "none"}, "tag", tag="needs-steps")]
    plan = plan_triage(tmp_path, [case(steps=())], ["C123"], rules)
    assert plan.total == 1

    plan = plan_triage(tmp_path, [case(steps=(("do", ""),))], ["C123"], rules)
    assert plan.total == 0
