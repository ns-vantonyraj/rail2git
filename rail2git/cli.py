"""Command line entry point.

Deliberately argparse rather than a CLI framework: this has to run inside a
GitHub Action with no install step beyond ``pip install``.
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path
from typing import Sequence

import yaml

from . import __version__
from .ids import allocate, format_id, load_products, used_ids
from .bind import apply_bind, load_refs, plan_bind
from .importer import (
    ImportAborted,
    apply_import,
    apply_refresh,
    plan_import,
    plan_refresh,
)
from .capture import build as build_snapshot
from .capture import load_cases, load_sections, write_snapshot
from .testrail import RateLimiter, TestRailClient, TestRailError, load_credentials
from .dedup import find_clusters, write_report as write_dedup_report
from .duplicates import find_groups, summarise, write_report as write_duplicates_report
from .supersede import apply_supersede, plan_supersede
from .indexer import merge, scan_repo, write_index
from .junit import parse_many
from .ownership import apply_ownership, load_families, plan_ownership
from .reconcile import reconcile, write_report
from .select import describe as describe_specs
from .select import load_specs, node_ids, paths as test_paths, select as select_specs
from .runtime import dangling_refs, ingest, match_runs, rollup
from .snapshot import load_snapshot
from .spec import load_schema, required_sections, required_sections_from, validate_document
from .triage import apply_triage, coverage_gap_ids, load_rules, plan_triage

_ID_IN_NAME = re.compile(r"^TC-(\d+)(?:-|$)")


def cmd_validate(args: argparse.Namespace) -> int:
    root = Path(args.specs)
    if not root.is_dir():
        print(f"error: {root} is not a directory", file=sys.stderr)
        return 2

    schema = load_schema(args.schema)
    paths = sorted(root.rglob("TC-*.md"))
    if not paths:
        print(f"error: no TC-*.md files under {root}", file=sys.stderr)
        return 2

    required = required_sections(root)
    errors: list[str] = []
    holders: dict[int, list[Path]] = {}
    for path in paths:
        errors.extend(validate_document(path, schema, required))
        match = _ID_IN_NAME.match(path.name)
        if match:
            holders.setdefault(int(match.group(1)), []).append(path)

    for number, owners in sorted(holders.items()):
        if len(owners) > 1:
            listed = ", ".join(str(p) for p in owners)
            errors.append(f"duplicate id TC-{number} in {len(owners)} files: {listed}")

    if args.repo:
        index = merge([scan_repo(path) for path in args.repo])
        for spec_path, ref in dangling_refs(root, index):
            errors.append(
                f"{spec_path}: dangling test_ref {ref.get('path')}::{ref.get('name')}"
            )

    if errors:
        for error in errors:
            print(error)
        print(f"\n{len(errors)} error(s) across {len(paths)} spec(s)")
        return 1

    print(f"ok: {len(paths)} spec(s) valid")
    return 0


def cmd_ids(args: argparse.Namespace) -> int:
    products = load_products(args.meta)
    if args.product not in products:
        known = ", ".join(sorted(products)) or "(none declared)"
        print(f"error: unknown product {args.product!r}. known: {known}", file=sys.stderr)
        return 2

    reserved = allocate(products[args.product], used_ids(args.specs), args.count)
    for number in reserved:
        print(format_id(number))
    return 0


def _import_destinations(args: argparse.Namespace) -> tuple[dict[str, Path], str, dict[str, Path] | None]:
    """Where the specs go.

    Naming ``--specs`` means that store, and every spec lands in it — the
    classic single-store layout. Omitting it means ``follow``: each spec is
    written into the repo that owns its test, under ``<repo>/specs``, so the
    case and the automation are reviewed in one place.
    """
    mode = args.specs_mode or ("primary" if args.specs else "follow")
    if mode == "primary":
        return {"": Path(args.specs or ".")}, "", None

    if not args.repo:
        raise ValueError("--specs-mode follow needs at least one --repo to write into")
    roots = {Path(repo).resolve().name: Path(repo) / "specs" for repo in args.repo}
    home = args.home_repo or Path(args.repo[0]).resolve().name
    if home not in roots:
        raise ValueError(f"--home-repo {home!r} is not one of {sorted(roots)}")
    return roots, home, roots


def cmd_import(args: argparse.Namespace) -> int:
    products = load_products(args.meta)
    product = products.get(args.product)
    if product is None:
        known = ", ".join(sorted(products)) or "(none declared)"
        print(f"error: unknown product {args.product!r}. known: {known}", file=sys.stderr)
        return 2

    meta = yaml.safe_load(Path(args.meta).read_text(encoding="utf-8")) or {}
    options = {str(k): str(v) for k, v in (meta.get("automation_type_options") or {}).items()}
    snapshot = load_snapshot(args.snapshot, automation_options=options or None)

    # A suite in the wrong product is the cheapest mistake to make and the most
    # expensive to unpick: every id lands in the wrong range.
    if product.testrail_suites and snapshot.suite_id not in product.testrail_suites:
        print(
            f"error: snapshot is suite {snapshot.suite_id}, not in product "
            f"{args.product!r} suites {list(product.testrail_suites)}",
            file=sys.stderr,
        )
        return 2

    index = merge([scan_repo(path) for path in args.repo]) if args.repo else None

    try:
        roots, home, specs_roots = _import_destinations(args)
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    template = None
    if args.template:
        template = Path(args.template).read_text(encoding="utf-8")

    plan = plan_import(
        snapshot,
        specs_root=next(iter(roots.values())),
        product=product,
        feature_override=args.feature,
        limit=args.limit,
        index=index,
        specs_roots=specs_roots,
        home=home,
        template=template,
    )

    print(
        f"snapshot: {snapshot.host or '?'} project {snapshot.project_id} "
        f"suite {snapshot.suite_id} captured {snapshot.captured_at or '?'}"
    )
    if index is not None:
        print(f"indexed: {len(index.tests)} test(s) across {len(args.repo)} repo(s)")
    if specs_roots:
        for name, root in roots.items():
            count = sum(1 for item in plan.create if item.root == name)
            print(f"store {name}{' (home)' if name == home else ''}: {count} spec(s) under {root}")
    print(f"cases {len(snapshot)} -> create {plan.creates}, skip {plan.skips}")
    for tr_id, reason in plan.skipped:
        print(f"  skip {tr_id}: {reason}")
    for item in plan.create[:10]:
        where = f"[{item.root}] " if specs_roots else ""
        print(f"  {where}{item.tc_id} <- {item.case.tr_id}  {item.path}")
    if plan.creates > 10:
        print(f"  ... and {plan.creates - 10} more")

    if plan.flagged_but_unbound:
        print(
            f"\nnote: {len(plan.flagged_but_unbound)} case(s) flagged automated in TestRail "
            f"have no binding in the indexed repo(s) — imported as manual-backlog:"
        )
        for tr_id in plan.flagged_but_unbound[:10]:
            print(f"  {tr_id}")
        if len(plan.flagged_but_unbound) > 10:
            print(f"  ... and {len(plan.flagged_but_unbound) - 10} more")
        print("  if their tests live in a repo you did not pass --repo for, index that repo too")

    if not plan.create:
        print("nothing to do")
        return 0
    if not args.apply:
        print("\ndry run — re-run with --apply to write")
        return 0

    try:
        written = apply_import(
            plan,
            specs_root=next(iter(roots.values())),
            schema=load_schema(args.schema),
            specs_roots=specs_roots,
            required=required_sections_from(template) if template else None,
        )
    except ImportAborted as exc:
        for error in exc.errors:
            print(error, file=sys.stderr)
        print(f"aborted: {exc}", file=sys.stderr)
        return 1

    if template:
        # Keep the template with the store: `validate` enforces the headings it
        # declares, so CI and the next import agree on the shape of a body.
        for root in set(roots.values()):
            target = Path(root) / "_meta" / "spec-template.md"
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(template, encoding="utf-8")

    if specs_roots:
        print(f"\nwrote {len(written)} spec(s) into {len(roots)} repo store(s)")
    else:
        print(f"\nwrote {len(written)} spec(s) under {args.specs}")
    return 0


def cmd_index(args: argparse.Namespace) -> int:
    result = scan_repo(args.repo)
    summary = result.summary()

    print(f"scanned {summary['files_scanned']} file(s) under {summary['repo']}")
    print(
        f"tests {summary['tests']}  bound {summary['bound_tests']}  "
        f"unique case ids {summary['unique_case_ids']}"
    )
    print(
        f"strong bindings {summary['strong_bindings']}  weak refs {summary['weak_refs']}  "
        f"duplicate case ids {summary['duplicate_case_ids']}"
    )
    if summary["frameworks"]:
        frameworks = ", ".join(f"{k}={v}" for k, v in sorted(summary["frameworks"].items()))
        print(f"frameworks: {frameworks}")

    duplicates = result.duplicates()
    for case_id, tests in sorted(duplicates.items())[:10]:
        names = ", ".join(f"{t.name} ({t.path}:{t.line})" for t in tests)
        print(f"  duplicate {case_id}: {names}")
    if len(duplicates) > 10:
        print(f"  ... and {len(duplicates) - 10} more duplicate case ids")

    for warning in result.warnings[:10]:
        print(f"  warning: {warning}")
    if len(result.warnings) > 10:
        print(f"  ... and {len(result.warnings) - 10} more warnings")

    if args.out:
        print(f"wrote {write_index(result, args.out)}")
    return 0


def cmd_capture(args: argparse.Namespace) -> int:
    live = args.cases is None and args.sections is None
    if not live and not (args.cases and args.sections):
        print(
            "error: pass both --cases and --sections, or neither to fetch from TestRail",
            file=sys.stderr,
        )
        return 2

    extra: list[dict] = []
    for path in args.extra_sections:
        extra.extend(load_sections(path))

    if live:
        if args.rpm < 1:
            print("error: --rpm must be at least 1", file=sys.stderr)
            return 2
        try:
            credentials = load_credentials(path=args.credentials)
            client = TestRailClient(
                credentials, limiter=RateLimiter(calls=args.rpm)
            )
            print(
                f"fetching project {args.project} suite {args.suite} "
                f"from {credentials.url}"
            )
            cases = client.get_cases(args.project, args.suite)
            sections = client.get_sections(args.project, args.suite)
        except TestRailError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 2
        host = args.host or credentials.url
    else:
        cases = load_cases(args.cases)
        sections = load_sections(args.sections)
        host = args.host or "https://example.testrail.net"

    envelope, report = build_snapshot(
        cases,
        sections,
        project_id=args.project,
        suite_id=args.suite,
        host=host,
        captured_at=args.captured_at,
        extra_sections=extra,
    )

    print(f"cases {report.cases}, sections {report.sections}")
    for warning in report.warnings[:20]:
        print(f"  warning: {warning}")
    if len(report.warnings) > 20:
        print(f"  ... and {len(report.warnings) - 20} more")

    if not args.out:
        print("\nno --out given — nothing written")
        return 0
    print(f"wrote {write_snapshot(envelope, args.out)}")
    return 0


def cmd_dedup(args: argparse.Namespace) -> int:
    index = merge([scan_repo(path) for path in args.repo])
    clusters = find_clusters(
        index, jaccard=args.jaccard, cross_owner_only=args.cross_owner_only
    )

    counts: dict[str, int] = {}
    for cluster in clusters:
        counts[cluster.recommendation] = counts.get(cluster.recommendation, 0) + 1

    print(f"tests indexed {len(index.tests)} across {len(args.repo)} repo(s)")
    tally = ", ".join(f"{name} {count}" for name, count in sorted(counts.items())) or "none"
    print(f"clusters {len(clusters)} ({tally})")
    for position, cluster in enumerate(clusters[:5], start=1):
        names = " | ".join(f"{t.name}" for t in cluster.tests[:4])
        print(f"  {position}. {cluster.recommendation} (score {cluster.score}) {names}")
    if len(clusters) > 5:
        print(f"  ... and {len(clusters) - 5} more")

    if args.out:
        markdown, data = write_dedup_report(clusters, args.out)
        print(f"\nwrote {markdown}")
        print(f"wrote {data}")
    return 0


def cmd_ingest(args: argparse.Namespace) -> int:
    index = merge([scan_repo(path) for path in args.repo])
    runs = parse_many(args.junit)
    matched, unmatched = match_runs(runs, index)

    cases = {case for item in matched for case in item.case_ids}
    print(f"runs parsed {len(runs)}")
    print(f"matched {len(matched)} (covering {len(cases)} case id(s)), unmatched {len(unmatched)}")
    for run in unmatched[:5]:
        print(f"  unmatched: {run.test_id}")
    if len(unmatched) > 5:
        print(f"  ... and {len(unmatched) - 5} more")

    if not args.apply:
        print("\ndry run — re-run with --apply to write _status/")
        return 0

    _, _, touched, orphaned = ingest(
        runs, index, args.specs, commit=args.commit, at=args.at
    )
    print(f"wrote state for {len(touched)} spec(s)")
    if orphaned:
        print(f"{len(orphaned)} case id(s) have no spec to write to: {', '.join(orphaned[:10])}")
    return 0


def cmd_rollup(args: argparse.Namespace) -> int:
    changed = rollup(args.specs, apply=args.apply)
    verb = "updated" if args.apply else "would update"
    print(f"{len(changed)} spec(s) {verb}" if changed else "no spec changed")
    for path in changed[:10]:
        print(f"  {path}")
    if changed and len(changed) > 10:
        print(f"  ... and {len(changed) - 10} more")
    if not args.apply:
        print("dry run — re-run with --apply to write")
    return 0


def cmd_reconcile(args: argparse.Namespace) -> int:
    meta = yaml.safe_load(Path(args.meta).read_text(encoding="utf-8")) if args.meta else {}
    options = {str(k): str(v) for k, v in ((meta or {}).get("automation_type_options") or {}).items()}
    snapshot = load_snapshot(args.snapshot, automation_options=options or None)
    index = merge([scan_repo(path) for path in args.repo])

    report = reconcile(
        snapshot,
        index,
        suggest_threshold=args.suggest_threshold,
        max_suggestions=args.max_suggestions,
    )

    summary = report.summary()
    print(f"{summary['suite']}: cases {summary['cases']}, tests indexed {summary['tests']}")
    for name, count in report.buckets().items():
        print(f"  {name:<18} {count}")

    if report.duplicates:
        print("\n  top duplicates:")
        for entry in report.duplicates[:5]:
            tests = ", ".join(f"{t.path}::{t.name}" for t in entry.automated_tests)
            print(f"    {', '.join(entry.tr_ids)} -> {tests}")

    if report.suggestions:
        print("\n  suggested bindings (review only):")
        for suggestion in report.suggestions[:5]:
            print(
                f"    {suggestion.case_id} ~ {suggestion.test.path}::{suggestion.test.name} "
                f"({suggestion.score:.2f})"
            )

    if args.out:
        markdown, mapping = write_report(report, args.out)
        print(f"\nwrote {markdown}")
        print(f"wrote {mapping}")
    return 0


def cmd_ownership(args: argparse.Namespace) -> int:
    root = Path(args.specs)
    if not root.is_dir():
        print(f"error: {root} is not a directory", file=sys.stderr)
        return 2

    families = load_families(args.owners)
    plan = plan_ownership(root, families, include_components=args.components)

    print(
        f"specs: {plan.total}  change {len(plan.updates)}, "
        f"unchanged {plan.unchanged}, unmapped {len(plan.unmapped)}"
    )
    for key, count in plan.by_family.most_common():
        print(f"  {key:<34} {count:>5}")
    if plan.by_owner:
        print("owners: " + ", ".join(f"{owner} ({n})" for owner, n in plan.by_owner.most_common()))

    # Both of these mean a spec would keep an owner nobody chose, so neither is
    # a warning: the run stops before writing anything.
    if plan.unassigned:
        print(
            f"\nerror: {len(plan.unassigned)} family(ies) still marked TBD — "
            f"{', '.join(plan.unassigned)}",
            file=sys.stderr,
        )
        return 2
    if plan.unmapped:
        print(
            f"\nerror: {len(plan.unmapped)} spec(s) match no family — "
            f"add a rule to {args.owners}",
            file=sys.stderr,
        )
        for path in plan.unmapped[:10]:
            print(f"  {path}", file=sys.stderr)
        return 2

    if not args.apply:
        by_key = {family.key: family for family in families}
        for path, key, old, new in plan.updates[:10]:
            if args.components:
                change = f"component -> {by_key[key].component}"
            else:
                change = f"{old or '(none)'} -> {new}"
            print(f"  {path.name}: {change}  [{key}]")
        if len(plan.updates) > 10:
            print(f"  ... and {len(plan.updates) - 10} more")
        print("\ndry run — re-run with --apply to write")
        return 0

    written = apply_ownership(plan, families, include_components=args.components)
    print(f"\nwrote {written} spec(s)")
    return 0


def cmd_triage(args: argparse.Namespace) -> int:
    root = Path(args.specs)
    if not root.is_dir():
        print(f"error: {root} is not a directory", file=sys.stderr)
        return 2

    rules = load_rules(args.rules)
    snapshot = load_snapshot(args.snapshot)
    gap = coverage_gap_ids(args.mapping)
    plan = plan_triage(root, snapshot.cases, gap, rules)

    print(
        f"coverage-gap cases: {len(gap)}  change {plan.total}  "
        f"no spec found {len(plan.unmatched_specs)}"
    )
    for name, count in sorted(plan.by_rule.items(), key=lambda kv: -kv[1]):
        print(f"  {name:<34} {count:>5}")

    if plan.unmatched_specs:
        print(
            f"\nerror: {len(plan.unmatched_specs)} gap case(s) have no spec claiming them",
            file=sys.stderr,
        )
        for case_id in plan.unmatched_specs[:10]:
            print(f"  {case_id}", file=sys.stderr)
        return 2

    if not args.apply:
        for path, rule_name, action, case_id in plan.changes[:8]:
            print(f"  {case_id} {action:<10} [{rule_name}] {path.name}")
        if plan.total > 8:
            print(f"  ... and {plan.total - 8} more")
        print("\ndry run — re-run with --apply to write")
        return 0

    written = apply_triage(plan, rules, snapshot.cases)
    print(f"\nwrote {written} spec(s)")
    return 0


def cmd_duplicates(args: argparse.Namespace) -> int:
    root = Path(args.specs)
    if not root.is_dir():
        print(f"error: {root} is not a directory", file=sys.stderr)
        return 2

    snapshot = load_snapshot(args.snapshot)
    groups = find_groups(snapshot.cases, root)
    counts = summarise(groups)
    print(
        f"groups: {len(groups)}  merge {counts['merge']}, "
        f"distinct {counts['distinct']}, no-content {counts['no-content']}"
    )
    for group in groups[:8]:
        print(f"  {group.verdict:<10} x{len(group.members)} [{group.section_label}] {group.title[:60]}")

    if args.out:
        path = write_duplicates_report(
            groups, args.out, source=f"project {snapshot.project_id} / suite {snapshot.suite_id}"
        )
        print(f"\nwrote {path}")
    else:
        print("\npass --out to write the review document")
    return 0


def cmd_supersede(args: argparse.Namespace) -> int:
    root = Path(args.specs)
    if not root.is_dir():
        print(f"error: {root} is not a directory", file=sys.stderr)
        return 2

    try:
        results, missing = plan_supersede(
            root,
            case_ids=args.from_case,
            survivor_tc=args.into,
            since=args.since or "",
            reason=args.reason or "",
        )
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    for result in results:
        before = "already deprecated" if result.was_deprecated else "live"
        print(f"  {result.case_id} ({before}) -> {result.survivor_tc}  {result.path.name}")
    if missing:
        print(f"error: no spec claims {', '.join(missing)}", file=sys.stderr)
        return 2
    if not results:
        print("error: nothing to supersede", file=sys.stderr)
        return 2

    if not args.apply:
        print("\ndry run — re-run with --apply to write")
        return 0

    print(f"\nretired {apply_supersede(results)} spec(s) into {args.into}")
    return 0


def cmd_refresh(args: argparse.Namespace) -> int:
    root = Path(args.specs)
    if not root.is_dir():
        print(f"error: {root} is not a directory", file=sys.stderr)
        return 2

    snapshot = load_snapshot(args.snapshot)
    updates, missing = plan_refresh(snapshot, specs_root=root)
    print(f"cases: {len(snapshot.cases)}  body change: {len(updates)}  no spec: {len(missing)}")
    if missing:
        print(f"note: {len(missing)} case(s) have no spec claiming them", file=sys.stderr)

    if not args.apply:
        for path, _ in updates[:8]:
            print(f"  {path.name}")
        if len(updates) > 8:
            print(f"  ... and {len(updates) - 8} more")
        print("\ndry run — re-run with --apply to write")
        return 0

    print(f"\nrewrote {apply_refresh(updates)} body(ies); frontmatter untouched")
    return 0


def cmd_bind(args: argparse.Namespace) -> int:
    root = Path(args.specs)
    if not root.is_dir():
        print(f"error: {root} is not a directory", file=sys.stderr)
        return 2

    refs = load_refs(args.mapping)
    updates, missing = plan_bind(root, refs)
    print(
        f"cases with a bound test: {len(refs)}  "
        f"specs to update: {len(updates)}  no spec: {len(missing)}"
    )
    if missing:
        print(f"note: {len(missing)} bound case(s) have no spec — {', '.join(missing[:5])}", file=sys.stderr)

    if not args.apply:
        for path, _ in updates[:8]:
            print(f"  {path.name}")
        if len(updates) > 8:
            print(f"  ... and {len(updates) - 8} more")
        print("\ndry run — re-run with --apply to write")
        return 0

    print(f"\nwrote automation.test_refs into {apply_bind(updates)} spec(s)")
    return 0


def _split(value: str) -> tuple[str, ...]:
    return tuple(part.strip() for part in (value or "").split(",") if part.strip())


def cmd_select(args: argparse.Namespace) -> int:
    root = Path(args.specs)
    if not root.is_dir():
        print(f"error: {root} is not a directory", file=sys.stderr)
        return 2

    rows = load_specs(root)
    repos = _split(args.repo)
    selected = select_specs(
        rows,
        priorities=_split(args.priority),
        components=_split(args.component),
        statuses=_split(args.status),
        features=_split(args.feature),
        repos=repos,
        bound_only=not args.unbound,
        unbound_only=args.unbound,
    )

    if args.unbound or args.format == "tsv":
        lines = describe_specs(selected)
    elif args.format == "paths":
        lines = test_paths(selected)
    else:
        lines = node_ids(selected, repos)

    if args.out:
        Path(args.out).write_text("\n".join(lines) + ("\n" if lines else ""), encoding="utf-8")
    else:
        for line in lines:
            print(line)

    # Diagnostics go to stderr so stdout stays pipeable into pytest.
    kind = "specs" if args.unbound else "tests"
    print(f"specs matched: {len(selected)}  {kind}: {len(lines)}", file=sys.stderr)
    if not lines:
        print(
            "nothing selected — guard the runner (`test -s selected.txt`) so an empty "
            "list does not turn into 'run everything'",
            file=sys.stderr,
        )
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="rail2git", description="Git-native test management.")
    parser.add_argument("--version", action="version", version=f"rail2git {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    validate = sub.add_parser("validate", help="validate a spec tree")
    validate.add_argument("specs", nargs="?", default=".", help="root of the spec tree")
    validate.add_argument("--schema", default=None, help="override the bundled JSON Schema")
    validate.add_argument(
        "--repo",
        action="append",
        default=[],
        help="also check that every automation.test_ref resolves in these repos (repeatable)",
    )
    validate.set_defaults(func=cmd_validate)

    ids = sub.add_parser("ids", help="allocate TC ids from a product's range")
    ids.add_argument("--specs", default=".", help="root of the spec tree")
    ids.add_argument("--meta", required=True, help="path to _meta/products.yaml")
    ids.add_argument("--product", required=True, help="product slug")
    ids.add_argument("-n", "--count", type=int, default=1)
    ids.set_defaults(func=cmd_ids)

    imp = sub.add_parser(
        "import",
        help="render TestRail snapshot cases into specs (dry-run by default)",
    )
    imp.add_argument("--snapshot", required=True, help="path to a normalised snapshot JSON")
    imp.add_argument(
        "--specs",
        default=None,
        help="root of the spec tree; naming it means every spec lands there. "
        "Omit it to write each spec into the repo that owns its test.",
    )
    imp.add_argument(
        "--specs-mode",
        choices=("follow", "primary"),
        default=None,
        help="follow: specs go to the repo holding the test (default when --specs is omitted); "
        "primary: everything under --specs (default when it is given)",
    )
    imp.add_argument(
        "--home-repo",
        default=None,
        help="in follow mode, the repo that receives cases with no test (default: the first --repo)",
    )
    imp.add_argument(
        "--template",
        default=None,
        help="Markdown body template using {{objective}}, {{steps}}, {{case_id}}…",
    )
    imp.add_argument("--meta", required=True, help="path to _meta/products.yaml")
    imp.add_argument("--product", required=True, help="product slug")
    imp.add_argument(
        "--repo",
        action="append",
        default=[],
        help="index this repo for bindings; repeatable. Without it, TestRail's own flags decide status",
    )
    imp.add_argument("--feature", default=None, help="override the feature folder")
    imp.add_argument("--limit", type=int, default=None, help="import at most N cases")
    imp.add_argument("--schema", default=None, help="override the bundled JSON Schema")
    imp.add_argument("--apply", action="store_true", help="write the files")
    imp.set_defaults(func=cmd_import)

    index = sub.add_parser("index", help="scan a repo for tests and TestRail bindings")
    index.add_argument("--repo", required=True, help="repository root to scan")
    index.add_argument("--out", default=None, help="write the index as JSON")
    index.set_defaults(func=cmd_index)

    rec = sub.add_parser("reconcile", help="match TestRail cases against the code index")
    rec.add_argument("--snapshot", required=True, help="path to a normalised snapshot JSON")
    rec.add_argument(
        "--repo", action="append", required=True, help="repository root to index (repeatable)"
    )
    rec.add_argument("--meta", default=None, help="optional _meta/testrail-map.yaml")
    rec.add_argument("--suggest-threshold", type=float, default=0.6)
    rec.add_argument("--max-suggestions", type=int, default=200)
    rec.add_argument("--out", default=None, help="write reconcile-report.md and mapping.json here")
    rec.set_defaults(func=cmd_reconcile)

    ing = sub.add_parser("ingest", help="record JUnit results into _status/ (dry-run by default)")
    # nargs="+" so a shell glob (--junit /tmp/junit/*/test-results.xml) works as
    # written; action="extend" keeps --junit a --junit b working too.
    ing.add_argument(
        "--junit",
        action="extend",
        nargs="+",
        required=True,
        help="JUnit XML file(s): a folder of artifacts expands naturally",
    )
    ing.add_argument("--specs", default=".", help="root of the spec tree")
    ing.add_argument("--repo", action="append", required=True, help="repository root to index (repeatable)")
    ing.add_argument("--commit", default="", help="commit sha these results belong to")
    ing.add_argument("--at", default=None, help="ISO timestamp override (for replays)")
    ing.add_argument("--apply", action="store_true", help="write _status/")
    ing.set_defaults(func=cmd_ingest)

    rol = sub.add_parser("rollup", help="apply _status/ to spec runtime blocks")
    rol.add_argument("--specs", default=".", help="root of the spec tree")
    rol.add_argument("--apply", action="store_true", help="write the specs")
    rol.set_defaults(func=cmd_rollup)

    ded = sub.add_parser("dedup", help="find tests that assert the same thing (report only)")
    ded.add_argument("--repo", action="append", required=True, help="repository root to index (repeatable)")
    ded.add_argument("--jaccard", type=float, default=0.8, help="name-similarity threshold")
    ded.add_argument(
        "--cross-owner-only",
        action="store_true",
        help="only cluster tests whose CODEOWNERS differ",
    )
    ded.add_argument("--out", default=None, help="write dedup-report.md and dedup.json here")
    ded.set_defaults(func=cmd_dedup)

    cap = sub.add_parser(
        "capture",
        help="snapshot a TestRail suite — fetch it live, or pack saved JSON",
    )
    cap.add_argument(
        "--cases", default=None, help="saved JSON of cases; omit both this and "
        "--sections to fetch from TestRail instead"
    )
    cap.add_argument("--sections", default=None, help="saved JSON of sections")
    cap.add_argument(
        "--extra-sections",
        action="append",
        default=[],
        help="additional get_section/<id> output for sections the sweep missed (repeatable)",
    )
    cap.add_argument("--project", type=int, required=True)
    cap.add_argument("--suite", type=int, required=True)
    cap.add_argument(
        "--credentials",
        default=None,
        help="JSON file with url/email/token (default: $RAIL2GIT_CREDENTIALS, "
        "then ~/.rail2git/testrail.json; environment variables win)",
    )
    cap.add_argument(
        "--rpm",
        type=int,
        default=180,
        help="requests-per-minute ceiling while fetching (default 180)",
    )
    cap.add_argument(
        "--host",
        default=None,
        help="TestRail host recorded in the snapshot (default: the credential "
        "URL when fetching, https://example.testrail.net for saved JSON)",
    )
    cap.add_argument("--captured-at", default=None, help="override the timestamp (for replays)")
    cap.add_argument("--out", default=None, help="where to write the snapshot JSON")
    cap.set_defaults(func=cmd_capture)

    own = sub.add_parser("ownership", help="apply _meta/owners.yaml to a spec tree")
    own.add_argument("--specs", default=".", help="root of the spec tree")
    own.add_argument("--owners", required=True, help="path to _meta/owners.yaml")
    own.add_argument(
        "--components",
        action="store_true",
        help="also write the family's component: value (off by default — component names "
        "are a separate decision from who owns the folder)",
    )
    own.add_argument("--apply", action="store_true", help="write the files")
    own.set_defaults(func=cmd_ownership)

    tri = sub.add_parser("triage", help="apply _meta/triage.yaml to coverage-gap cases")
    tri.add_argument("--specs", default=".", help="root of the spec tree")
    tri.add_argument("--snapshot", required=True, help="the capture the specs came from")
    tri.add_argument("--mapping", required=True, help="mapping.json from `rail2git reconcile`")
    tri.add_argument("--rules", required=True, help="path to _meta/triage.yaml")
    tri.add_argument("--apply", action="store_true", help="write the files")
    tri.set_defaults(func=cmd_triage)

    dup = sub.add_parser("duplicates", help="find specs sharing a title within a section")
    dup.add_argument("--snapshot", required=True, help="the capture the specs came from")
    dup.add_argument("--specs", default=".", help="root of the spec tree")
    dup.add_argument("--out", default=None, help="write the review markdown here")
    dup.set_defaults(func=cmd_duplicates)

    sup = sub.add_parser(
        "supersede", help="retire duplicate specs into the one that survives"
    )
    sup.add_argument("--specs", default=".", help="root of the spec tree")
    sup.add_argument(
        "--from",
        dest="from_case",
        action="append",
        required=True,
        metavar="CASE_ID",
        help="TestRail case id to retire (repeatable)",
    )
    sup.add_argument("--into", required=True, metavar="TC_ID", help="the survivor, e.g. TC-2083")
    sup.add_argument("--since", default="", help="date the retirement takes effect (default: today)")
    sup.add_argument("--reason", default="", help="why it was retired (default: duplicate of TC_X)")
    sup.add_argument("--apply", action="store_true", help="write the files")
    sup.set_defaults(func=cmd_supersede)

    ref = sub.add_parser("refresh", help="re-render spec bodies from the capture")
    ref.add_argument("--snapshot", required=True, help="the capture the specs came from")
    ref.add_argument("--specs", default=".", help="root of the spec tree")
    ref.add_argument("--apply", action="store_true", help="write the files")
    ref.set_defaults(func=cmd_refresh)

    bnd = sub.add_parser("bind", help="write automation.test_refs from a reconcile mapping")
    bnd.add_argument("--mapping", required=True, help="mapping.json from `rail2git reconcile`")
    bnd.add_argument("--specs", default=".", help="root of the spec tree")
    bnd.add_argument("--apply", action="store_true", help="write the files")
    bnd.set_defaults(func=cmd_bind)

    sel = sub.add_parser("select", help="pick the tests to run from what the specs declare")
    sel.add_argument("--specs", default=".", help="root of the spec tree")
    sel.add_argument("--priority", default="", help="comma-separated, e.g. P0,P1")
    sel.add_argument("--component", default="", help="comma-separated exact match")
    sel.add_argument("--feature", default="", help="comma-separated substring match")
    sel.add_argument("--status", default="", help="comma-separated, e.g. automated")
    sel.add_argument(
        "--repo",
        default="",
        help="comma-separated repo names; keeps only tests that live there (for a multi-repo store)",
    )
    sel.add_argument(
        "--unbound",
        action="store_true",
        help="list the specs that match but have no bound test, instead of the tests",
    )
    sel.add_argument(
        "--format",
        choices=("pytest", "paths", "tsv"),
        default="pytest",
        help="node ids (default), unique file paths, or a per-spec TSV",
    )
    sel.add_argument("--out", default=None, help="write the selection here instead of stdout")
    sel.set_defaults(func=cmd_select)

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    return args.func(args)
