"""Minimal CODEOWNERS support, enough to attribute a file to a review team.

GitHub's semantics that matter here: the *last* matching rule wins, a leading
`/` anchors to the repo root, and a trailing `/` means "everything under this
directory". Anything more elaborate is not needed to answer "whose test is this".
"""

from __future__ import annotations

import fnmatch
from dataclasses import dataclass
from pathlib import Path
from typing import Sequence

CANDIDATES = (".github/CODEOWNERS", "CODEOWNERS", "docs/CODEOWNERS")


@dataclass(frozen=True)
class Rule:
    pattern: str
    owners: tuple[str, ...]


def parse(text: str) -> list[Rule]:
    rules: list[Rule] = []
    for line in text.splitlines():
        line = line.split("#", 1)[0].strip()
        if not line:
            continue
        parts = line.split()
        if len(parts) < 2:
            continue
        owners = tuple(part for part in parts[1:] if part.startswith("@"))
        if owners:
            rules.append(Rule(parts[0], owners))
    return rules


def load(root: str | Path) -> list[Rule]:
    for candidate in CANDIDATES:
        path = Path(root) / candidate
        if path.is_file():
            return parse(path.read_text(encoding="utf-8", errors="ignore"))
    return []


def _matches(pattern: str, path: str) -> bool:
    if pattern == "*":
        return True
    stripped = pattern.lstrip("/")
    if stripped.endswith("/"):
        return path.startswith(stripped) or fnmatch.fnmatch(path, stripped + "*")
    if fnmatch.fnmatch(path, stripped):
        return True
    if "/" not in stripped:
        # a bare name matches the file itself or anything beneath a dir of that name
        return fnmatch.fnmatch(Path(path).name, stripped) or fnmatch.fnmatch(path, f"{stripped}/*")
    return False


def owners_for(path: str, rules: Sequence[Rule]) -> tuple[str, ...]:
    owners: tuple[str, ...] = ()
    for rule in rules:  # last match wins
        if _matches(rule.pattern, path):
            owners = rule.owners
    return owners
