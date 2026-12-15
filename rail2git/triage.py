"""Apply a declared triage policy to reconcile's coverage-gap cases.

Reconcile answers "which cases have no test behind them". That is a fact, not a
decision — 2,164 of them in suite 929, which is far too many to judge one at a
time. Triage turns the fact into a handful of rules that a human signs off, and
applies them deterministically.

The policy lives in ``_meta/triage.yaml``, not here, because it is a judgement
about a particular suite and will be re-litigated for each product. Rules are
ordered and the first match wins, so a specific rule can sit above a broad one.

Actions are limited on purpose:

* ``deprecate`` — ``automation_status: deprecated`` plus the schema's required
  ``deprecated`` block. The case stays in the store as a record.
* ``tag`` — add a slug to ``tags``, changing nothing else. Used for cases that
  should stay in the backlog but cannot be acted on yet (no steps recorded).

Nothing here deletes a spec or invents a test.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable, Sequence

import yaml

from . import frontmatter as fm
from .model import TestRailCase

_ACTIONS = ("deprecate", "tag")
# Deprecated sorts after not_automatable_reason and before automation in
# render.KEY_ORDER; tags sort before test_layer. Anchoring there keeps the
# result stable under a later rewrite.
_BEFORE_DEPRECATED = {"automation", "traceability"}
_BEFORE_TAGS = {"test_layer", "automation_status"}


@dataclass(frozen=True)
class Rule:
    name: str
    when: dict
    action: str
    reason: str = ""
    tag: str = ""

    def matches(self, case: TestRailCase) -> bool:
        prefix = self.when.get("section_prefix")
        if prefix and tuple(case.section_path[: len(prefix)]) != tuple(prefix):
            return False
        steps = self.when.get("steps")
        if steps == "none" and case.steps:
            return False
        if steps == "any" and not case.steps:
            return False
        before = self.when.get("updated_before")
        if before and case.updated_on and case.updated_on >= str(before):
            return False
        return True


@dataclass
class TriagePlan:
    # (spec path, rule name, action, TestRail case id)
    changes: list[tuple[Path, str, str, str]] = field(default_factory=list)
    unmatched_specs: list[str] = field(default_factory=list)
    by_rule: dict[str, int] = field(default_factory=dict)

    @property
    def total(self) -> int:
        return len(self.changes)


def load_rules(path: str | Path) -> list[Rule]:
    data = yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}
    rules: list[Rule] = []
    for row in data.get("rules") or []:
        action = str(row.get("action") or "")
        if action not in _ACTIONS:
            raise ValueError(f"triage.yaml: rule {row.get('name')!r} has unknown action {action!r}")
        if action == "tag" and not row.get("tag"):
            raise ValueError(f"triage.yaml: rule {row.get('name')!r} tags nothing")
        if action == "deprecate" and not row.get("reason"):
            raise ValueError(f"triage.yaml: rule {row.get('name')!r} has no reason")
        rules.append(
            Rule(
                name=str(row["name"]),
                when=dict(row.get("when") or {}),
                action=action,
                reason=str(row.get("reason") or ""),
                tag=str(row.get("tag") or ""),
            )
        )
    return rules


def coverage_gap_ids(mapping_path: str | Path) -> list[str]:
    data = json.loads(Path(mapping_path).read_text(encoding="utf-8"))
    ids: list[str] = []
    for entry in data.get("coverage_gap") or []:
        ids.extend(str(tr_id) for tr_id in entry.get("tr_ids") or [])
    return ids


def _specs_by_case(specs_root: Path) -> dict[str, Path]:
    """Map TestRail case id -> the spec that claims it."""
    index: dict[str, Path] = {}
    for path in specs_root.rglob("TC-*.md"):
        try:
            frontmatter, _ = fm.split(path.read_text(encoding="utf-8"))
        except ValueError:
            continue
        block = yaml.safe_load(frontmatter) or {}
        for case_id in (block.get("traceability") or {}).get("covers") or []:
            index.setdefault(str(case_id), path)
    return index


def plan_triage(
    specs_root: str | Path,
    cases: Iterable[TestRailCase],
    gap_ids: Sequence[str],
    rules: Sequence[Rule],
) -> TriagePlan:
    root = Path(specs_root)
    by_case = {case.tr_id: case for case in cases}
    specs = _specs_by_case(root)
    plan = TriagePlan()

    for case_id in gap_ids:
        case = by_case.get(case_id)
        if case is None:
            continue
        path = specs.get(case_id)
        if path is None:
            plan.unmatched_specs.append(case_id)
            continue
        rule = next((r for r in rules if r.matches(case)), None)
        if rule is None:
            continue
        plan.changes.append((path, rule.name, rule.action, case_id))
        plan.by_rule[rule.name] = plan.by_rule.get(rule.name, 0) + 1
    return plan


def rewrite(
    text: str,
    *,
    action: str,
    reason: str = "",
    since: str = "",
    tag: str = "",
) -> str:
    frontmatter, body = fm.split(text)
    if action == "deprecate":
        frontmatter = fm.set_scalar(frontmatter, "automation_status", "deprecated")
        # Quoted on purpose: an unquoted 2026-11-26 is a YAML date, and the
        # schema wants a string in date format.
        block = ["deprecated:", f"  reason: {fm.quote(reason)}", f"  since: '{since}'"]
        replaced = fm.replace_block(frontmatter, "deprecated", block)
        frontmatter = (
            replaced
            if replaced is not None
            else fm.insert_block(frontmatter, _BEFORE_DEPRECATED, block)
        )
    elif action == "tag":
        frontmatter = fm.add_list_item(frontmatter, "tags", tag, _BEFORE_TAGS)
    else:  # pragma: no cover - load_rules rejects anything else
        raise ValueError(action)
    return fm.join(frontmatter, body)


def apply_triage(
    plan: TriagePlan,
    rules: Sequence[Rule],
    cases: Iterable[TestRailCase],
) -> int:
    by_name = {rule.name: rule for rule in rules}
    by_id = {case.tr_id: case for case in cases}
    written = 0
    for path, rule_name, action, case_id in plan.changes:
        rule = by_name[rule_name]
        case = by_id[case_id]
        text = path.read_text(encoding="utf-8")
        updated = rewrite(
            text,
            action=action,
            reason=rule.reason,
            since=case.updated_on,
            tag=rule.tag,
        )
        if updated != text:
            path.write_text(updated, encoding="utf-8")
            written += 1
    return written
