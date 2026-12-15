"""Write the tests that actually automate a case into its spec.

A spec claiming ``automation_status: automated`` without naming the test that
proves it is an assertion, not a trace. Reconcile knows the answer — it found
the binding — but its output is a report. This turns that report into the
``automation.test_refs`` field the schema already defines, so the store reads
file -> file, not just file -> TestRail id.

The input is reconcile's ``mapping.json`` rather than a fresh index scan: the
matching was already reviewed, and re-deriving it here would let the two
disagree.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Sequence

import yaml

from . import frontmatter as fm
from .importer import existing_covers

# Buckets whose entries name real tests. A coverage_gap or reverse_orphan has an
# empty test list by definition, so it can never contribute a reference.
_BOUND_BUCKETS = ("matched", "flag_updates", "duplicates")


def _ref(test_id: str) -> dict[str, str]:
    """Split ``path::Class::test`` into the schema's path/name pair."""
    path, _, name = test_id.partition("::")
    return {"path": path, "name": name or Path(path).name}


def load_refs(
    mapping_path: str | Path,
    *,
    include_repo: bool | None = None,
) -> dict[str, list[dict[str, str]]]:
    """case id -> the tests that bind it, deduplicated and order-stable.

    ``repo`` is written onto each reference only when the mapping indexed more
    than one repository — a single-repo store stays unqualified, so binding it
    again does not churn every spec. Pass ``include_repo`` to override.
    """
    data = json.loads(Path(mapping_path).read_text(encoding="utf-8"))
    if include_repo is None:
        include_repo = len(data.get("repos") or []) > 1
    refs: dict[str, list[dict[str, str]]] = {}
    for bucket in _BOUND_BUCKETS:
        for entry in data.get(bucket) or []:
            tests = entry.get("tests") or []
            if not tests:
                continue
            repos = entry.get("test_repos") or []
            for case_id in entry.get("tr_ids") or []:
                bucket_refs = refs.setdefault(str(case_id), [])
                for index, test_id in enumerate(tests):
                    ref = _ref(str(test_id))
                    if include_repo and index < len(repos) and repos[index]:
                        ref["repo"] = str(repos[index])
                    if ref not in bucket_refs:
                        bucket_refs.append(ref)
    return refs


def render_block(refs: Sequence[dict[str, str]]) -> list[str]:
    """The ``automation:`` block, rendered by PyYAML so quoting is correct."""
    dumped = yaml.safe_dump(
        {"test_refs": list(refs)},
        sort_keys=False,
        default_flow_style=False,
        allow_unicode=True,
        width=100,
    ).rstrip()
    return ["automation:", *(f"  {line}" for line in dumped.splitlines())]


def plan_bind(
    specs_root: str | Path,
    refs: dict[str, list[dict[str, str]]],
) -> tuple[list[tuple[Path, str]], list[str]]:
    """Pair each reference set with the spec that claims the case."""
    claims = existing_covers(specs_root)
    updates: list[tuple[Path, str]] = []
    missing: list[str] = []
    for case_id, case_refs in refs.items():
        path = claims.get(case_id)
        if path is None:
            missing.append(case_id)
            continue
        text = path.read_text(encoding="utf-8")
        frontmatter, body = fm.split(text)
        block = render_block(case_refs)
        replaced = fm.replace_block(frontmatter, "automation", block)
        if replaced is None:
            replaced = fm.insert_block(frontmatter, {"traceability"}, block)
        if replaced == frontmatter:
            continue
        updates.append((path, fm.join(replaced, body)))
    return updates, missing


def apply_bind(updates: Sequence[tuple[Path, str]]) -> int:
    for path, text in updates:
        path.write_text(text, encoding="utf-8")
    return len(updates)
