"""Parse JUnit XML into normalised test runs.

Both stacks emit JUnit: pytest via ``--junitxml``, Playwright via its ``junit``
reporter. The two disagree about almost everything else, so the shape is
flattened here and the matching lives in ``runtime.py``.
"""

from __future__ import annotations

import xml.etree.ElementTree as ET
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

PASSED = "passed"
FAILED = "failed"
ERROR = "error"
SKIPPED = "skipped"

_FAILURE_TAGS = {"failure": FAILED, "error": ERROR, "skipped": SKIPPED}


@dataclass(frozen=True)
class TestRun:
    classname: str
    name: str
    duration: float
    result: str  # passed | failed | error | skipped
    message: str = ""

    @property
    def test_id(self) -> str:
        return f"{self.classname}::{self.name}" if self.classname else self.name

    @property
    def failed(self) -> bool:
        return self.result in (FAILED, ERROR)


def _outcome(case: ET.Element) -> tuple[str, str]:
    for child in case:
        tag = child.tag.lower()
        if tag in _FAILURE_TAGS:
            message = (child.get("message") or child.text or "").strip()
            return _FAILURE_TAGS[tag], message[:500]
    return PASSED, ""


def parse_junit(path: str | Path) -> list[TestRun]:
    root = ET.parse(str(path)).getroot()
    runs: list[TestRun] = []
    for case in root.iter("testcase"):
        result, message = _outcome(case)
        try:
            duration = float(case.get("time") or 0.0)
        except ValueError:
            duration = 0.0
        runs.append(
            TestRun(
                classname=(case.get("classname") or "").strip(),
                name=(case.get("name") or "").strip(),
                duration=duration,
                result=result,
                message=message,
            )
        )
    return runs


def parse_many(paths: Iterable[str | Path]) -> list[TestRun]:
    runs: list[TestRun] = []
    for path in paths:
        runs.extend(parse_junit(path))
    return runs
