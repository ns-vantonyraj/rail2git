"""Render a normalised TestRail case into a canonical spec document.

The frontmatter is emitted in a fixed key order and the body in a fixed section
order. Both exist so that generated diffs are reviewable: a changed field is a
one-line diff, not a reordered block that a human has to re-read in full.
"""

from __future__ import annotations

import re
from typing import Any, Sequence

import yaml

from .model import TestRailCase

KEY_ORDER = (
    "schema_version",
    "id",
    "title",
    "product",
    "feature",
    "component",
    "owner",
    "priority",
    "category",
    "tags",
    "test_layer",
    "automation_status",
    "not_automatable_reason",
    "deprecated",
    "automation",
    "traceability",
    "environment",
    "estimated_duration_sec",
    "runtime",
)


def _ordered(frontmatter: dict[str, Any]) -> dict[str, Any]:
    ordered = {key: frontmatter[key] for key in KEY_ORDER if key in frontmatter}
    ordered.update({k: v for k, v in frontmatter.items() if k not in ordered})
    return ordered


def dump_frontmatter(frontmatter: dict[str, Any]) -> str:
    return yaml.safe_dump(
        _ordered(frontmatter),
        sort_keys=False,
        default_flow_style=False,
        allow_unicode=True,
        width=100,
    ).rstrip()


def build_frontmatter(
    *,
    spec_id: str,
    title: str,
    product: str,
    feature: str,
    component: str,
    owner: str,
    priority: str = "P2",
    categories: Sequence[str] = ("functional",),
    tags: Sequence[str] = (),
    test_layer: str = "api",
    automation_status: str = "automated",
    not_automatable_reason: str = "",
    deprecated: dict[str, Any] | None = None,
    test_refs: Sequence[dict[str, Any]] = (),
    covers: Sequence[str] = (),
    jira: Sequence[dict[str, str]] = (),
    environment: Sequence[str] = (),
    estimated_duration_sec: int | None = None,
) -> dict[str, Any]:
    frontmatter: dict[str, Any] = {
        "schema_version": 1,
        "id": spec_id,
        "title": title,
        "product": product,
        "feature": feature,
        "component": component,
        "owner": owner,
        "priority": priority,
        "category": list(categories),
    }
    if tags:
        frontmatter["tags"] = list(tags)
    frontmatter["test_layer"] = test_layer
    frontmatter["automation_status"] = automation_status
    if automation_status == "not-automatable":
        frontmatter["not_automatable_reason"] = (
            not_automatable_reason or "TODO: state why this case has no automatable interface"
        )
    if deprecated:
        frontmatter["deprecated"] = deprecated
    frontmatter["automation"] = {"test_refs": list(test_refs)}
    frontmatter["traceability"] = {"covers": list(covers), "jira": list(jira)}
    if environment:
        frontmatter["environment"] = list(environment)
    if estimated_duration_sec is not None:
        frontmatter["estimated_duration_sec"] = estimated_duration_sec
    return frontmatter


def _cell(text: str) -> str:
    cleaned = text.replace("|", "\\|").replace("\n", " ").strip()
    return cleaned or "—"


def body_sections(case: TestRailCase) -> dict[str, str]:
    """The body's pieces, by name — the vocabulary a body template uses."""
    preconditions = [ln.strip() for ln in case.preconditions.splitlines() if ln.strip()]
    if case.steps:
        steps = ["| # | Action | Expected |", "|---|---|---|"]
        for index, (action, expected) in enumerate(case.steps, start=1):
            steps.append(f"| {index} | {_cell(action)} | {_cell(expected)} |")
    else:
        steps = ["_No steps recorded in TestRail._"]

    expected_results = [exp.strip() for _, exp in case.steps if exp.strip()]
    notes = f"Migrated from TestRail {case.tr_id}."
    if case.section_path:
        notes += f" Source section: {' > '.join(case.section_path)}."

    return {
        "case_id": str(case.tr_id),
        "title": case.title,
        "objective": case.objective.strip() or case.title,
        "preconditions": "\n".join(f"- {ln}" for ln in preconditions)
        if preconditions
        else "_None recorded in TestRail._",
        "test_data": "```json\n{}\n```",
        "steps": "\n".join(steps),
        "expected": "\n".join(f"- {exp}" for exp in expected_results)
        if expected_results
        else "_Derived from the steps above._",
        "notes": notes,
    }


_BODY_SECTIONS = (
    ("objective", "## Objective"),
    ("preconditions", "## Preconditions"),
    ("test_data", "## Test Data"),
    ("steps", "## Steps"),
    ("expected", "## Expected Results"),
    ("notes", "## Notes"),
)

def render_body(case: TestRailCase, template: str | None = None) -> str:
    """The Markdown body, canonical unless ``template`` says otherwise.

    A template is a Markdown file using ``{{objective}}``, ``{{steps}}`` and the
    other keys from :func:`body_sections`. It controls the body only: the
    frontmatter is what the schema validates, so letting a template rewrite it
    would simply move the failure to validation time.
    """
    sections = body_sections(case)
    if template is None:
        blocks = [sections[key] for key, _ in _BODY_SECTIONS]
        lines: list[str] = []
        for (_, heading), block in zip(_BODY_SECTIONS, blocks):
            lines += [heading, "", block, ""]
        return "\n".join(lines[:-1]) + "\n"

    unknown = sorted(set(re.findall(r"\{\{\s*(\w+)\s*\}\}", template)) - set(sections))
    if unknown:
        raise ValueError(
            f"unknown placeholder(s) in template: {', '.join(unknown)}; "
            f"available: {', '.join(sections)}"
        )
    filled = re.sub(r"\{\{\s*(\w+)\s*\}\}", lambda m: sections[m.group(1)], template)
    return filled if filled.endswith("\n") else filled + "\n"


def render_spec(
    case: TestRailCase,
    *,
    body_template: str | None = None,
    **kwargs: Any,
) -> str:
    """Build a complete spec document (frontmatter + body).

    Keyword arguments are those of :func:`build_frontmatter`. ``title`` defaults
    to the TestRail case title; pass it explicitly only to override, e.g. when
    the case title is the legacy phrasing and the spec should be clearer.
    """
    kwargs.setdefault("title", case.title)
    frontmatter = build_frontmatter(**kwargs)
    return f"---\n{dump_frontmatter(frontmatter)}\n---\n\n{render_body(case, body_template)}"
