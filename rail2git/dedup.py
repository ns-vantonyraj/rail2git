"""Find tests that assert the same thing.

**Report only.** Proposing a merge is valuable; performing one throws away
coverage somebody wrote on purpose. Nothing here writes, applies, or deletes.

Signals, strongest first:

1. ``shared_case`` — both tests bind the same TestRail case. Near-certain
   duplication, and the signal your existing bindings give away for free.
2. ``same_leaf`` — identical test name in different files.
3. ``name_similarity`` — token Jaccard above a threshold. Weakest, and the only
   signal that can be noisy, so it is inverted-indexed and frequency-capped
   rather than computed all-pairs.
"""

from __future__ import annotations

import json
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable, Sequence

from .indexer import IndexResult
from .model import AutomatedTest
from .reconcile import tokens

WEIGHTS = {"shared_case": 1.0, "same_leaf": 0.8, "name_similarity": 0.5}

# A token carried by more than this many tests says nothing about similarity.
_TOKEN_FREQUENCY_CAP = 200


@dataclass(frozen=True)
class Signal:
    kind: str
    detail: str
    weight: float


@dataclass
class Cluster:
    tests: list[AutomatedTest]
    signals: list[Signal] = field(default_factory=list)
    recommendation: str = "review"

    @property
    def score(self) -> float:
        return round(sum(signal.weight for signal in self.signals), 3)

    @property
    def owners(self) -> list[str]:
        return sorted({test.owner for test in self.tests if test.owner})


def _key(test: AutomatedTest) -> tuple[str, str]:
    return (test.path, test.name)


def _leaf(test: AutomatedTest) -> str:
    return test.name.split("::")[-1].strip().lower()


def _allowed(left: AutomatedTest, right: AutomatedTest, cross_owner_only: bool) -> bool:
    if not cross_owner_only:
        return True
    if not left.owner or not right.owner:
        return True  # unknown owner cannot be excluded, only reported
    return left.owner != right.owner


def _reachable(
    group: Sequence[AutomatedTest],
    *,
    cross_owner_only: bool,
    distinct_files: bool = False,
) -> list[AutomatedTest]:
    """Members of a group that take part in at least one permitted pair."""
    by_key = {_key(test): test for test in group}
    keep: set[tuple[str, str]] = set()
    for i in range(len(group)):
        for j in range(i + 1, len(group)):
            left, right = group[i], group[j]
            if distinct_files and left.path == right.path:
                continue  # same file, same leaf — different tests, not duplicates
            if _allowed(left, right, cross_owner_only):
                keep.add(_key(left))
                keep.add(_key(right))
    return [by_key[key] for key in keep]


def _weak_pairs(
    index: IndexResult, *, jaccard: float, cross_owner_only: bool
) -> dict[tuple[tuple[str, str], tuple[str, str]], list[Signal]]:
    by_key = {_key(test): test for test in index.tests}
    bag: dict[tuple[str, str], set[str]] = {_key(test): tokens(_leaf(test)) for test in index.tests}

    inverted: dict[str, list[tuple[str, str]]] = defaultdict(list)
    for key, words in bag.items():
        for word in words:
            inverted[word].append(key)

    pairs: dict[tuple[tuple[str, str], tuple[str, str]], list[Signal]] = defaultdict(list)
    for word, keys in inverted.items():
        if len(keys) < 2 or len(keys) > _TOKEN_FREQUENCY_CAP:
            continue
        for i in range(len(keys)):
            for j in range(i + 1, len(keys)):
                left_words, right_words = bag[keys[i]], bag[keys[j]]
                union = left_words | right_words
                if not union:
                    continue
                score = len(left_words & right_words) / len(union)
                if score < jaccard:
                    continue
                if not _allowed(by_key[keys[i]], by_key[keys[j]], cross_owner_only):
                    continue
                pairs[tuple(sorted((keys[i], keys[j])))].append(
                    Signal("name_similarity", f"jaccard {score:.2f}", WEIGHTS["name_similarity"])
                )
    return pairs


def find_clusters(
    index: IndexResult,
    *,
    jaccard: float = 0.8,
    cross_owner_only: bool = False,
) -> list[Cluster]:
    """Group tests by the *specific thing* they share.

    Deliberately not a transitive union. Same-leaf chaining merges unrelated
    families — class A has `test_x` and `test_y`, class C repeats `test_y`, and
    A joins a cluster it shares nothing with — which produced a 150-test blob on
    real data. One cluster per shared case id and per shared leaf name keeps each
    one reviewable. A test may appear in more than one cluster; that is a fact
    about the code, not an error.

    Weak name similarity never unions. It only ever contributes a two-test
    ``review`` cluster, or evidence to a cluster that already exists.
    """
    buckets: dict[frozenset[tuple[str, str]], list[Signal]] = defaultdict(list)
    by_key = {_key(test): test for test in index.tests}

    for case_id, group in index.by_case().items():
        members = _reachable(group, cross_owner_only=cross_owner_only)
        if len(members) >= 2:
            buckets[frozenset(_key(test) for test in members)].append(
                Signal("shared_case", case_id, WEIGHTS["shared_case"])
            )

    by_leaf: dict[str, list[AutomatedTest]] = defaultdict(list)
    for test in index.tests:
        by_leaf[_leaf(test)].append(test)
    for leaf, group in by_leaf.items():
        if not 2 <= len(group) <= 50:
            continue
        members = _reachable(group, cross_owner_only=cross_owner_only, distinct_files=True)
        if len(members) >= 2:
            buckets[frozenset(_key(test) for test in members)].append(
                Signal("same_leaf", leaf, WEIGHTS["same_leaf"])
            )

    weak = _weak_pairs(index, jaccard=jaccard, cross_owner_only=cross_owner_only)
    for pair, pair_signals in weak.items():
        key = frozenset(pair)
        if key in buckets:
            buckets[key].extend(pair_signals)  # corroborates an existing cluster

    def build(members: Iterable[tuple[str, str]], signals: Sequence[Signal]) -> Cluster:
        tests = sorted((by_key[key] for key in members), key=lambda t: (t.path, t.name))
        return Cluster(tests=tests, signals=list(signals), recommendation=_recommend(tests))

    clusters = [build(key, signals) for key, signals in buckets.items()]

    for pair, pair_signals in weak.items():
        if frozenset(pair) in buckets:
            continue
        clusters.append(build(pair, pair_signals))

    clusters.sort(key=lambda c: (-c.score, c.tests[0].path, c.tests[0].name))
    return clusters


def _recommend(group: Sequence[AutomatedTest]) -> str:
    case_sets = [set(test.case_ids) for test in group]
    if all(case_sets) and set.intersection(*case_sets):
        return "merge"  # same case bound twice: one of these is redundant
    if len({_leaf(test) for test in group}) == 1:
        return "parameterize"  # same intent, different cases: one test, many cases
    return "review"


def to_markdown(clusters: Sequence[Cluster], *, limit: int = 50) -> str:
    counts: dict[str, int] = defaultdict(int)
    for cluster in clusters:
        counts[cluster.recommendation] += 1
    lines = [
        "# Dedup report",
        "",
        f"{len(clusters)} cluster(s) — "
        + ", ".join(f"{name} {count}" for name, count in sorted(counts.items()) or [("none", 0)]),
        "",
        "Report only. Nothing here has been merged, deleted, or applied.",
        "",
    ]
    for position, cluster in enumerate(clusters[:limit], start=1):
        lines.append(f"## {position}. {cluster.recommendation} (score {cluster.score})")
        if cluster.owners:
            lines.append(f"Owners: {', '.join(cluster.owners)}")
        lines.append("")
        lines.append("| test | case ids |")
        lines.append("|---|---|")
        for test in cluster.tests:
            cases = ", ".join(test.case_ids) or "—"
            lines.append(f"| `{test.path}::{test.name}` | {cases} |")
        kinds = sorted({signal.kind for signal in cluster.signals})
        lines.append("")
        lines.append(f"Signals: {', '.join(kinds)}")
        lines.append("")
    if len(clusters) > limit:
        lines.append(f"… and {len(clusters) - limit} more cluster(s).")
    return "\n".join(lines).rstrip() + "\n"


def to_json(clusters: Sequence[Cluster]) -> dict:
    return {
        "clusters": [
            {
                "recommendation": cluster.recommendation,
                "score": cluster.score,
                "owners": cluster.owners,
                "signals": [
                    {"kind": signal.kind, "detail": signal.detail, "weight": signal.weight}
                    for signal in cluster.signals
                ],
                "tests": [
                    {"path": test.path, "name": test.name, "case_ids": list(test.case_ids), "owner": test.owner}
                    for test in cluster.tests
                ],
            }
            for cluster in clusters
        ]
    }


def write_report(clusters: Sequence[Cluster], directory: str | Path) -> tuple[Path, Path]:
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    markdown = directory / "dedup-report.md"
    data = directory / "dedup.json"
    markdown.write_text(to_markdown(clusters), encoding="utf-8")
    data.write_text(json.dumps(to_json(clusters), indent=2) + "\n", encoding="utf-8")
    return markdown, data
