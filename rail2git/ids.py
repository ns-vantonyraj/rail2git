"""Per-product TC id ranges.

A single shared counter file would collide the moment two teams open PRs on the
same afternoon. Ranges in ``_meta/products.yaml`` make collisions structurally
impossible within a product and cheap to detect across products.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

import yaml

_ID_IN_NAME = re.compile(r"^TC-(\d+)(?:-|$)")


@dataclass(frozen=True)
class ProductRange:
    slug: str
    display_name: str
    owner: str
    low: int
    high: int
    testrail_project: int | None = None
    testrail_suites: tuple[int, ...] = ()

    def __contains__(self, number: int) -> bool:
        return self.low <= number <= self.high


def load_products(meta_path: str | Path) -> dict[str, ProductRange]:
    data = yaml.safe_load(Path(meta_path).read_text(encoding="utf-8")) or {}
    products: dict[str, ProductRange] = {}
    for slug, cfg in (data.get("products") or {}).items():
        low, high = cfg["id_range"]
        rail = cfg.get("testrail") or {}
        products[slug] = ProductRange(
            slug=slug,
            display_name=cfg.get("display_name", slug),
            owner=cfg.get("owner", ""),
            low=int(low),
            high=int(high),
            testrail_project=rail.get("project"),
            testrail_suites=tuple(rail.get("suites") or ()),
        )
    return products


def used_ids(spec_root: str | Path) -> set[int]:
    """Every TC number already present anywhere in the tree, by filename."""
    used: set[int] = set()
    for path in Path(spec_root).rglob("TC-*.md"):
        match = _ID_IN_NAME.match(path.name)
        if match:
            used.add(int(match.group(1)))
    return used


def next_id(product: ProductRange, used: set[int]) -> int:
    for number in range(product.low, product.high + 1):
        if number not in used:
            return number
    raise RuntimeError(
        f"product {product.slug!r}: id range {product.low}-{product.high} is exhausted"
    )


def allocate(product: ProductRange, used: set[int], count: int) -> list[int]:
    """Reserve `count` ids without mutating `used` — the caller commits them."""
    reserved: list[int] = []
    taken = set(used)
    for _ in range(count):
        number = next_id(product, taken)
        taken.add(number)
        reserved.append(number)
    return reserved


def format_id(number: int) -> str:
    return f"TC-{number}"
