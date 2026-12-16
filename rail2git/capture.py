"""Turn raw TestRail API output into the normalised snapshot.

Deliberately dumb: it packs and labels, and decides nothing. No automation
status, no product mapping, no spec writes — all of that is ``import``'s job.
Keeping it this way has one payoff that matters more than elegance: the snapshot
becomes an audit artifact. "What did TestRail say on 2026-12-14" stays answerable
after the system is gone, because the cases pass through byte-for-byte.

Inputs are raw TestRail API v2 payloads. ``rail2git capture`` fetches them
itself (see ``testrail.py``); the file path remains for replays and for suites
captured with another tool, and accepts either shape:

* a bare JSON array of cases
* a mapping such as ``{"sections": [...]}`` or ``{"cases": [...]}``

Both are accepted, because a hand-saved file and an API response differ.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Sequence

_VALID_FLAGS = (0, 1, None, "", "0", "1")


@dataclass
class CaptureReport:
    cases: int = 0
    sections: int = 0
    warnings: list[str] = field(default_factory=list)

    def summary(self) -> dict:
        return {"cases": self.cases, "sections": self.sections, "warnings": len(self.warnings)}


def _as_list(payload: Any, key: str, label: str) -> list[dict]:
    if isinstance(payload, list):
        return payload
    if isinstance(payload, dict) and isinstance(payload.get(key), list):
        return payload[key]
    raise ValueError(f"{label}: expected a list or a mapping containing {key!r}")


def load_cases(path: str | Path) -> list[dict]:
    return _as_list(json.loads(Path(path).read_text(encoding="utf-8")), "cases", str(path))


def load_sections(path: str | Path) -> list[dict]:
    return _as_list(json.loads(Path(path).read_text(encoding="utf-8")), "sections", str(path))


def _flag_ok(value: Any) -> bool:
    return value in _VALID_FLAGS


def build(
    cases: Sequence[dict],
    sections: Sequence[dict],
    *,
    project_id: int,
    suite_id: int,
    host: str = "",
    captured_at: str | None = None,
    extra_sections: Iterable[dict] = (),
) -> tuple[dict, CaptureReport]:
    """Assemble the envelope and report anything the loader would trip over."""
    report = CaptureReport()

    section_map: dict[int, dict] = {}
    for section in [*sections, *extra_sections]:
        raw_id = section.get("id")
        if raw_id is None:
            report.warnings.append("section with no id — skipped")
            continue
        if not str(section.get("name", "")).strip():
            report.warnings.append(f"section {raw_id} has no name")
        section_map[int(raw_id)] = section

    seen_ids: dict[int, int] = {}
    seen_titles: dict[tuple[Any, str], int] = {}
    clean_cases: list[dict] = []

    for case in cases:
        raw_id = case.get("id")
        if raw_id is None:
            report.warnings.append("case with no id — skipped")
            continue
        case_id = int(raw_id)

        seen_ids[case_id] = seen_ids.get(case_id, 0) + 1
        if seen_ids[case_id] > 1:
            report.warnings.append(f"duplicate case id {case_id}")

        if not str(case.get("title", "")).strip():
            report.warnings.append(f"case {case_id} has no title")

        section_id = case.get("section_id")
        if section_id is not None and int(section_id) not in section_map:
            # get_sections omits newly created sections; fetch them with
            # get_section/<id> and pass the result via extra_sections.
            report.warnings.append(
                f"case {case_id}: section {section_id} is not in the sections file"
            )

        title_key = (section_id, str(case.get("title", "")).strip().lower())
        if title_key[1]:
            seen_titles[title_key] = seen_titles.get(title_key, 0) + 1
            if seen_titles[title_key] > 1:
                report.warnings.append(
                    f"duplicate title in section {section_id}: {case.get('title')!r}"
                )

        for field_name in ("custom_automatable", "custom_automated"):
            if not _flag_ok(case.get(field_name)):
                report.warnings.append(
                    f"case {case_id}: {field_name}={case.get(field_name)!r} is not 0/1"
                )

        if case.get("custom_automation_type") in (None, ""):
            report.warnings.append(f"case {case_id}: automation type is unset")

        clean_cases.append(case)

    envelope = {
        "source": {
            "host": host,
            "project_id": int(project_id),
            "suite_id": int(suite_id),
            "captured_at": captured_at
            or datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        },
        "sections": [section_map[key] for key in sorted(section_map)],
        "cases": sorted(clean_cases, key=lambda c: int(c["id"])),
    }
    report.cases = len(clean_cases)
    report.sections = len(section_map)
    return envelope, report


def write_snapshot(envelope: dict, destination: str | Path) -> Path:
    """Write deterministically, so two captures of the same suite diff cleanly."""
    destination = Path(destination)
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_text(
        json.dumps(envelope, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    return destination
