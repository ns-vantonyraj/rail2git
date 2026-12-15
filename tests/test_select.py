"""Selecting tests from spec metadata.

The failure this guards against is subtle: an empty selection piped into a test
runner becomes "run everything". The selection itself must therefore be able to
say "nothing" distinctly, and `--unbound` must say why.
"""

import textwrap
from pathlib import Path

from rail2git.select import SpecRow, describe, node_ids, paths, select

SPEC_TEMPLATE = """---
schema_version: 1
id: {spec_id}
title: {title}
priority: {priority}
component: {component}
feature: {feature}
automation_status: {status}
automation:
{refs}
traceability:
  covers:
  - C1
---

body
"""


def write(root: Path, spec_id: str, *, priority="P2", component="looker-events",
          feature="Events", status="automated", refs=("data_qe/t.py::T::t",)):
    if refs:
        block = "  test_refs:\n" + "\n".join(
            f"  - path: {r.split('::')[0]}\n    name: {'::'.join(r.split('::')[1:])}" for r in refs
        )
    else:
        block = "  test_refs: []"
    text = SPEC_TEMPLATE.format(
        spec_id=spec_id, title="t", priority=priority, component=component,
        feature=feature, status=status, refs=block,
    )
    (root / f"{spec_id}-x.md").write_text(text, encoding="utf-8")


def test_filters_by_priority_and_component(tmp_path):
    write(tmp_path, "TC-1000", priority="P0", refs=())
    write(tmp_path, "TC-1001", priority="P1")
    write(tmp_path, "TC-1002", priority="P1", component="naa-ui")

    rows = load_rows(tmp_path)
    assert [r.spec_id for r in select(rows, priorities=("P1",))] == ["TC-1001", "TC-1002"]
    assert [r.spec_id for r in select(rows, priorities=("P1",), components=("naa-ui",))] == ["TC-1002"]


def load_rows(root):
    from rail2git.select import load_specs

    return load_specs(root)


def test_feature_matches_on_substring(tmp_path):
    write(tmp_path, "TC-1000", feature="The major data collections cloud firewall events")
    rows = load_rows(tmp_path)
    assert [r.spec_id for r in select(rows, features=("cloud firewall",))] == ["TC-1000"]
    assert select(rows, features=("network events",)) == []


def test_bound_only_is_the_default_and_unbound_inverts_it(tmp_path):
    write(tmp_path, "TC-1000", refs=())
    write(tmp_path, "TC-1001")
    rows = load_rows(tmp_path)

    assert [r.spec_id for r in select(rows)] == ["TC-1001"]
    assert [r.spec_id for r in select(rows, bound_only=False, unbound_only=True)] == ["TC-1000"]


def test_node_ids_are_deduplicated(tmp_path):
    write(tmp_path, "TC-1000", refs=("a.py::T::t",))
    write(tmp_path, "TC-1001", refs=("a.py::T::t", "b.py::U::u"))
    rows = load_rows(tmp_path)
    assert node_ids(rows) == ["a.py::T::t", "b.py::U::u"]
    assert paths(rows) == ["a.py", "b.py"]


def test_describe_is_one_tsv_line_per_spec(tmp_path):
    write(tmp_path, "TC-1000", refs=())
    line = describe(load_rows(tmp_path))[0]
    assert line.split("\t")[:3] == ["TC-1000", "P2", "automated"]


def test_an_empty_selection_is_empty_not_everything(tmp_path):
    write(tmp_path, "TC-1000", refs=())
    assert node_ids(select(load_rows(tmp_path))) == []
