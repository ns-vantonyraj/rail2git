"""Find specs that share a title within a section, and say which need what.

TestRail lets two cases in one section carry the same title. Sometimes that is a
genuine duplicate, sometimes it is two different tests nobody named carefully,
and sometimes it is a placeholder with nothing in it. A title match alone
cannot tell those apart — so this groups them and compares the *content*, then
proposes a verdict:

* ``merge``     every member has the same non-empty steps: one test recorded
                twice, or two branches of the same check.
* ``no-content`` every member has no steps: nothing to compare, nothing to
                automate; distinct-or-stale is an owner's call.
* ``distinct``  the steps differ: these are different tests that need
                disambiguating titles, not merging.

Report only. Nothing here edits a spec — merging two tests is a judgement, and
this file exists to make that judgement cheap.
"""

from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable, Sequence

from . import frontmatter as fm
from .model import TestRailCase

_TC_ID = re.compile(r"^TC-(\d+)(?:-|$)")

VERDICTS = ("merge", "distinct", "no-content")


@dataclass(frozen=True)
class Member:
    case: TestRailCase
    spec_id: str = ""
    status: str = ""
    steps: tuple[str, ...] = ()

    @property
    def label(self) -> str:
        return self.case.tr_id + (f" ({self.spec_id})" if self.spec_id else "")


@dataclass
class Group:
    section: tuple[str, ...]
    title: str
    members: list[Member] = field(default_factory=list)
    verdict: str = "distinct"

    @property
    def section_label(self) -> str:
        return " > ".join(self.section) if self.section else "(no section)"


def _steps(case: TestRailCase) -> tuple[str, ...]:
    """Normalised action text — whitespace and case should not create a diff."""
    return tuple(" ".join(action.split()).lower() for action, _ in case.steps if action.strip())


def _spec_index(specs_root: Path) -> dict[str, tuple[str, str]]:
    """case id -> (TC id, automation_status), read from the spec that claims it."""
    index: dict[str, tuple[str, str]] = {}
    for path in specs_root.rglob("TC-*.md"):
        match = _TC_ID.match(path.name)
        spec_id = f"TC-{match.group(1)}" if match else ""
        try:
            frontmatter, _ = fm.split(path.read_text(encoding="utf-8"))
        except ValueError:
            continue
        status = fm.get(frontmatter, "automation_status")
        block = _covers(frontmatter)
        for case_id in block:
            index.setdefault(case_id, (spec_id, status))
    return index


def _covers(frontmatter: str) -> list[str]:
    """Minimal read of traceability.covers without a full YAML parse."""
    import yaml

    try:
        block = yaml.safe_load(frontmatter) or {}
    except yaml.YAMLError:
        return []
    return [str(c) for c in (block.get("traceability") or {}).get("covers") or []]


def find_groups(cases: Iterable[TestRailCase], specs_root: str | Path) -> list[Group]:
    specs = _spec_index(Path(specs_root))
    buckets: dict[tuple[tuple[str, ...], str], list[Member]] = defaultdict(list)
    for case in cases:
        title = case.title.strip()
        if not title:
            continue
        spec_id, status = specs.get(case.tr_id, ("", ""))
        buckets[(case.section_path, title)].append(
            Member(case=case, spec_id=spec_id, status=status, steps=_steps(case))
        )

    groups: list[Group] = []
    for (section, title), members in buckets.items():
        if len(members) < 2:
            continue
        groups.append(Group(section=section, title=title, members=members, verdict=_verdict(members)))
    groups.sort(key=lambda g: (VERDICTS.index(g.verdict), -len(g.members), g.section_label, g.title))
    return groups


def _verdict(members: Sequence[Member]) -> str:
    signatures = {m.steps for m in members}
    if signatures == {()}:
        return "no-content"
    if len(signatures) == 1:
        return "merge"
    return "distinct"


def summarise(groups: Sequence[Group]) -> dict[str, int]:
    counts = {verdict: 0 for verdict in VERDICTS}
    for group in groups:
        counts[group.verdict] += 1
    return counts


def to_markdown(groups: Sequence[Group], *, source: str = "") -> str:
    counts = summarise(groups)
    cases = sum(len(g.members) for g in groups)
    lines = [
        "# Duplicate titles within a section",
        "",
        f"{len(groups)} groups covering {cases} cases" + (f" — {source}" if source else ""),
        "",
        "| verdict | groups | what it means |",
        "|---|---:|---|",
        f"| merge | {counts['merge']} | identical step text — one test recorded twice, or two branches of it |",
        f"| distinct | {counts['distinct']} | the steps differ — different tests sharing a careless title |",
        f"| no-content | {counts['no-content']} | no steps recorded — nothing to compare |",
        "",
        "Report only. Nothing here has been merged, renamed, or deprecated.",
    ]

    for verdict, blurb in (
        ("merge", "Identical steps. Confirm one is redundant, then deprecate it with `superseded_by`."),
        ("distinct", "Different steps. Give these distinct titles so `covers` stops looking ambiguous."),
        ("no-content", "No steps anywhere in the group. Decide whether each is stale or merely undocumented."),
    ):
        selected = [g for g in groups if g.verdict == verdict]
        if not selected:
            continue
        lines += ["", f"## {verdict} — {len(selected)} group(s)", "", blurb, ""]
        lines += ["| # | section | title | members |", "|---:|---|---|---|"]
        for index, group in enumerate(selected, 1):
            members = "<br>".join(
                f"{m.label}{' · ' + m.status if m.status else ''}" for m in group.members
            )
            title = group.title.replace("|", "\\|")
            lines.append(f"| {index} | {group.section_label} | {title} | {members} |")
    return "\n".join(lines) + "\n"


def write_report(groups: Sequence[Group], destination: str | Path, *, source: str = "") -> Path:
    path = Path(destination)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(to_markdown(groups, source=source), encoding="utf-8")
    return path
