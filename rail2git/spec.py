"""Loading, splitting and validating spec documents.

A spec file is YAML frontmatter between ``---`` fences, then a Markdown body
with five required sections. Schema validity is necessary but not sufficient:
a spec whose body is empty is worse than no spec at all, so the body sections
are checked here rather than in the schema.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Sequence

import yaml

DEFAULT_SCHEMA = Path(__file__).resolve().parent / "schemas" / "test-spec.schema.json"

REQUIRED_BODY_SECTIONS = (
    "## Objective",
    "## Preconditions",
    "## Test Data",
    "## Steps",
    "## Expected Results",
)

_FRONTMATTER = re.compile(r"^---\n(.*?)\n---\n?(.*)$", re.S)


class SpecError(ValueError):
    """A document that is not shaped like a spec at all."""


def split_document(text: str) -> tuple[str, str]:
    """Return (frontmatter_yaml, body_markdown)."""
    match = _FRONTMATTER.match(text)
    if not match:
        raise SpecError("document does not start with a '---' frontmatter block")
    return match.group(1), match.group(2)


def parse_document(text: str, label: str = "<document>") -> tuple[dict[str, Any], str]:
    raw, body = split_document(text)
    try:
        frontmatter = yaml.safe_load(raw) or {}
    except yaml.YAMLError as exc:
        raise SpecError(f"{label}: frontmatter is not valid YAML — {exc}") from exc
    if not isinstance(frontmatter, dict):
        raise SpecError(f"{label}: frontmatter must be a mapping")
    return frontmatter, body


def load_document(path: str | Path) -> tuple[dict[str, Any], str]:
    return parse_document(Path(path).read_text(encoding="utf-8"), label=str(path))


def load_schema(path: str | Path | None = None) -> dict[str, Any]:
    return json.loads(Path(path or DEFAULT_SCHEMA).read_text(encoding="utf-8"))


def schema_errors(frontmatter: dict[str, Any], schema: dict[str, Any]) -> list[str]:
    try:
        import jsonschema
    except ImportError as exc:  # pragma: no cover - dependency is declared
        raise RuntimeError(
            "jsonschema is required for validation (pip install jsonschema)"
        ) from exc

    validator = jsonschema.Draft202012Validator(schema)
    errors = []
    for error in sorted(validator.iter_errors(frontmatter), key=lambda e: list(e.path)):
        location = ".".join(str(part) for part in error.path) or "(root)"
        errors.append(f"{location}: {error.message}")
    return errors


TEMPLATE_FILE = "_meta/spec-template.md"


def required_sections_from(template: str) -> tuple[str, ...]:
    """A template's own ``## `` headings are the store's contract."""
    return tuple(
        line.strip() for line in template.splitlines() if line.strip().startswith("## ")
    )


def store_template(spec_root: str | Path) -> str | None:
    path = Path(spec_root) / TEMPLATE_FILE
    return path.read_text(encoding="utf-8") if path.is_file() else None


def required_sections(spec_root: str | Path) -> tuple[str, ...]:
    """What this store requires of a body — its template's headings, or ours."""
    template = store_template(spec_root)
    if template is None:
        return REQUIRED_BODY_SECTIONS
    return required_sections_from(template)


def body_errors(
    body: str, required: Sequence[str] = REQUIRED_BODY_SECTIONS
) -> list[str]:
    """Report missing required sections, plus sections that exist but are empty."""
    errors: list[str] = []
    for section in required:
        if section not in body:
            errors.append(f"body: missing section {section!r}")
            continue
        tail = body.split(section, 1)[1]
        # everything up to the next heading
        content = re.split(r"\n## ", tail, maxsplit=1)[0].strip()
        if not content:
            errors.append(f"body: section {section!r} is present but empty")
    return errors


def validate_text(
    text: str,
    schema: dict[str, Any],
    label: str = "<document>",
    required: Sequence[str] | None = None,
) -> list[str]:
    """All errors for one document held in memory. Empty list == valid.

    Exists so the importer can validate a rendered spec *before* writing it —
    an import that can produce an invalid file is an import that will.
    """
    try:
        frontmatter, body = parse_document(text, label)
    except SpecError as exc:
        return [str(exc)]
    return [
        f"{label}: {error}"
        for error in schema_errors(frontmatter, schema)
        + body_errors(body, required if required is not None else REQUIRED_BODY_SECTIONS)
    ]


def validate_document(
    path: str | Path,
    schema: dict[str, Any],
    required: Sequence[str] | None = None,
) -> list[str]:
    return validate_text(
        Path(path).read_text(encoding="utf-8"), schema, label=str(path), required=required
    )
