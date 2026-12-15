"""Duplicate-title grouping and the verdict it proposes.

The verdict is a claim about content, not titles: identical steps mean merge,
different steps mean rename, no steps mean someone has to look.
"""

import tempfile
from pathlib import Path

from rail2git.duplicates import find_groups, summarise, to_markdown
from rail2git.model import TestRailCase


def case(tr_id, title, steps, section=("S",)):
    return TestRailCase(
        tr_id=tr_id,
        title=title,
        objective="",
        preconditions="",
        steps=steps,
        section_path=section,
        automation_type="pylark",
        automatable=True,
        automated=False,
        priority_id=3,
        jira_keys=(),
        updated_on="2026-01-01",
    )


SPEC = """---
schema_version: 1
id: {tc}
title: t
automation_status: manual-backlog
traceability:
  covers:
  - {case_id}
  jira: []
---
"""


def write_spec(root, tc, case_id):
    path = root / f"{tc}-x.md"
    path.write_text(SPEC.format(tc=tc, case_id=case_id), encoding="utf-8")


def test_identical_steps_are_a_merge_candidate(tmp_path):
    cases = [
        case("C1", "Same", (("do it", ""),)),
        case("C2", "Same", (("do it", ""),)),
    ]
    groups = find_groups(cases, tmp_path)
    assert len(groups) == 1
    assert groups[0].verdict == "merge"


def test_different_steps_need_new_titles(tmp_path):
    cases = [
        case("C1", "Same", (("do one", ""),)),
        case("C2", "Same", (("do two", ""),)),
    ]
    assert find_groups(cases, tmp_path)[0].verdict == "distinct"


def test_missing_steps_everywhere_is_no_content(tmp_path):
    cases = [case("C1", "Same", ()), case("C2", "Same", ())]
    assert find_groups(cases, tmp_path)[0].verdict == "no-content"


def test_whitespace_and_case_do_not_create_a_false_distinct(tmp_path):
    cases = [
        case("C1", "Same", (("Do   it", ""),)),
        case("C2", "Same", (("do it", ""),)),
    ]
    assert find_groups(cases, tmp_path)[0].verdict == "merge"


def test_titles_only_collide_within_the_same_section(tmp_path):
    cases = [
        case("C1", "Same", (("do", ""),), section=("A",)),
        case("C2", "Same", (("do", ""),), section=("B",)),
    ]
    assert find_groups(cases, tmp_path) == []


def test_spec_ids_and_status_are_attached(tmp_path):
    write_spec(tmp_path, "TC-1000", "C1")
    cases = [case("C1", "Same", (("do", ""),)), case("C2", "Same", (("do", ""),))]
    group = find_groups(cases, tmp_path)[0]
    labels = [m.label for m in group.members]
    assert "C1 (TC-1000)" in labels
    assert any(m.status == "manual-backlog" for m in group.members)


def test_markdown_counts_and_groups_by_verdict(tmp_path):
    cases = [
        case("C1", "A", (("do", ""),)),
        case("C2", "A", (("do", ""),)),
        case("C3", "B", (("one", ""),)),
        case("C4", "B", (("two", ""),)),
    ]
    groups = find_groups(cases, tmp_path)
    assert summarise(groups) == {"merge": 1, "distinct": 1, "no-content": 0}
    markdown = to_markdown(groups)
    assert "## merge — 1 group(s)" in markdown
    assert "## distinct — 1 group(s)" in markdown
    assert "Report only" in markdown
