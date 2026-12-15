"""Decoding TestRail's HTML-ish free text into spec-ready plain text.

TestRail stores ``custom_steps`` and ``custom_preconds`` as HTML fragments even
though the API documents them as strings. Before this was handled, a case's
whole step list landed in a single Markdown table cell as literal ``<p>`` tags.
These tests pin the decode so a 2,886-case import renders as readable steps.
"""

import json

from rail2git.snapshot import _html_lines, _steps, load_snapshot
from rail2git.render import render_body


def test_html_paragraphs_become_separate_lines():
    raw = (
        '<p data-pasted="true">&nbsp; 1. POST /api/v1/provision/tenant → expect 201</p>'
        '<p>&nbsp; 2. GET /api/v1/provision/tenant → verify tenant is in list</p>'
    )
    assert _html_lines(raw) == [
        "1. POST /api/v1/provision/tenant → expect 201",
        "2. GET /api/v1/provision/tenant → verify tenant is in list",
    ]


def test_br_and_list_items_split_and_entities_decode():
    raw = "first<br>second&amp;third<ul><li>alpha</li><li>beta</li></ul>"
    assert _html_lines(raw) == ["first", "second&third", "alpha", "beta"]


def test_plain_text_is_untouched():
    assert _html_lines("line one\nline two") == ["line one", "line two"]
    assert _html_lines(None) == []


def test_separated_steps_win_over_the_free_text_blob():
    steps = _steps(
        "<p>blob</p>",
        "",
        [
            {"content": "<p>click Save</p>", "expected": "<p>dialog closes</p>"},
            {"content": "<p>reopen</p>", "expected": "<p>state persisted</p>"},
        ],
    )
    assert steps == (("click Save", "dialog closes"), ("reopen", "state persisted"))


def test_empty_separated_steps_fall_back_to_lines():
    steps = _steps("<p>a</p><p>b</p>", "", [])
    assert steps == (("a", ""), ("b", ""))


def test_leading_step_numbers_are_stripped():
    """The table's # column already counts; a hand-written "1." is double numbering."""
    assert _steps("<p>1. do a</p><p>2) do b</p><p>done</p>", "") == (
        ("do a", ""),
        ("do b", ""),
        ("done", ""),
    )


def test_step_numbers_without_a_space_are_stripped():
    """TestRail writes "1.Navigate"; the missing space used to defeat the strip."""
    assert _steps("<p>1.Navigate to the Looker</p><p>2.Open the Explorer</p>", "") == (
        ("Navigate to the Looker", ""),
        ("Open the Explorer", ""),
    )


def test_expected_text_is_unnumbered_too():
    assert _steps("<p>1.Go</p>", "<p>1.The page loads</p>") == (("Go", "The page loads"),)


def test_a_decimal_is_not_mistaken_for_step_numbering():
    assert _steps("<p>2.5 million records must fit</p>", "") == (
        ("2.5 million records must fit", ""),
    )


def test_loaded_case_renders_clean_steps(tmp_path):
    """The whole chain: raw API case -> snapshot -> spec body, with no markup left."""
    snapshot = {
        "source": {"host": "h", "project_id": 17, "suite_id": 929, "captured_at": "x"},
        "sections": [{"id": 1, "name": "S", "parent_id": None}],
        "cases": [
            {
                "id": 5,
                "title": "t",
                "custom_preconds": "<p>be logged in</p>",
                "custom_steps": "<p>one</p><p>two</p><p>three</p>",
                "custom_expected": None,
                "custom_steps_separated": None,
                "section_id": 1,
                "custom_automation_type": 0,
                "custom_automatable": 1,
                "custom_automated": 1,
                "priority_id": 3,
                "refs": "",
                "updated_on": 1767225600,
            }
        ],
    }
    path = tmp_path / "snapshot.json"
    path.write_text(json.dumps(snapshot), encoding="utf-8")

    case = load_snapshot(path).cases[0]
    body = render_body(case)

    assert case.preconditions == "be logged in"
    assert case.steps == (("one", ""), ("two", ""), ("three", ""))
    step_rows = [ln for ln in body.splitlines() if ln.startswith("| ")]
    assert len(step_rows) == 4  # header + three steps
    assert "<p>" not in body and "&nbsp;" not in body
    assert "- be logged in" in body
