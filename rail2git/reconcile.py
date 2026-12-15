"""Reconcile TestRail cases against the code index.

Deterministic only — no embeddings, no LLM. This pass settles what can be settled
from what the code actually declares, and *names precisely* what it cannot. The
suggestion list is a review aid: it is never applied, never counted as coverage,
and always outranked by a real binding.

The bucket names are the ones ``sample_repo/testrail_sync/reconcile.py`` already
earned; keeping them means the two tools can be compared line by line.
"""

from __future__ import annotations

import json
import re
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable, Sequence

from .indexer import CodeBinding, IndexResult
from .model import AutomatedTest, Mapping, TestRailCase
from .snapshot import Snapshot

_TOKEN = re.compile(r"[a-z0-9]+")

# Words that carry no discriminating power in a test title. Deliberately short:
# an aggressive stoplist turns distinct titles into false matches.
_STOPWORDS = {
    "the", "and", "for", "with", "that", "this", "from", "when", "then", "than",
    "not", "are", "was", "were", "has", "have", "had", "can", "cannot", "should",
    "must", "will", "would", "does", "did", "into", "out", "its", "his", "her",
    "test", "tests", "verify", "verifies", "check", "checks", "given", "same",
}


def tokens(text: str) -> set[str]:
    return {
        word
        for word in _TOKEN.findall(text.lower())
        if len(word) > 2 and word not in _STOPWORDS
    }


@dataclass(frozen=True)
class Suggestion:
    """A title-similarity guess. Never authoritative, never auto-applied."""

    case_id: str
    test: AutomatedTest
    score: float
    shared: tuple[str, ...]


@dataclass
class ReconcileReport:
    suite_label: str = ""
    cases: int = 0
    tests: int = 0
    matched: list[Mapping] = field(default_factory=list)
    flag_updates: list[Mapping] = field(default_factory=list)
    coverage_gap: list[Mapping] = field(default_factory=list)
    coverage_manual: list[Mapping] = field(default_factory=list)
    reverse_orphans: list[Mapping] = field(default_factory=list)
    duplicates: list[Mapping] = field(default_factory=list)
    orphan_ids: list[CodeBinding] = field(default_factory=list)
    suggestions: list[Suggestion] = field(default_factory=list)

    def buckets(self) -> dict[str, int]:
        return {
            "matched": len(self.matched),
            "flag_updates": len(self.flag_updates),
            "coverage_gap": len(self.coverage_gap),
            "coverage_manual": len(self.coverage_manual),
            "reverse_orphans": len(self.reverse_orphans),
            "duplicates": len(self.duplicates),
            "orphan_ids": len(self.orphan_ids),
            "suggestions": len(self.suggestions),
        }

    def summary(self) -> dict:
        return {
            "suite": self.suite_label,
            "cases": self.cases,
            "tests": self.tests,
            **self.buckets(),
        }

    def to_json(self) -> dict:
        def mapping(entry: Mapping) -> dict:
            return {
                "tr_ids": list(entry.tr_ids),
                "spec_id": entry.spec_id,
                "kind": entry.kind,
                "confidence": entry.confidence,
                "rationale": entry.rationale,
                "tests": [f"{t.path}::{t.name}" for t in entry.automated_tests],
                # Aligned with "tests"; bind uses it to qualify refs when the
                # import covers more than one repository.
                "test_repos": [t.repo for t in entry.automated_tests],
            }

        bound = [*self.matched, *self.flag_updates, *self.duplicates]
        repos = sorted({t.repo for e in bound for t in e.automated_tests if t.repo})

        return {
            "summary": self.summary(),
            "repos": repos,
            "matched": [mapping(m) for m in self.matched],
            "flag_updates": [mapping(m) for m in self.flag_updates],
            "coverage_gap": [mapping(m) for m in self.coverage_gap],
            "coverage_manual": [mapping(m) for m in self.coverage_manual],
            "reverse_orphans": [mapping(m) for m in self.reverse_orphans],
            "duplicates": [mapping(m) for m in self.duplicates],
            "orphan_ids": [b.to_json() for b in self.orphan_ids],
            "suggestions": [
                {
                    "case_id": s.case_id,
                    "test": f"{s.test.path}::{s.test.name}",
                    "score": s.score,
                    "shared": list(s.shared),
                }
                for s in self.suggestions
            ],
        }

    def to_markdown(self, limit: int = 20) -> str:
        summary = self.summary()
        lines = [
            "# Reconcile report",
            "",
            f"Suite: {summary['suite'] or '?'}  ·  cases: {summary['cases']}  ·  "
            f"tests indexed: {summary['tests']}",
            "",
            "| bucket | count | meaning |",
            "|---|---:|---|",
            f"| matched | {len(self.matched)} | bound to code and flagged automated |",
            f"| flag_updates | {len(self.flag_updates)} | bound to code, TestRail flags say otherwise |",
            f"| coverage_gap | {len(self.coverage_gap)} | automatable, nothing binds it |",
            f"| coverage_manual | {len(self.coverage_manual)} | not automatable, nothing binds it |",
            f"| reverse_orphans | {len(self.reverse_orphans)} | flagged automated, nothing binds it |",
            f"| duplicates | {len(self.duplicates)} | one case bound by more than one test |",
            f"| orphan_ids | {len(self.orphan_ids)} | code binds a case TestRail does not know |",
            f"| suggestions | {len(self.suggestions)} | title similarity only — review, never applied |",
            "",
        ]

        if self.duplicates:
            lines += ["## Duplicates", "", "| case | tests |", "|---|---|"]
            for entry in self.duplicates[:limit]:
                tests = "<br>".join(f"`{t.path}::{t.name}`" for t in entry.automated_tests)
                lines.append(f"| {', '.join(entry.tr_ids)} | {tests} |")
            lines.append("")

        if self.reverse_orphans:
            lines += ["## Reverse orphans (flagged automated, no binding)", ""]
            for entry in self.reverse_orphans[:limit]:
                lines.append(f"- {', '.join(entry.tr_ids)}")
            if len(self.reverse_orphans) > limit:
                lines.append(f"- … and {len(self.reverse_orphans) - limit} more")
            lines.append("")

        if self.suggestions:
            lines += ["## Suggested bindings (title similarity — review only)", ""]
            lines += ["| case | test | score | shared tokens |", "|---|---|---:|---|"]
            for s in self.suggestions[:limit]:
                lines.append(
                    f"| {s.case_id} | `{s.test.path}::{s.test.name}` | {s.score:.2f} | "
                    f"{', '.join(s.shared)} |"
                )
            lines.append("")

        if self.orphan_ids:
            lines += ["## Orphan case ids", ""]
            for binding in self.orphan_ids[:limit]:
                lines.append(f"- {binding.case_id} at `{binding.path}:{binding.line}` ({binding.source})")
            lines.append("")

        return "\n".join(lines).rstrip() + "\n"


def _mapping(case: TestRailCase, tests: Sequence[AutomatedTest], note: str, kind: str) -> Mapping:
    return Mapping(
        tr_ids=(case.tr_id,),
        spec_id=None,
        automated_tests=tuple(tests),
        kind=kind,
        confidence=1.0 if tests else 0.0,
        rationale=note,
    )


def _flags(case: TestRailCase) -> str:
    def show(value: bool | None) -> str:
        return {True: "1", False: "0", None: "unset"}[value]  # type: ignore[index]

    return f"automatable={show(case.automatable)}, automated={show(case.automated)}"


def _suggest(
    cases: Sequence[TestRailCase],
    tests: Sequence[AutomatedTest],
    *,
    threshold: float,
    limit: int,
) -> list[Suggestion]:
    """Token-overlap suggestions, inverted-indexed so this stays linear-ish.

    A naive all-pairs comparison is 9,000 x 5,000 set intersections; the inverted
    index touches only tests that share a token with the case.
    """
    prepared = [(test, tokens(test.name.split("::")[-1])) for test in tests]
    by_token: dict[str, list[int]] = defaultdict(list)
    for position, (_, words) in enumerate(prepared):
        for word in words:
            by_token[word].append(position)

    found: list[Suggestion] = []
    for case in cases:
        wanted = tokens(case.title)
        if not wanted:
            continue
        candidates: set[int] = set()
        for word in wanted:
            candidates.update(by_token.get(word, ()))
        best: tuple[AutomatedTest, float, set[str]] | None = None
        for position in candidates:
            test, words = prepared[position]
            shared = wanted & words
            if not shared:
                continue
            score = len(shared) / len(wanted)
            if score >= threshold and (best is None or score > best[1]):
                best = (test, score, shared)
        if best is not None:
            found.append(
                Suggestion(
                    case_id=case.tr_id,
                    test=best[0],
                    score=round(best[1], 3),
                    shared=tuple(sorted(best[2])),
                )
            )

    found.sort(key=lambda s: -s.score)
    return found[:limit]


def reconcile(
    snapshot: Snapshot,
    index: IndexResult,
    *,
    suggest_threshold: float = 0.6,
    max_suggestions: int = 200,
) -> ReconcileReport:
    by_case = index.by_case()
    known_case_ids = set(by_case)

    label = f"project {snapshot.project_id} / suite {snapshot.suite_id}"
    report = ReconcileReport(suite_label=label, cases=len(snapshot), tests=len(index.tests))

    unbound: list[TestRailCase] = []

    for case in snapshot.cases:
        bound_tests = by_case.get(case.tr_id, [])
        if bound_tests:
            kind = "1:1" if len(bound_tests) == 1 else "1:N"
            healthy = case.automatable is True and case.automated is True
            if healthy:
                report.matched.append(
                    _mapping(case, bound_tests, f"bound by {len(bound_tests)} test(s); {_flags(case)}", kind)
                )
            else:
                report.flag_updates.append(
                    _mapping(
                        case,
                        bound_tests,
                        f"bound by {len(bound_tests)} test(s) but flags read {_flags(case)}; "
                        f"propose automatable=1, automated=1",
                        kind,
                    )
                )
            if len(bound_tests) > 1:
                report.duplicates.append(
                    _mapping(case, bound_tests, f"bound by {len(bound_tests)} tests", kind)
                )
            continue

        unbound.append(case)
        if case.automated is True:
            report.reverse_orphans.append(
                _mapping(case, (), f"flagged automated ({_flags(case)}) but no code binding", "unmapped")
            )
        elif case.automatable is True:
            report.coverage_gap.append(
                _mapping(case, (), f"automatable but no code binding ({_flags(case)})", "unmapped")
            )
        else:
            report.coverage_manual.append(
                _mapping(case, (), f"no code binding, not marked automatable ({_flags(case)})", "unmapped")
            )

    snapshot_ids = {case.tr_id for case in snapshot.cases}
    report.orphan_ids = [b for b in index.bindings if b.strong and b.case_id not in snapshot_ids]

    # Suggestions are only ever made for cases nothing binds — proposing an
    # alternative binding for an already-bound case invites people to "fix" a
    # correct mapping.
    report.suggestions = _suggest(
        unbound,
        index.tests,
        threshold=suggest_threshold,
        limit=max_suggestions,
    )
    return report


def write_report(report: ReconcileReport, directory: str | Path) -> tuple[Path, Path]:
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    markdown = directory / "reconcile-report.md"
    mapping = directory / "mapping.json"
    markdown.write_text(report.to_markdown(), encoding="utf-8")
    mapping.write_text(json.dumps(report.to_json(), indent=2) + "\n", encoding="utf-8")
    return markdown, mapping
