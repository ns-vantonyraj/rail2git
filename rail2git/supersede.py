"""Retire a spec as a duplicate of another, with a link a machine can follow.

The schema has ``deprecated.superseded_by`` precisely for this: a retired case
that names its replacement. Without it, "duplicate" lives in a commit message
and the next person deletes the wrong one.

Two behaviours matter:

* A case that is **already** deprecated keeps its original reason and date. It
  was retired for a reason before this pass, and overwriting that would trade
  one piece of provenance for another.
* A live case gains ``automation_status: deprecated`` and a block naming the
  survivor, so it leaves the backlog without vanishing from the store.
"""

from __future__ import annotations

import datetime as _dt
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Sequence

from . import frontmatter as fm
from .importer import existing_covers

_TC_ID = re.compile(r"^TC-(\d+)(?:-|$)")
# Same anchor triage uses: deprecated sits after not_automatable_reason and
# before automation in render.KEY_ORDER.
_BEFORE_DEPRECATED = {"automation", "traceability"}


@dataclass(frozen=True)
class Result:
    case_id: str
    survivor_tc: str
    path: Path
    text: str
    was_deprecated: bool


def _nested(frontmatter: str, key: str) -> str:
    match = re.search(rf"^  {key}:\s*(?P<value>.*)$", frontmatter, re.MULTILINE)
    return match.group("value").strip().strip("'\"") if match else ""


def _tc_of(path: Path) -> str:
    match = _TC_ID.match(path.name)
    return f"TC-{match.group(1)}" if match else ""


def rewrite(
    text: str,
    *,
    survivor_tc: str,
    since: str,
    reason: str = "",
) -> tuple[str, bool]:
    """Return (new text, whether the spec was already deprecated)."""
    frontmatter, body = fm.split(text)
    already = fm.get(frontmatter, "automation_status") == "deprecated"
    existing_reason = _nested(frontmatter, "reason")
    existing_since = _nested(frontmatter, "since")

    block = [
        "deprecated:",
        f"  reason: {fm.quote(existing_reason or reason or f'duplicate of {survivor_tc}')}",
        f"  since: '{existing_since or since}'",
        f"  superseded_by: {survivor_tc}",
    ]
    replaced = fm.replace_block(frontmatter, "deprecated", block)
    frontmatter = (
        replaced
        if replaced is not None
        else fm.insert_block(frontmatter, _BEFORE_DEPRECATED, block)
    )
    frontmatter = fm.set_scalar(frontmatter, "automation_status", "deprecated")
    return fm.join(frontmatter, body), already


def plan_supersede(
    specs_root: str | Path,
    *,
    case_ids: Sequence[str],
    survivor_tc: str,
    since: str = "",
    reason: str = "",
) -> tuple[list[Result], list[str]]:
    """Resolve each retired case to the spec that claims it."""
    root = Path(specs_root)
    claims = existing_covers(root)
    survivor_tc = survivor_tc.strip()
    if not _TC_ID.match(survivor_tc + "-"):
        raise ValueError(f"survivor must be a TC id, got {survivor_tc!r}")
    if not any(_tc_of(path) == survivor_tc for path in root.rglob("TC-*.md")):
        raise ValueError(f"no spec is named {survivor_tc}")

    since = since or _dt.date.today().isoformat()
    results: list[Result] = []
    missing: list[str] = []
    for case_id in case_ids:
        path = claims.get(case_id)
        if path is None:
            missing.append(case_id)
            continue
        if _tc_of(path) == survivor_tc:
            raise ValueError(f"{case_id} is already the survivor {survivor_tc}")
        text, already = rewrite(
            path.read_text(encoding="utf-8"),
            survivor_tc=survivor_tc,
            since=since,
            reason=reason,
        )
        results.append(Result(case_id, survivor_tc, path, text, already))
    return results, missing


def apply_supersede(results: Sequence[Result]) -> int:
    for result in results:
        result.path.write_text(result.text, encoding="utf-8")
    return len(results)
