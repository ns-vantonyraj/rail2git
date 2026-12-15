"""Scan a repository for tests and the TestRail case ids they bind.

Code is the ground truth, not TestRail's flags — a flag says when a test last
pushed a result, while this module reads what the tests actually declare today.

Binding forms recognised, by strength:

    strong (authoritative)
      pytest      @pytest.mark.testrail("C123")        marker
                  @pyrobin.case("C123")                decorator (legacy)
                  pytest.param(..., marks=[...])       param_marks
      ts/js       "… @tc: C123" / annotation 'tc'      annotation

    weak (reported, never used to claim coverage)
      any         # TestRail: C123                     comment

The Python scanner uses ``ast`` rather than regex on purpose: comma-joined
arguments and multi-line decorators are exactly where regex silently lies.
"""

from __future__ import annotations

import ast
import io
import json
import re
import tokenize
import warnings
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Iterable, Iterator

from . import codeowners
from .model import AutomatedTest

EXCLUDED_DIRS = {
    ".git", ".hg", ".svn", "__pycache__", "node_modules", "venv", ".venv",
    "env", "build", "dist", ".tox", ".mypy_cache", ".pytest_cache", "site-packages",
    # Agent tooling, and any git worktree checked out under it — a worktree is a
    # second copy of the repo and would double every count.
    ".claude", ".worktrees",
}

TS_SUFFIXES = (
    ".spec.ts", ".spec.js", ".spec.tsx", ".spec.jsx",
    ".test.ts", ".test.js", ".test.tsx", ".test.jsx",
    ".cy.ts", ".cy.js",
)

CASE_ID = re.compile(r"^C\d{4,9}$")
COMMENT_REF = re.compile(r"TestRail:\s*(C\d{4,9})")
TC_TAG = re.compile(r"@tc:?\s*(C\d{4,9})")
TC_ANNOTATION = re.compile(r"description:\s*['\"](C\d{4,9})['\"]")

_PY_BINDINGS = {
    "pytest.mark.testrail": ("marker", True),
    "pyrobin.case": ("decorator", True),
    "pyrobin.mark": ("decorator", True),
}


@dataclass(frozen=True)
class CodeBinding:
    case_id: str
    source: str  # marker | decorator | param_marks | annotation | comment
    path: str  # repo-relative
    line: int
    strong: bool

    def to_json(self) -> dict:
        return {
            "case_id": self.case_id,
            "source": self.source,
            "path": self.path,
            "line": self.line,
            "strong": self.strong,
        }


@dataclass
class IndexResult:
    repo: str
    tests: list[AutomatedTest] = field(default_factory=list)
    bindings: list[CodeBinding] = field(default_factory=list)
    weak: list[CodeBinding] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    files_scanned: int = 0

    @property
    def repo_names(self) -> list[str]:
        """Distinct repos this index covers, sorted.

        Only in-test bindings know which repo a test lives in, so a repo with
        no bindings is invisible here — which is fine: a reference can only
        come from a test that carries a case id.
        """
        return sorted({test.repo for test in self.tests if test.repo})

    def by_case(self) -> dict[str, list[AutomatedTest]]:
        index: dict[str, list[AutomatedTest]] = {}
        for test in self.tests:
            for case_id in test.case_ids:
                index.setdefault(case_id, []).append(test)
        return index

    def duplicates(self) -> dict[str, list[AutomatedTest]]:
        """Case ids bound to more than one test — a dedup candidate, not an error."""
        return {cid: tests for cid, tests in self.by_case().items() if len(tests) > 1}

    def unbound_tests(self) -> list[AutomatedTest]:
        return [test for test in self.tests if not test.case_ids]

    def summary(self) -> dict:
        frameworks: dict[str, int] = {}
        for test in self.tests:
            frameworks[test.framework] = frameworks.get(test.framework, 0) + 1
        return {
            "repo": self.repo,
            "files_scanned": self.files_scanned,
            "tests": len(self.tests),
            "frameworks": frameworks,
            "bound_tests": len(self.tests) - len(self.unbound_tests()),
            "unique_case_ids": len(self.by_case()),
            "strong_bindings": sum(1 for b in self.bindings if b.strong),
            "weak_refs": len(self.weak),
            "duplicate_case_ids": len(self.duplicates()),
            "warnings": len(self.warnings),
        }

    def to_json(self) -> dict:
        return {
            "summary": self.summary(),
            "tests": [
                {
                    "path": t.path,
                    "name": t.name,
                    "language": t.language,
                    "framework": t.framework,
                    "line": t.line,
                    "case_ids": list(t.case_ids),
                }
                for t in self.tests
            ],
            "bindings": [b.to_json() for b in self.bindings],
            "weak": [b.to_json() for b in self.weak],
            "warnings": self.warnings,
        }


# --------------------------------------------------------------------------- python


def _dotted(node: ast.AST) -> str | None:
    parts: list[str] = []
    current = node
    while isinstance(current, ast.Attribute):
        parts.append(current.attr)
        current = current.value
    if isinstance(current, ast.Name):
        parts.append(current.id)
        return ".".join(reversed(parts))
    return None


def _case_ids_from_arg(node: ast.AST, warnings: list[str], label: str) -> list[str]:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return [part.strip() for part in node.value.split(",") if CASE_ID.match(part.strip())]
    if isinstance(node, (ast.List, ast.Tuple, ast.Set)):
        found: list[str] = []
        for element in node.elts:
            found.extend(_case_ids_from_arg(element, warnings, label))
        return found
    warnings.append(f"{label}: non-literal case id in a binding — skipped")
    return []


def _bindings_in(node: ast.AST, rel: str, label: str, warnings: list[str]) -> list[CodeBinding]:
    """Every binding call anywhere inside a decorator expression."""
    found: list[CodeBinding] = []
    for sub in ast.walk(node):
        if not isinstance(sub, ast.Call):
            continue
        name = _dotted(sub.func)
        if name not in _PY_BINDINGS:
            continue
        source, strong = _PY_BINDINGS[name]
        for arg in sub.args:
            for case_id in _case_ids_from_arg(arg, warnings, f"{label}:{sub.lineno}"):
                found.append(CodeBinding(case_id, source, rel, sub.lineno, strong))
    return found


def _is_test_function(node: ast.AST) -> bool:
    return isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith("test")


def scan_python_file(path: Path, rel: str, result: IndexResult) -> None:
    label = rel
    try:
        source = path.read_text(encoding="utf-8", errors="ignore")
        # Test files with invalid escape sequences raise SyntaxWarning on parse;
        # they are still parseable, and the noise would bury the real warnings.
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", SyntaxWarning)
            tree = ast.parse(source, filename=label)
    except SyntaxError as exc:
        result.warnings.append(f"{label}: cannot parse ({exc.msg} line {exc.lineno})")
        return

    # Comment-only refs are weak: they survive a deleted decorator and would
    # otherwise let a case look bound after its test stopped declaring it.
    try:
        for token in tokenize.generate_tokens(io.StringIO(source).readline):
            if token.type == tokenize.COMMENT:
                for case_id in COMMENT_REF.findall(token.string):
                    result.weak.append(
                        CodeBinding(case_id, "comment", rel, token.start[0], False)
                    )
    except (tokenize.TokenError, IndentationError):
        pass

    framework = "pytest"

    def visit(body: Iterable[ast.AST], suite: tuple[str, ...], inherited: list[CodeBinding]) -> None:
        for node in body:
            if isinstance(node, ast.ClassDef):
                own = _bindings_in_class(node, rel, label, result.warnings)
                visit(node.body, suite + (node.name,), inherited + own)
            elif _is_test_function(node):
                own = _bindings_in(node, rel, label, result.warnings)
                relaxed = {b.case_id: b for b in inherited + own}
                ordered = [relaxed[cid] for cid in _order(inherited + own)]
                result.tests.append(
                    AutomatedTest(
                        path=rel,
                        name="::".join(suite + (node.name,)),  # type: ignore[arg-type]
                        language="python",
                        framework=framework,
                        line=node.lineno,
                        case_ids=tuple(relaxed),
                    )
                )
                result.bindings.extend(ordered)

    visit(tree.body, (), [])


def _order(bindings: list[CodeBinding]) -> list[str]:
    seen: list[str] = []
    for binding in bindings:
        if binding.case_id not in seen:
            seen.append(binding.case_id)
    return seen


def _bindings_in_class(node: ast.ClassDef, rel: str, label: str, warnings: list[str]) -> list[CodeBinding]:
    found: list[CodeBinding] = []
    for decorator in node.decorator_list:
        found.extend(_bindings_in(decorator, rel, label, warnings))
    return found


# --------------------------------------------------------------------------- ts/js


_DESCRIBE = re.compile(r"\bdescribe(?:\.\w+)?\s*\(\s*(['\"`])(.+?)\1")

# `test.describe(` is a suite, not a test; hooks are not tests either.
_TEST = re.compile(
    r"\b(?:test|it)(?:\.(?!describe\b|beforeAll\b|beforeEach\b|afterAll\b|afterEach\b|use\b)\w+)?"
    r"\s*\(\s*(['\"`])(.+?)\1"
)


def _match_brace(text: str, open_index: int) -> int:
    depth = 0
    for index in range(open_index, len(text)):
        char = text[index]
        if char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
            if depth == 0:
                return index
    return -1


def _describe_ranges(text: str) -> list[tuple[int, int, str]]:
    """(start, end, name) per describe block, so siblings do not leak into suites."""
    ranges: list[tuple[int, int, str]] = []
    for match in _DESCRIBE.finditer(text):
        brace = text.find("{", match.end())
        if brace < 0:
            continue
        end = _match_brace(text, brace)
        if end > 0:
            ranges.append((match.start(), end, match.group(2)))
    return ranges


def scan_ts_file(path: Path, rel: str, result: IndexResult) -> None:
    try:
        text = path.read_text(encoding="utf-8", errors="ignore")
    except OSError as exc:
        result.warnings.append(f"{rel}: unreadable ({exc})")
        return

    if path.name.endswith((".cy.ts", ".cy.js")):
        framework = "cypress"
    elif "playwright" in text:
        framework = "playwright"
    else:
        framework = "jest"

    describes = _describe_ranges(text)

    for match in _TEST.finditer(text):
        position = match.start()
        line = text.count("\n", 0, position) + 1
        # only describes whose block actually contains this test
        suite = [name for start, end, name in describes if start < position < end]
        # the @tc tag is a binding, not part of the test's name
        title = TC_TAG.sub("", match.group(2)).strip()
        name = "::".join([*suite, title])

        window = text[position: position + 600]
        case_ids = sorted(set(TC_TAG.findall(window)) | set(TC_ANNOTATION.findall(window)))
        result.tests.append(
            AutomatedTest(
                path=rel,
                name=name,
                language="typescript",
                framework=framework,
                line=line,
                case_ids=tuple(case_ids),
            )
        )
        for case_id in case_ids:
            result.bindings.append(CodeBinding(case_id, "annotation", rel, line, True))

    for match in COMMENT_REF.finditer(text):
        line = text.count("\n", 0, match.start()) + 1
        result.weak.append(CodeBinding(match.group(1), "comment", rel, line, False))


# --------------------------------------------------------------------------- driver


def _iter_files(root: Path) -> Iterator[Path]:
    for path in root.rglob("*"):
        if path.is_dir() or any(part in EXCLUDED_DIRS for part in path.parts):
            continue
        yield path


def scan_repo(root: str | Path) -> IndexResult:
    root = Path(root).resolve()
    result = IndexResult(repo=str(root))
    rules = codeowners.load(root)
    for path in _iter_files(root):
        rel = path.relative_to(root).as_posix()
        before = len(result.tests)

        if path.suffix == ".py":
            result.files_scanned += 1
            scan_python_file(path, rel, result)
        elif path.name.endswith(TS_SUFFIXES):
            result.files_scanned += 1
            scan_ts_file(path, rel, result)
        else:
            continue

        added = result.tests[before:]
        if added:
            owners = codeowners.owners_for(rel, rules)
            # AutomatedTest is frozen, so attribute the tests this file just added.
            result.tests[before:] = [
                replace(t, repo=root.name, owner=owners[0] if owners else t.owner)
                for t in added
            ]
    return result


def merge(results: Iterable[IndexResult]) -> IndexResult:
    """Combine several repo indexes into one view.

    Needed because a case's binding can live in any of the repos — `sample-repo`,
    `demo-repo`, `demo-insights` — and "not bound" is only meaningful across
    all of them.
    """
    results = list(results)
    merged = IndexResult(repo=" + ".join(result.repo for result in results) or "<none>")
    for result in results:
        merged.tests.extend(result.tests)
        merged.bindings.extend(result.bindings)
        merged.weak.extend(result.weak)
        merged.warnings.extend(result.warnings)
        merged.files_scanned += result.files_scanned
    return merged


def write_index(result: IndexResult, destination: str | Path) -> Path:
    destination = Path(destination)
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_text(json.dumps(result.to_json(), indent=2) + "\n", encoding="utf-8")
    return destination
