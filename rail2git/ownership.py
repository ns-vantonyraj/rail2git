"""Apply ``_meta/owners.yaml`` to a spec tree.

Ownership is decided once, per family of sections, and applied here. Two rules
shape the implementation:

* **Surgical rewrite.** Only the ``owner:`` (and optionally ``component:``)
  line changes. A YAML round-trip would reformat 2,900 hand-reviewable files
  and turn a reassignment into two thousand whole-file diffs.
* **Refuse to guess.** A family still marked ``TBD`` is an error, not a
  default. Writing "TBD" into a spec would look like accountability and be its
  absence.

The section path a family is keyed on comes from the spec body's
``Source section:`` line, which every imported spec carries. Matching on
``feature:`` would be ambiguous — two branches can end in a section of the same
name, which is exactly why ``importer.feature_folders`` qualifies those.
"""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable, Sequence

import yaml

from .spec import _FRONTMATTER

# The line reads "Migrated from TestRail C123. Source section: A > B > C.", so
# this is anchored to the end of the line, not its start.
_SECTION = re.compile(r"Source section:\s*(?P<path>.+?)\.?\s*$", re.MULTILINE)
_OWNER_LINE = re.compile(r"^owner:[ \t]*.*$", re.MULTILINE)
_COMPONENT_LINE = re.compile(r"^component:[ \t]*.*$", re.MULTILINE)
_VALUE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")

_UNASSIGNED = "TBD"


@dataclass(frozen=True)
class Family:
    key: str
    section_prefix: tuple[str, ...]
    component: str
    owner: str
    cases: int = 0

    @property
    def assigned(self) -> bool:
        return bool(self.owner) and self.owner.strip().upper() != _UNASSIGNED


@dataclass
class OwnershipPlan:
    updates: list[tuple[Path, str, str, str]] = field(default_factory=list)
    unmapped: list[Path] = field(default_factory=list)
    unassigned: list[str] = field(default_factory=list)
    unchanged: int = 0
    by_family: Counter = field(default_factory=Counter)
    by_owner: Counter = field(default_factory=Counter)

    @property
    def total(self) -> int:
        return len(self.updates) + self.unchanged + len(self.unmapped)


def load_families(path: str | Path) -> list[Family]:
    data = yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}
    families: list[Family] = []
    for row in data.get("families") or []:
        prefix = tuple(row.get("section_prefix") or ())
        if not prefix:
            raise ValueError(f"owners.yaml: family {row.get('key')!r} has no section_prefix")
        families.append(
            Family(
                key=str(row["key"]),
                section_prefix=prefix,
                component=str(row.get("component") or ""),
                owner=str(row.get("owner") or ""),
                cases=int(row.get("cases") or 0),
            )
        )
    if not families:
        raise ValueError(f"{path}: no families declared")
    return families


def family_for(section_path: Sequence[str], families: Sequence[Family]) -> Family | None:
    """First match wins, so families are ordered most-specific first."""
    for family in families:
        prefix = family.section_prefix
        if tuple(section_path[: len(prefix)]) == prefix:
            return family
    return None


def section_path(body: str) -> tuple[str, ...]:
    match = _SECTION.search(body)
    if not match:
        return ()
    raw = match.group("path").strip().rstrip(".")
    return tuple(part.strip() for part in raw.split(">") if part.strip())


def _quote(value: str) -> str:
    return value if _VALUE.match(value) else "'" + value.replace("'", "''") + "'"


def _set_scalar(frontmatter: str, pattern: re.Pattern[str], key: str, value: str) -> str:
    rendered = f"{key}: {_quote(value)}"
    if pattern.search(frontmatter):
        return pattern.sub(lambda _m: rendered, frontmatter, count=1)
    return f"{frontmatter}\n{rendered}"


def rewrite_document(text: str, *, owner: str, component: str | None = None) -> str:
    """Change the ownership fields in place; every other byte is preserved."""
    match = _FRONTMATTER.match(text)
    if not match:
        raise ValueError("document does not start with a '---' frontmatter block")
    frontmatter, body = match.group(1), match.group(2)
    frontmatter = _set_scalar(frontmatter, _OWNER_LINE, "owner", owner)
    if component:
        frontmatter = _set_scalar(frontmatter, _COMPONENT_LINE, "component", component)
    return f"---\n{frontmatter}\n---\n{body}"


def plan_ownership(
    specs_root: str | Path,
    families: Sequence[Family],
    *,
    include_components: bool = False,
) -> OwnershipPlan:
    plan = OwnershipPlan()
    seen_unassigned: set[str] = set()
    for path in sorted(Path(specs_root).rglob("TC-*.md")):
        text = path.read_text(encoding="utf-8")
        match = _FRONTMATTER.match(text)
        if not match:
            plan.unmapped.append(path)
            continue
        frontmatter, body = match.group(1), match.group(2)
        family = family_for(section_path(body), families)
        if family is None:
            plan.unmapped.append(path)
            continue
        if not family.assigned:
            if family.key not in seen_unassigned:
                seen_unassigned.add(family.key)
                plan.unassigned.append(family.key)
            continue
        plan.by_family[family.key] += 1
        plan.by_owner[family.owner] += 1
        current_owner = _current(frontmatter, _OWNER_LINE)
        current_component = _current(frontmatter, _COMPONENT_LINE)
        component_changes = include_components and current_component != family.component
        if current_owner == family.owner and not component_changes:
            plan.unchanged += 1
        else:
            plan.updates.append((path, family.key, current_owner, family.owner))
    return plan


def _current(frontmatter: str, pattern: re.Pattern[str]) -> str:
    match = pattern.search(frontmatter)
    if not match:
        return ""
    return match.group(0).split(":", 1)[1].strip().strip("'\"")


def apply_ownership(
    plan: OwnershipPlan,
    families: Sequence[Family],
    *,
    include_components: bool = False,
) -> int:
    by_key = {family.key: family for family in families}
    written = 0
    for path, key, _old, _new in plan.updates:
        family = by_key[key]
        text = path.read_text(encoding="utf-8")
        path.write_text(
            rewrite_document(
                text,
                owner=family.owner,
                component=family.component if include_components else None,
            ),
            encoding="utf-8",
        )
        written += 1
    return written
