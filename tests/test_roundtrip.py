"""Render -> write -> validate, plus the two failure modes that matter.

The round-trip test is the one that earns the schema: if a rendered document
does not validate against the schema it was rendered from, one of the two is
wrong, and CI should say so immediately.
"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from rail2git import render, spec
from rail2git.ids import ProductRange, allocate, next_id
from rail2git.model import TestRailCase

CASE = TestRailCase(
    tr_id="C51000001",
    title="Suggest-signature query without a time filter completes within the latency budget",
    objective="Confirm the no-rewrite path stays inside the p95 latency budget.",
    preconditions="QA01 reachable with tenant 1016 credentials.",
    steps=(
        ("Issue the suggest query with no time filter.", "Query is accepted."),
        ("Read the rewritten SQL from the debug header.", "No time predicate is injected."),
    ),
    section_path=("NAA Query Rewriter",),
)

RENDER_KWARGS = dict(
    spec_id="TC-1042",
    product="Advanced Analytics",
    feature="Trino Gateway Rewriting",
    component="naa-query-service",
    owner="@ns-qlo",
    priority="P2",
    categories=("functional", "performance"),
    tags=("golden-path", "latency"),
    test_layer="api",
    automation_status="automated",
    covers=("C51000001",),
    jira=({"id": "ENG-0000000", "type": "plan"},),
    test_refs=(
        {
            "path": "sample_repo/tests/nplan_skopeit/nplan_1343437/test_trino_gateway.py",
            "name": "NAA Query Rewriter::Suggest-signature query",
        },
    ),
)


class RoundTripTest(unittest.TestCase):
    def test_render_then_validate_clean(self) -> None:
        document = render.render_spec(CASE, **RENDER_KWARGS)
        schema = spec.load_schema()
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "TC-1042-suggest-signature.md"
            path.write_text(document, encoding="utf-8")
            errors = spec.validate_document(path, schema)
        self.assertEqual(errors, [], "\n".join(errors))

    def test_frontmatter_keeps_canonical_key_order(self) -> None:
        document = render.render_spec(CASE, **RENDER_KWARGS)
        frontmatter = document.split("---")[1]
        id_at = frontmatter.index("id:")
        title_at = frontmatter.index("title:")
        owner_at = frontmatter.index("owner:")
        self.assertLess(id_at, title_at)
        self.assertLess(title_at, owner_at)

    def test_deprecated_requires_block(self) -> None:
        kwargs = dict(RENDER_KWARGS, automation_status="deprecated")
        document = render.render_spec(CASE, **kwargs)
        schema = spec.load_schema()
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "TC-1042-x.md"
            path.write_text(document, encoding="utf-8")
            errors = spec.validate_document(path, schema)
        self.assertTrue(
            any("deprecated" in e for e in errors),
            f"expected a deprecated-block error, got {errors}",
        )


class BodySectionTest(unittest.TestCase):
    def test_empty_section_is_reported(self) -> None:
        errors = spec.body_errors("## Objective\n\n## Preconditions\n\n- one\n")
        self.assertTrue(
            any("Objective" in e and "empty" in e for e in errors),
            errors,
        )

    def test_all_required_sections_present_in_render(self) -> None:
        body = render.render_body(CASE)
        for section in spec.REQUIRED_BODY_SECTIONS:
            self.assertIn(section, body)


class IdsTest(unittest.TestCase):
    PRODUCT = ProductRange(slug="x", display_name="X", owner="@o", low=1000, high=1003)

    def test_allocate_skips_used(self) -> None:
        self.assertEqual(allocate(self.PRODUCT, {1000, 1001}, 2), [1002, 1003])

    def test_range_exhausted_raises(self) -> None:
        with self.assertRaises(RuntimeError):
            next_id(self.PRODUCT, {1000, 1001, 1002, 1003})

    def test_allocate_does_not_mutate_caller_set(self) -> None:
        used = {1000}
        allocate(self.PRODUCT, used, 3)
        self.assertEqual(used, {1000})


if __name__ == "__main__":
    unittest.main()
