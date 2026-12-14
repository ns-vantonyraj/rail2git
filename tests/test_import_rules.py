"""The decisions the importer makes on its own behalf.

Each of these maps a TestRail signal onto a schema field that TestRail has no
column for, so the rule needs to be pinned: a change here silently relabels
thousands of specs.
"""

from rail2git.importer import (
    automation_status,
    display_title,
    feature_folders,
    infer_test_layer,
    not_automatable_reason,
)
from rail2git.model import TestRailCase


def case(**overrides):
    base = dict(
        tr_id="C1",
        title="t",
        objective="",
        preconditions="",
        steps=(),
        section_path=("Root", "Leaf"),
        automation_type="pylark",
        automatable=None,
        automated=None,
        priority_id=3,
        jira_keys=(),
        updated_on="2026-01-01",
    )
    base.update(overrides)
    return TestRailCase(**base)


def test_automated_flag_wins():
    assert automation_status(case(automated=True, automatable=True)) == "automated"


def test_explicitly_not_automatable_is_its_own_status():
    assert automation_status(case(automated=False, automatable=False)) == "not-automatable"


def test_automatable_but_not_automated_is_backlog():
    assert automation_status(case(automated=False, automatable=True)) == "manual-backlog"


def test_unset_flags_are_backlog():
    assert automation_status(case(automated=None, automatable=None)) == "manual-backlog"


def test_reason_only_attached_to_the_not_automatable_status():
    assert not_automatable_reason(case(automated=False, automatable=False))
    assert not_automatable_reason(case(automated=False, automatable=True)) == ""


def test_api_hint_beats_ui_hint():
    c = case(title="Dashboard shows tenant", steps=(("POST /api/v1/tenant", ""),))
    assert infer_test_layer(c) == "api"


def test_ui_wording_is_e2e():
    c = case(title="Analyst opens the dashboard", steps=(("click the Filter button", ""),))
    assert infer_test_layer(c) == "e2e"


def test_no_hint_defaults_to_api():
    assert infer_test_layer(case(title="tenant status")) == "api"


def test_feature_is_the_leaf_section():
    folders = feature_folders([case(tr_id="C1", section_path=("Looker", "Events", "Alerts"))])
    assert folders["C1"] == "Alerts"


def test_repeated_leaf_names_are_qualified_by_parent():
    cases = [
        case(tr_id="C1", section_path=("Looker", "Events", "Alerts")),
        case(tr_id="C2", section_path=("Looker", "Dashboards", "Alerts")),
        case(tr_id="C3", section_path=("Looker", "Events", "Filters")),
    ]
    folders = feature_folders(cases)
    assert folders["C1"] == "Events Alerts"
    assert folders["C2"] == "Dashboards Alerts"
    assert folders["C3"] == "Filters"  # unique leaf stays bare


def test_case_without_a_section_gets_the_general_folder():
    assert feature_folders([case(section_path=())])["C1"] == "General"


def test_normal_titles_pass_through_untouched():
    assert display_title(case(title="Page events - Measures - #Sessions")) == (
        "Page events - Measures - #Sessions"
    )


def test_placeholder_titles_are_named_not_invented():
    title = display_title(case(tr_id="C1981515", title="?", section_path=("A", "Spec")))
    assert len(title) >= 8
    assert "C1981515" in title and "Spec" in title
