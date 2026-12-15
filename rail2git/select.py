"""Choose which tests to run, from what the specs declare.

CI normally selects tests by marker: someone adds ``@pytest.mark.p0`` and hopes
everybody else remembers to. Here the spec is the selector — it already carries
priority, component and the test that binds it — so "run the P1 looker-events
tests" becomes a query over Markdown instead of a convention.

Two modes, and the second matters as much as the first:

* **bound** (default) — the tests to run, as node ids.
* **unbound** — the specs that match but have no test at all. Not runnable; this
  is the list that explains why a priority band looks under-covered.

Selection by spec metadata is only as complete as ``automation.test_refs``: a
spec without a reference contributes nothing, which is why ``unbound`` exists
rather than being silently treated as "no tests matched".
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Sequence

import yaml

from . import frontmatter as fm

_TC_ID = __import__("re").compile(r"^TC-(\d+)(?:-|$)")


@dataclass(frozen=True)
class SpecRow:
    spec_id: str
    title: str
    priority: str
    status: str
    component: str
    feature: str
    refs: tuple[dict[str, str], ...]

    @property
    def bound(self) -> bool:
        return bool(self.refs)


def load_specs(root: str | Path) -> list[SpecRow]:
    rows: list[SpecRow] = []
    for path in sorted(Path(root).rglob("TC-*.md")):
        match = _TC_ID.match(path.name)
        try:
            head, _ = fm.split(path.read_text(encoding="utf-8"))
        except ValueError:
            continue
        data = yaml.safe_load(head) or {}
        rows.append(
            SpecRow(
                spec_id=f"TC-{match.group(1)}" if match else "",
                title=str(data.get("title") or ""),
                priority=str(data.get("priority") or ""),
                status=str(data.get("automation_status") or ""),
                component=str(data.get("component") or ""),
                feature=str(data.get("feature") or ""),
                refs=tuple((data.get("automation") or {}).get("test_refs") or ()),
            )
        )
    return rows


def _wanted(value: str, wanted: Sequence[str], *, contains: bool) -> bool:
    if not wanted:
        return True
    value_lower = value.lower()
    for item in wanted:
        item = item.strip()
        if not item:
            continue
        if contains and item.lower() in value_lower:
            return True
        if not contains and item.lower() == value_lower:
            return True
    return False


def store_is_multi(rows: Iterable[SpecRow]) -> bool:
    """Does this store know about more than one repo?

    A reference carries ``repo`` only when an import spanned several repos, so
    one qualified ref anywhere means the store is multi-repo — and an
    unqualified ref in it is stale rather than universal.
    """
    return any(ref.get("repo") for row in rows for ref in row.refs)


def _matching_refs(row: SpecRow, repos: Sequence[str], multi: bool) -> list[dict[str, str]]:
    if not repos or not multi:
        return list(row.refs)
    return [ref for ref in row.refs if ref.get("repo") in repos]


def select(
    rows: Iterable[SpecRow],
    *,
    priorities: Sequence[str] = (),
    components: Sequence[str] = (),
    features: Sequence[str] = (),
    statuses: Sequence[str] = (),
    repos: Sequence[str] = (),
    bound_only: bool = True,
    unbound_only: bool = False,
    multi: bool | None = None,
) -> list[SpecRow]:
    """Filter by the spec's own metadata. Feature matches on substring.

    Feature names come from TestRail section titles and run long ("The major
    data collections cloud firewall events a.k.a CFW events"), so requiring an
    exact match would make the flag unusable. Component, priority and status
    are short controlled vocabularies and match exactly.

    ``repos`` keeps only the specs that bind a test in one of those repos, so
    each repo's CI can select for itself without seeing the other's node ids.
    """
    rows = list(rows)
    if multi is None:
        multi = store_is_multi(rows)
    selected: list[SpecRow] = []
    for row in rows:
        if not _wanted(row.priority, priorities, contains=False):
            continue
        if not _wanted(row.component, components, contains=False):
            continue
        if not _wanted(row.status, statuses, contains=False):
            continue
        if not _wanted(row.feature, features, contains=True):
            continue
        if repos and not _matching_refs(row, repos, multi):
            continue
        if unbound_only and row.bound:
            continue
        if bound_only and not unbound_only and not row.bound:
            continue
        selected.append(row)
    return selected


def node_ids(
    rows: Iterable[SpecRow],
    repos: Sequence[str] = (),
    multi: bool | None = None,
) -> list[str]:
    """Test node ids, deduplicated, in spec order.

    Two specs can name the same test (a case split across two documents); that
    should run once. ``repos`` drops refs that belong to another repo, so the
    ids printed are runnable in the repo whose CI asked.
    """
    rows = list(rows)
    if multi is None:
        multi = store_is_multi(rows)
    seen: set[str] = set()
    ids: list[str] = []
    for row in rows:
        for ref in _matching_refs(row, repos, multi):
            path = str(ref.get("path") or "")
            name = str(ref.get("name") or "")
            if not path:
                continue
            node = f"{path}::{name}" if name and not name.startswith("::") else path + name
            if node not in seen:
                seen.add(node)
                ids.append(node)
    return ids


def paths(rows: Iterable[SpecRow]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for row in rows:
        for ref in row.refs:
            path = str(ref.get("path") or "")
            if path and path not in seen:
                seen.add(path)
                out.append(path)
    return out


def describe(rows: Iterable[SpecRow]) -> list[str]:
    """One TSV line per spec — for the unbound list, and for review."""
    return [
        "\t".join(
            (row.spec_id, row.priority, row.status, row.component, row.title.replace("\t", " "))
        )
        for row in rows
    ]
