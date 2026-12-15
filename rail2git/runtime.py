"""The CI half: test results in, ``_status/`` out, ``runtime:`` on a schedule.

Two rules shape this module.

* **Per-run detail does not go in the spec.** Writing frontmatter on every CI run
  makes history unreadable and every open PR conflict. Runs land in
  ``_status/<TC>.json``; only a nightly rollup touches the spec, and it rewrites
  the ``runtime:`` block surgically rather than re-serialising the document.
* **Flakiness is measured, not declared.** A mixed pass/fail window raises
  ``flakiness_score``; it does not set ``automation_status: flaky``, because that
  field means *quarantined*, which is a human decision.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable, Sequence

import yaml

from .indexer import IndexResult
from .junit import TestRun
from .spec import load_document

_TITLE_SEP = re.compile(r"[›»]")  # › »
_PARAM_SUFFIX = re.compile(r"\[[^\]]*\]$")
_CASE_ID = re.compile(r"C\d{4,9}")
_TC_IN_NAME = re.compile(r"^(TC-\d+)")
_FRONTMATTER = re.compile(r"^(---\n)(.*?)(\n---\n?)", re.S)

DEFAULT_KEEP = 30

# A run entry keeps JUnit's own word for what happened, which distinguishes an
# assertion failure from a test that could not run (a broken fixture, a vault
# timeout). The summary uses the spec's four-value vocabulary, where anything
# that did not pass is not green either way.
_PUBLIC_RESULT = {"error": "failed"}


def public_result(result: str) -> str:
    return _PUBLIC_RESULT.get(result, result)


def leaf_name(name: str) -> str:
    """Reduce a test id to its leaf, comparable across frameworks."""
    flattened = _TITLE_SEP.sub("::", name)
    flattened = _PARAM_SUFFIX.sub("", flattened.strip())
    return flattened.split("::")[-1].strip().lower()


def _stem(path: str) -> str:
    return Path(path).stem.lower().split(".")[0]


@dataclass(frozen=True)
class Matched:
    run: TestRun
    case_ids: tuple[str, ...]


def match_runs(runs: Sequence[TestRun], index: IndexResult) -> tuple[list[Matched], list[TestRun]]:
    """Join JUnit records to the case ids their tests declare.

    Two routes, in order:

    1. a case id *in* the record (a marker surfaced in the name, a parametrised
       id, a Playwright annotation) — exact, no guessing;
    2. leaf name + file stem against the index — the only thing JUnit reliably
       carries for both pytest and Playwright.

    Anything ambiguous is left unmatched rather than guessed at: a wrong result
    on a spec is worse than a missing one.
    """
    signatures = [(_stem(test.path), leaf_name(test.name), test.case_ids) for test in index.tests]

    matched: list[Matched] = []
    unmatched: list[TestRun] = []
    for run in runs:
        direct = set(_CASE_ID.findall(run.name)) | set(_CASE_ID.findall(run.classname))
        if direct:
            matched.append(Matched(run, tuple(sorted(direct))))
            continue

        haystack = run.classname.lower().replace("/", ".").replace("\\", ".")
        leaf = leaf_name(run.name)
        hits: set[str] = set()
        for stem, test_leaf, case_ids in signatures:
            if test_leaf == leaf and stem and stem in haystack:
                hits.update(case_ids)
        if hits:
            matched.append(Matched(run, tuple(sorted(hits))))
        else:
            unmatched.append(run)
    return matched, unmatched


def _status_path(specs_root: str | Path, tc_id: str) -> Path:
    return Path(specs_root) / "_status" / f"{tc_id}.json"


def summarise(data: dict) -> dict:
    """Recompute the headline fields from the run window.

    Derived from ``runs`` rather than trusted from disk, so a rollup repairs a
    status file written by an older version of this module.
    """
    runs = data.get("runs") or []
    if not runs:
        return data
    failures = sum(1 for r in runs if r["result"] in ("failed", "error"))
    passes = sum(1 for r in runs if r["result"] == "passed")
    consecutive = 0
    for r in reversed(runs):
        if r["result"] in ("failed", "error"):
            consecutive += 1
        else:
            break

    data["last_result"] = public_result(runs[-1]["result"])
    data["last_run_at"] = runs[-1]["at"]
    data["last_duration_sec"] = runs[-1]["duration"]
    data["consecutive_failures"] = consecutive
    # Flakiness is a *mixed* window: a test that has only ever failed is
    # broken, not flaky, and one failure out of one run says nothing.
    data["flakiness_score"] = (
        round(failures / len(runs), 3) if (passes and failures) else 0.0
    )
    data["window"] = {"runs": len(runs), "failures": failures, "since": runs[0]["at"][:10]}
    return data


def record(
    specs_root: str | Path,
    tc_id: str,
    run: TestRun,
    *,
    commit: str = "",
    at: str | None = None,
    keep: int = DEFAULT_KEEP,
) -> Path:
    at = at or datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    path = _status_path(specs_root, tc_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    data = json.loads(path.read_text()) if path.is_file() else {"tc": tc_id, "runs": []}

    entry = {
        "at": at,
        "commit": commit,
        "result": run.result,
        "duration": round(run.duration, 3),
        "test": run.test_id,
    }
    if run.message:
        entry["message"] = run.message

    # Re-ingesting the same run (a CI retry, a re-run of the workflow) must not
    # double-count: it would inflate flakiness for a test that behaved fine.
    if any(r.get("at") == at and r.get("test") == entry["test"] and r.get("commit") == commit
           for r in data["runs"]):
        return path

    data["runs"].append(entry)
    data["runs"] = data["runs"][-keep:]
    summarise(data)

    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    return path


def case_to_spec(specs_root: str | Path) -> dict[str, str]:
    """Map a legacy TestRail case id to the TC id of the spec that covers it.

    The bridge between the two halves: tests bind *case* ids, ``_status`` is keyed
    by *spec* id, and ``traceability.covers`` is the only thing that knows both.
    """
    mapping: dict[str, str] = {}
    for path in sorted(Path(specs_root).rglob("TC-*.md")):
        try:
            frontmatter, _ = load_document(path)
        except Exception:
            continue
        tc_id = frontmatter.get("id")
        if not tc_id:
            continue
        for case_id in (frontmatter.get("traceability") or {}).get("covers") or []:
            mapping.setdefault(str(case_id), str(tc_id))
    return mapping


def ingest(
    runs: Sequence[TestRun],
    index: IndexResult,
    specs_root: str | Path,
    *,
    commit: str = "",
    at: str | None = None,
    keep: int = DEFAULT_KEEP,
) -> tuple[list[Matched], list[TestRun], list[str], list[str]]:
    """Record a run. Returns (matched, unmatched, touched specs, cases with no spec)."""
    covers = case_to_spec(specs_root)
    matched, unmatched = match_runs(runs, index)

    touched: set[str] = set()
    orphaned_cases: set[str] = set()
    for item in matched:
        for case_id in item.case_ids:
            tc_id = covers.get(case_id)
            if tc_id is None:
                orphaned_cases.add(case_id)
                continue
            record(specs_root, tc_id, item.run, commit=commit, at=at, keep=keep)
            touched.add(tc_id)
    return matched, unmatched, sorted(touched), sorted(orphaned_cases)


# --------------------------------------------------------------------- rollup


def runtime_block(status: dict) -> dict:
    """Turn a rolled-up status file into the spec's ``runtime:`` mapping."""
    summarise(status)
    runs = status.get("runs") or []
    window = status.get("window") or {}
    last_pass = next(
        (r for r in reversed(runs) if r.get("result") == "passed" and r.get("commit")),
        None,
    )
    block: dict = {}
    if last_pass:
        block["verified_commit"] = last_pass["commit"]
    block["last_run_at"] = status.get("last_run_at", "")
    # Defensive: status files written before the mapping existed still say
    # "error", and a rollup must not put that into a spec.
    block["last_result"] = public_result(status.get("last_result", "not-run"))
    block["last_duration_sec"] = status.get("last_duration_sec", 0)
    block["consecutive_failures"] = status.get("consecutive_failures", 0)
    block["flakiness_score"] = status.get("flakiness_score", 0.0)
    block["window"] = {
        "runs": window.get("runs", 0),
        "failures": window.get("failures", 0),
        "since": window.get("since", ""),
    }
    return block


def _render_runtime(runtime: dict) -> str:
    return yaml.safe_dump({"runtime": runtime}, sort_keys=False, default_flow_style=False).rstrip()


def replace_runtime(text: str, runtime: dict) -> str:
    """Swap the ``runtime:`` block in place, leaving every other byte alone.

    A full YAML round-trip would reorder and reformat a hand-edited frontmatter,
    turning a one-line nightly update into a whole-file diff.
    """
    match = _FRONTMATTER.match(text)
    if not match:
        raise ValueError("document does not start with a frontmatter block")
    opening, frontmatter, closing = match.group(1), match.group(2), match.group(3)
    rest = text[match.end():]

    rendered = _render_runtime(runtime).splitlines()
    lines = frontmatter.splitlines()
    start = next((i for i, line in enumerate(lines) if line.startswith("runtime:")), None)

    if start is None:
        new_frontmatter = "\n".join([*lines, *rendered])
    else:
        end = len(lines)
        for index in range(start + 1, len(lines)):
            line = lines[index]
            if line and not line[0].isspace() and not line.startswith("-"):
                end = index
                break
        new_frontmatter = "\n".join([*lines[:start], *rendered, *lines[end:]])

    return f"{opening}{new_frontmatter}{closing}{rest}"


def _spec_path(specs_root: str | Path, tc_id: str) -> Path | None:
    hits = sorted(Path(specs_root).rglob(f"{tc_id}-*.md"))
    return hits[0] if hits else None


def rollup(specs_root: str | Path, *, apply: bool = True) -> list[Path]:
    """Apply every ``_status`` file to its spec. Returns the files that changed
    (or would change, when ``apply`` is false)."""
    changed: list[Path] = []
    status_dir = Path(specs_root) / "_status"
    if not status_dir.is_dir():
        return changed
    for status_file in sorted(status_dir.glob("TC-*.json")):
        match = _TC_IN_NAME.match(status_file.name)
        if not match:
            continue
        spec_path = _spec_path(specs_root, match.group(1))
        if spec_path is None:
            continue
        status = json.loads(status_file.read_text())
        original = spec_path.read_text(encoding="utf-8")
        updated = replace_runtime(original, runtime_block(status))
        if updated != original:
            if apply:
                spec_path.write_text(updated, encoding="utf-8")
            changed.append(spec_path)
    return changed


# ------------------------------------------------------------------- dangling


def dangling_refs(specs_root: str | Path, index: IndexResult) -> list[tuple[str, dict]]:
    """Specs whose ``automation.test_refs`` do not resolve in the code index.

    Tests get renamed constantly; without this check the tree rots silently in
    about a month.
    """
    known = {(test.path, test.name) for test in index.tests}
    known_by_repo = {(test.repo, test.path, test.name) for test in index.tests if test.repo}
    problems: list[tuple[str, dict]] = []
    for path in sorted(Path(specs_root).rglob("TC-*.md")):
        try:
            frontmatter, _ = load_document(path)
        except Exception:
            continue
        refs = ((frontmatter.get("automation") or {}).get("test_refs")) or []
        for ref in refs:
            key = (ref.get("path"), ref.get("name"))
            repo = ref.get("repo")
            resolved = (repo, key[0], key[1]) in known_by_repo if repo else key in known
            if not resolved:
                problems.append((str(path), ref))
    return problems
