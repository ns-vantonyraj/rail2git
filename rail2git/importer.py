"""Snapshot -> spec documents.

Import is mechanical by design: it renders what TestRail says and nothing more.
It does not guess whether a case is automated in code, does not merge anything,
and does not decide automation_status beyond the one signal that is unambiguous
(``custom_automated == 1``). Reconciliation is M2's job and needs the code
index; conflating the two is how a migration ends up with specs nobody trusts.

Two invariants:

* **Validate before write.** A rendered document is validated in memory; if any
  document is invalid nothing is written at all.
* **Idempotent.** A case whose TestRail id already appears in some spec's
  ``traceability.covers`` is skipped, so re-running is safe.
"""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Sequence

from . import render
from .ids import ProductRange, allocate, used_ids
from .indexer import IndexResult
from .model import AutomatedTest, TestRailCase
from .snapshot import Snapshot
from .spec import load_document, split_document, validate_text

_SLUG = re.compile(r"[^a-z0-9]+")

# A slug that ends on one of these reads as a truncation bug, even when the cut
# landed on a real word boundary.
_TRAILING_STOPWORDS = {
    "a", "an", "and", "are", "at", "by", "for", "from", "in", "is", "not",
    "of", "on", "or", "the", "to", "with", "without",
}

# TestRail's default priority scheme. Instances can reorder these; a project
# that has done so should override rather than live with a wrong mapping.
_PRIORITY = {1: "P0", 2: "P1", 3: "P2", 4: "P3"}

# No TestRail field carries the component, so imported specs say so plainly
# rather than inventing one from the section name.
_UNASSIGNED = "unassigned"

# No project we have seen carries a free-text reason alongside the "not
# automatable" dropdown, so the flag arrives without its justification. State
# that plainly rather than inventing one — the schema still requires a reason.
_NOT_AUTOMATABLE_REASON = (
    "TestRail marks this case not automatable (custom_automatable=0); "
    "the original reason was not recorded."
)

# TestRail project 17 has no test-layer field, so the layer is inferred from
# what the case says. Ordered: a case naming an HTTP verb is an api test even
# when it also mentions a page.
_API_HINT = re.compile(
    r"\b(?:GET|POST|PUT|PATCH|DELETE|HEAD|OPTIONS)\b|/api/|\bendpoint\b|\bcurl\b|https?://",
    re.IGNORECASE,
)
_UI_HINT = re.compile(
    r"\b(?:click|clicks|button|dropdown|menu|dashboard|filter|navigate|page|"
    r"widget|chart|upload|drag|select|toggle|modal)\b",
    re.IGNORECASE,
)


class ImportAborted(RuntimeError):
    """Rendered documents failed validation; nothing was written."""

    def __init__(self, errors: Sequence[str]) -> None:
        self.errors = list(errors)
        super().__init__(f"{len(self.errors)} rendered spec(s) failed validation")


def slugify(text: str, limit: int = 60) -> str:
    """Lowercase kebab, truncated at a word boundary.

    Cutting mid-phrase produces filenames like ``…-completes-within-the``, which
    reads as a mistake in every diff and every search result.
    """
    slug = _SLUG.sub("-", text.lower()).strip("-")
    if len(slug) > limit:
        slug = slug[:limit].rsplit("-", 1)[0].rstrip("-")
    words = slug.split("-")
    while words and words[-1] in _TRAILING_STOPWORDS:
        words.pop()
    return "-".join(words) or "spec"


_MIN_TITLE = 8  # the schema's title.minLength


def display_title(case: TestRailCase) -> str:
    """A title the schema will accept.

    TestRail has cases titled ``?`` with no steps at all (two in suite 929).
    Dropping them loses the record; inventing a title lies about the source.
    Naming the gap keeps the case and makes it obvious it needs an owner.
    """
    title = case.title.strip()
    if len(title) >= _MIN_TITLE:
        return title
    leaf = case.section_path[-1] if case.section_path else "unknown section"
    return f"Untitled case {case.tr_id} in {leaf}"


def automation_status(case: TestRailCase) -> str:
    """The only unambiguous mapping available without the code index.

    ``custom_automated == 1`` means TestRail believes a test pushed a result for
    this case. ``custom_automatable == 0`` is a *different* explicit decision:
    the case can never be automated, and collapsing it into manual-backlog would
    throw that decision away. Everything else is the honest default.
    """
    if case.automated:
        return "automated"
    if case.automatable is False:
        return "not-automatable"
    return "manual-backlog"


def not_automatable_reason(case: TestRailCase) -> str:
    if automation_status(case) != "not-automatable":
        return ""
    return _NOT_AUTOMATABLE_REASON


def infer_test_layer(case: TestRailCase) -> str:
    """Infer the layer from what the case actually says.

    A heuristic, and deliberately conservative: an HTTP call is api, UI wording
    is e2e, and a silent default is api because that is what most of project 17
    turns out to be.
    """
    text = " ".join([case.title, case.preconditions, *(action for action, _ in case.steps)])
    if _API_HINT.search(text):
        return "api"
    if _UI_HINT.search(text):
        return "e2e"
    return "api"


def feature_folders(cases: Sequence[TestRailCase]) -> dict[str, str]:
    """Leaf section per case, qualified by its parent when names repeat.

    Suite 929 nests up to eight levels, so the top-level section would put 94%
    of the suite in one folder. The leaf is the useful grain; when two branches
    end in the same leaf name, the parent is prepended so they stay apart.
    """
    leaves = Counter(case.section_path[-1] for case in cases if case.section_path)
    folders: dict[str, str] = {}
    for case in cases:
        if not case.section_path:
            folders[case.tr_id] = "General"
            continue
        leaf = case.section_path[-1]
        if leaves[leaf] > 1 and len(case.section_path) > 1:
            folders[case.tr_id] = f"{case.section_path[-2]} {leaf}"
        else:
            folders[case.tr_id] = leaf
    return folders


def priority(case: TestRailCase) -> str:
    return _PRIORITY.get(case.priority_id or 0, "P2")


def existing_covers(specs_root: str | Path) -> dict[str, Path]:
    """Map TestRail case id -> the spec that already claims it."""
    claims: dict[str, Path] = {}
    for path in Path(specs_root).rglob("TC-*.md"):
        try:
            frontmatter, _ = load_document(path)
        except Exception:
            continue
        traceability = frontmatter.get("traceability") or {}
        for case_id in traceability.get("covers") or []:
            claims.setdefault(str(case_id), path)
    return claims


@dataclass(frozen=True)
class PlannedSpec:
    case: TestRailCase
    tc_id: str
    path: Path  # relative to the spec root
    document: str
    root: str = ""  # which destination store, when an import has several


def test_refs(
    tests: Sequence[AutomatedTest],
    *,
    include_repo: bool = False,
) -> tuple[dict[str, str], ...]:
    """Render indexer records into the schema's ``automation.test_refs`` shape.

    ``repo`` is written only when the import covers more than one repository:
    a single-repo store would be paying for a disambiguation it never needs.
    """
    refs = []
    for test in tests:
        ref = {"path": test.path, "name": test.name}
        if include_repo and test.repo:
            ref["repo"] = test.repo
        refs.append(ref)
    return tuple(refs)


@dataclass
class ImportPlan:
    product: ProductRange
    create: list[PlannedSpec] = field(default_factory=list)
    skipped: list[tuple[str, str]] = field(default_factory=list)  # (tr_id, reason)
    # Cases TestRail flags as automated that no indexed repo binds. Imported as
    # manual-backlog, because a spec that says "automated" with no test behind it
    # is the exact lie this project exists to remove.
    flagged_but_unbound: list[str] = field(default_factory=list)

    @property
    def creates(self) -> int:
        return len(self.create)

    @property
    def skips(self) -> int:
        return len(self.skipped)


def plan_import(
    snapshot: Snapshot,
    *,
    specs_root: str | Path,
    product: ProductRange,
    feature_override: str | None = None,
    limit: int | None = None,
    index: IndexResult | None = None,
    specs_roots: dict[str, Path] | None = None,
    home: str = "",
    template: str | None = None,
) -> ImportPlan:
    """Plan one import.

    With ``index`` supplied, code decides automation status and the spec records
    the tests that bind it. Without it, import falls back to TestRail's own flags
    — which is only appropriate for a smoke import of a suite whose code you have
    not indexed yet.

    ``specs_roots`` maps destination name -> spec root, for the model where the
    specs live inside the automation repos. Each case then goes to the repo that
    owns most of its tests, and cases with no test go to ``home``. Without it,
    every spec lands under ``specs_root`` exactly as before.
    """
    roots = {name: Path(root) for name, root in (specs_roots or {"": Path(specs_root)}).items()}
    if "" in roots:
        home = home or ""
    else:
        home = home or next(iter(roots))
    if home not in roots:
        raise ValueError(f"home store {home!r} is not one of {sorted(roots)}")

    already: dict[str, Path] = {}
    used: set[int] = set()
    for root in roots.values():
        for case_id, spec_path in existing_covers(root).items():
            already.setdefault(case_id, spec_path)
        used |= used_ids(root)
    bound_by_case = index.by_case() if index is not None else {}

    pending: list[TestRailCase] = []
    plan = ImportPlan(product=product)
    for case in snapshot.cases:
        if case.tr_id in already:
            plan.skipped.append((case.tr_id, f"already imported in {already[case.tr_id]}"))
        else:
            pending.append(case)

    if limit is not None:
        pending = pending[:limit]

    numbers = allocate(product, used, len(pending))
    features = feature_folders(snapshot.cases)
    multi_repo = index is not None and len(index.repo_names) > 1
    for case, number in zip(pending, numbers):
        tc_id = f"TC-{number}"
        feature = feature_override or features.get(case.tr_id, "General")
        title = display_title(case)
        relative = (
            Path(slugify(product.slug))
            / slugify(feature)
            / f"{tc_id}-{slugify(title)}.md"
        )
        bound_tests = bound_by_case.get(case.tr_id, [])
        destination = _destination(bound_tests, home, roots) if specs_roots else home
        if index is not None:
            if bound_tests:
                status = "automated"
            else:
                status = "not-automatable" if case.automatable is False else "manual-backlog"
                if case.automated is True:
                    plan.flagged_but_unbound.append(case.tr_id)
        else:
            status = automation_status(case)

        document = render.render_spec(
            case,
            spec_id=tc_id,
            title=title,
            product=product.display_name,
            feature=feature,
            component=_UNASSIGNED,
            owner=product.owner,
            priority=priority(case),
            test_layer=infer_test_layer(case),
            automation_status=status,
            not_automatable_reason=not_automatable_reason(case),
            covers=(case.tr_id,),
            jira=[{"id": key, "type": "plan"} for key in case.jira_keys],
            test_refs=test_refs(bound_tests, include_repo=multi_repo),
            body_template=template,
        )
        plan.create.append(
            PlannedSpec(
                case=case,
                tc_id=tc_id,
                path=relative,
                document=document,
                root=destination,
            )
        )

    return plan


def _destination(
    tests: Sequence[AutomatedTest],
    home: str,
    roots: dict[str, Path],
) -> str:
    """The store a spec belongs to: wherever most of its tests live.

    Ties go to the alphabetically first repo so two runs over the same input
    cannot disagree, and a repo that has no store configured falls back home.
    """
    counts = Counter(test.repo for test in tests if test.repo and test.repo in roots)
    if not counts:
        return home
    top = max(counts.values())
    return sorted(name for name, count in counts.items() if count == top)[0]


def plan_refresh(
    snapshot: Snapshot,
    *,
    specs_root: str | Path,
) -> tuple[list[tuple[Path, str]], list[str]]:
    """Re-render the body of every already-imported spec from the snapshot.

    The body is derived; the frontmatter is not. Import, ownership and triage
    all edit the frontmatter afterwards, so a refresh must leave it untouched
    and rewrite only the Markdown. That makes it safe to re-run after any
    change to how a case renders — a fixed decoder, a new table column — without
    losing owner, component, tags or deprecation.
    """
    root = Path(specs_root)
    claims = existing_covers(root)
    updates: list[tuple[Path, str]] = []
    missing: list[str] = []
    for case in snapshot.cases:
        path = claims.get(case.tr_id)
        if path is None:
            missing.append(case.tr_id)
            continue
        text = path.read_text(encoding="utf-8")
        frontmatter, body = split_document(text)
        rendered = render.render_body(case)
        if body.strip() == rendered.strip():
            continue
        updates.append((path, f"---\n{frontmatter}\n---\n\n{rendered}"))
    return updates, missing


def apply_refresh(updates: Sequence[tuple[Path, str]]) -> int:
    for path, text in updates:
        path.write_text(text, encoding="utf-8")
    return len(updates)


def apply_import(
    plan: ImportPlan,
    *,
    specs_root: str | Path,
    schema: dict[str, Any],
    specs_roots: dict[str, Path] | None = None,
    required: Sequence[str] | None = None,
) -> list[Path]:
    """Validate every rendered document, then write them all.

    All-or-nothing on purpose: a partially written import is harder to recover
    from than a failed one.
    """
    errors: list[str] = []
    for item in plan.create:
        errors.extend(
            validate_text(item.document, schema, label=str(item.path), required=required)
        )
    if errors:
        raise ImportAborted(errors)

    roots = {name: Path(root) for name, root in (specs_roots or {"": Path(specs_root)}).items()}
    fallback = roots.get("") or next(iter(roots.values()))
    written: list[Path] = []
    for item in plan.create:
        root = roots.get(item.root, fallback)
        target = root / item.path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(item.document, encoding="utf-8")
        written.append(target)
    return written
