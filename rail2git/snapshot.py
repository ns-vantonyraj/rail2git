"""Read a normalised TestRail snapshot into TestRailCase records.

The snapshot is our own format, not TestRail's raw response:

    {
      "source":   {"host": ..., "project_id": 17, "suite_id": 929, "captured_at": ...},
      "sections": [{"id": 101, "name": "...", "parent_id": null}, ...],
      "cases":    [ <TestRail API v2 case objects, unchanged>, ... ]
    }

Keeping the case objects unchanged means the capture step can be a thin dump
and this module owns all interpretation — including every place the legacy
model is lossy, which is noted inline.
"""

from __future__ import annotations

import datetime as _dt
import html as _html
import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping

from .model import TestRailCase

# Jira issue keys as they appear in TestRail's free-text `refs` field.
_JIRA_KEY = re.compile(r"^[A-Z][A-Z0-9]*-\d+$")

# Block-level tags end a line; inline tags do not. Getting this wrong merges
# every step into one row, which is exactly the failure this decoder exists for.
_BLOCK_END = re.compile(
    r"(?is)<\s*(?:br|/?p|/?div|/?li|/?ul|/?ol|/?tr|/?h[1-6])\b[^>]*>"
)
_TAG = re.compile(r"(?s)<[^>]+>")

# Steps are usually written "1. do this" by hand. The rendered table already
# has a # column, so the hand-numbering becomes noise ("1 | 1. do this").
# TestRail often omits the space ("1.Navigate to the Looker"), so the separator
# needs no trailing whitespace — but the next character must not be a digit,
# or "2.5 million records" would lose its "2.".
_STEP_NUMBER = re.compile(r"^\s*\d{1,2}\s*[.)]\s*(?=[^\d\s])")


@dataclass(frozen=True)
class Snapshot:
    host: str
    project_id: int | None
    suite_id: int | None
    captured_at: str
    cases: tuple[TestRailCase, ...]

    def __len__(self) -> int:
        return len(self.cases)


def _iso_date(value: Any) -> str:
    """TestRail timestamps are epoch seconds; emit an ISO date for the spec."""
    if isinstance(value, (int, float)) and value:
        return _dt.datetime.fromtimestamp(value, _dt.timezone.utc).date().isoformat()
    return str(value or "")


def _flag(value: Any) -> bool | None:
    """The 0/1 dropdowns, where None means 'never set' and is distinct from 0."""
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        return value
    if isinstance(value, int):
        return bool(value)
    text = str(value).strip()
    return bool(int(text)) if text.isdigit() else None


def _section_path(sections: Mapping[int, dict[str, Any]], section_id: Any) -> tuple[str, ...]:
    chain: list[str] = []
    seen: set[int] = set()
    current = section_id
    while current is not None and int(current) in sections and int(current) not in seen:
        seen.add(int(current))
        node = sections[int(current)]
        chain.append(str(node.get("name", "")).strip())
        parent = node.get("parent_id")
        current = int(parent) if parent is not None else None
    return tuple(reversed(chain))


def _jira_keys(refs: str) -> tuple[str, ...]:
    keys = [part.strip() for part in (refs or "").split(",")]
    return tuple(key for key in keys if _JIRA_KEY.match(key))


def _html_lines(value: Any) -> list[str]:
    """Turn a TestRail free-text field back into plain lines.

    ``custom_steps`` and ``custom_preconds`` arrive as HTML fragments in
    practice — ``<p>…</p>`` per numbered step, ``&nbsp;`` for indentation —
    even though the API documents them as plain strings. Rendered unchanged
    they land in a Markdown table as literal tags with every step collapsed
    into one cell, so the decode happens here, once, for every caller.
    """
    text = str(value or "")
    if not text:
        return []
    if "<" in text:
        text = _BLOCK_END.sub("\n", text)
        text = _TAG.sub("", text)
    text = _html.unescape(text).replace("\xa0", " ")
    return [line.strip() for line in text.splitlines() if line.strip()]


def _separated_steps(items: Any) -> tuple[tuple[str, str], ...]:
    """The structured ``custom_steps_separated`` shape, when a suite uses it.

    Preferred over the free-text blob because the action/expected pairing is
    declared rather than inferred. Empty steps are dropped so they do not
    appear as blank table rows.
    """
    pairs: list[tuple[str, str]] = []
    for item in items or []:
        if not isinstance(item, dict):
            continue
        action = _STEP_NUMBER.sub("", " ".join(_html_lines(item.get("content"))))
        expected = " ".join(_html_lines(item.get("expected")))
        if action or expected:
            pairs.append((action, expected))
    return tuple(pairs)


def _steps(
    steps_text: str,
    expected_text: str,
    separated: Any = None,
) -> tuple[tuple[str, str], ...]:
    """TestRail step fields are free text; pair them line by line.

    This is lossy by construction — TestRail's structured steps are not
    guaranteed to be present on every instance, so we do the honest thing and
    pair what lines we have rather than pretending the pairing is exact.
    """
    structured = _separated_steps(separated)
    if structured:
        return structured
    actions = [_STEP_NUMBER.sub("", line) for line in _html_lines(steps_text)]
    # The Expected column is one cell per row, so its hand-numbering is noise too.
    expectations = [_STEP_NUMBER.sub("", line) for line in _html_lines(expected_text)]
    count = max(len(actions), len(expectations))
    return tuple(
        (
            actions[i] if i < len(actions) else "",
            expectations[i] if i < len(expectations) else "",
        )
        for i in range(count)
    )


def load_snapshot(
    path: str | Path,
    *,
    automation_options: Mapping[str, str] | None = None,
) -> Snapshot:
    """Load a snapshot file.

    ``automation_options`` maps ``custom_automation_type`` option ids to labels
    (see ``_meta/testrail-map.yaml``). The mapping is per project — the option
    sets differ between TestRail projects, so passing another project's map is
    how you get labelled garbage.
    """
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    source = data.get("source") or {}
    sections = {int(s["id"]): s for s in (data.get("sections") or [])}

    cases: list[TestRailCase] = []
    for raw in data.get("cases") or []:
        raw_type = str(raw.get("custom_automation_type", "") or "")
        if automation_options and raw_type in automation_options:
            raw_type = automation_options[raw_type]
        cases.append(
            TestRailCase(
                tr_id=f"C{raw['id']}",
                title=str(raw.get("title", "")).strip(),
                preconditions="\n".join(_html_lines(raw.get("custom_preconds"))),
                steps=_steps(
                    raw.get("custom_steps", ""),
                    raw.get("custom_expected", ""),
                    raw.get("custom_steps_separated"),
                ),
                section_path=_section_path(sections, raw.get("section_id")),
                automation_type=raw_type,
                automatable=_flag(raw.get("custom_automatable")),
                automated=_flag(raw.get("custom_automated")),
                priority_id=raw.get("priority_id"),
                jira_keys=_jira_keys(raw.get("refs", "")),
                updated_on=_iso_date(raw.get("updated_on")),
            )
        )

    return Snapshot(
        host=str(source.get("host", "")),
        project_id=source.get("project_id"),
        suite_id=source.get("suite_id"),
        captured_at=str(source.get("captured_at", "")),
        cases=tuple(cases),
    )
