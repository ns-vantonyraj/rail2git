"""Line-level edits to a spec's frontmatter.

Every helper here changes the minimum number of lines and leaves the rest of
the file byte for byte. A YAML round-trip would reorder keys and reformat
quoting, turning a one-field update across thousands of specs into thousands of
whole-file diffs that hide the change being reviewed.
"""

from __future__ import annotations

import re

from .spec import _FRONTMATTER

_SAFE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")


def quote(value: str) -> str:
    """Render a YAML scalar, quoting only when it needs it."""
    return value if _SAFE.match(value) else "'" + value.replace("'", "''") + "'"


def split(text: str) -> tuple[str, str]:
    """(frontmatter, body) for a spec document; raises on a malformed file."""
    match = _FRONTMATTER.match(text)
    if not match:
        raise ValueError("document does not start with a '---' frontmatter block")
    return match.group(1), match.group(2)


def join(frontmatter: str, body: str) -> str:
    return f"---\n{frontmatter}\n---\n{body}"


def get(frontmatter: str, key: str) -> str:
    match = re.search(rf"^{re.escape(key)}:[ \t]*(.*)$", frontmatter, re.MULTILINE)
    return match.group(1).strip().strip("'\"") if match else ""


def set_scalar(frontmatter: str, key: str, value: str) -> str:
    """Replace a top-level scalar in place, or append it when absent."""
    rendered = f"{key}: {quote(value)}"
    pattern = re.compile(rf"^{re.escape(key)}:[ \t]*.*$", re.MULTILINE)
    if pattern.search(frontmatter):
        return pattern.sub(lambda _m: rendered, frontmatter, count=1)
    return f"{frontmatter}\n{rendered}"


def insert_block(frontmatter: str, before_keys: set[str], block: list[str]) -> str:
    """Insert whole lines before the first top-level key in ``before_keys``.

    Anchoring on the key that follows keeps the result in ``render.KEY_ORDER``,
    so a later import or rewrite does not reshuffle the file.
    """
    lines = frontmatter.splitlines()
    for index, line in enumerate(lines):
        key = line.split(":", 1)[0].strip()
        if key in before_keys:
            return "\n".join([*lines[:index], *block, *lines[index:]])
    return "\n".join([*lines, *block])


def replace_block(frontmatter: str, key: str, block: list[str]) -> str | None:
    """Replace an existing top-level block, or return None if ``key`` is absent.

    A block owns its key line and every following line that is indented or a
    list item, which is how the rendered frontmatter is shaped.
    """
    lines = frontmatter.splitlines()
    start = next(
        (i for i, line in enumerate(lines) if line.startswith(f"{key}:")),
        None,
    )
    if start is None:
        return None
    end = start + 1
    while end < len(lines) and (lines[end].startswith("  ") or lines[end].startswith("- ")):
        end += 1
    return "\n".join([*lines[:start], *block, *lines[end:]])


def add_list_item(frontmatter: str, key: str, item: str, before_keys: set[str]) -> str:
    """Add one item to a top-level list, creating the key if it is absent."""
    lines = frontmatter.splitlines()
    start = next(
        (i for i, line in enumerate(lines) if re.fullmatch(rf"{re.escape(key)}:\s*", line)),
        None,
    )
    if start is None:
        return insert_block(frontmatter, before_keys, [f"{key}:", f"- {item}"])

    end = start + 1
    while end < len(lines) and (lines[end].startswith("- ") or lines[end].startswith("  ")):
        end += 1
    if any(lines[i].strip() == f"- {item}" for i in range(start + 1, end)):
        return frontmatter
    lines.insert(end, f"- {item}")
    return "\n".join(lines)
