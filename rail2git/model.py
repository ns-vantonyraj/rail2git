"""The three records every other module speaks.

These are deliberately plain frozen dataclasses: reconcile, render and the CI
loop all pass them around, and none of them should carry framework-specific
state. If a field is needed by two components, it belongs here; if it is needed
by one, it does not.
"""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class TestRailCase:
    """One legacy case, normalised from a TestRail snapshot."""

    tr_id: str  # "C51000001"
    title: str
    objective: str = ""
    preconditions: str = ""
    # (action, expected) pairs; expected may be empty for the last step.
    steps: tuple[tuple[str, str], ...] = ()
    section_path: tuple[str, ...] = ()
    automation_type: str = ""  # pylark | jsLark | Pytest | Not Defined | ""
    # The legacy two-dropdown automation model (0=No, 1=Yes, None=unset).
    # Recorded rather than acted on: a flag says when a test last pushed a
    # result, not what the code does now. Reconcile decides, not import.
    automatable: bool | None = None
    automated: bool | None = None
    priority_id: int | None = None
    jira_keys: tuple[str, ...] = ()
    updated_on: str = ""  # ISO date, for the staleness rule


@dataclass(frozen=True)
class AutomatedTest:
    """One test found in the monorepo by the indexer."""

    path: str  # repo-relative
    name: str  # suite path joined: "Suite::case name"
    language: str  # python | typescript
    framework: str  # pytest | playwright | jest | cypress
    fingerprint: str = ""  # sha256:… of the normalised body, for rename relocation
    http_calls: tuple[tuple[str, str], ...] = ()  # (method, path-template)
    selectors: tuple[str, ...] = ()
    owner: str = ""  # from CODEOWNERS
    repo: str = ""  # indexed root's name; only meaningful when several were indexed
    line: int = 0
    # Legacy TestRail case ids this test binds, from an in-test annotation.
    # The binding lives in the code, not in the spec — see spec §5.
    case_ids: tuple[str, ...] = ()


@dataclass(frozen=True)
class Mapping:
    """The join between a legacy case and the spec/test that now carries it."""

    tr_ids: tuple[str, ...]
    spec_id: str | None
    automated_tests: tuple[AutomatedTest, ...] = ()
    # 1:1 | N:1 | 1:N | unmapped | stale
    kind: str = "unmapped"
    confidence: float = 0.0
    rationale: str = ""
    signals: dict[str, object] = field(default_factory=dict)
