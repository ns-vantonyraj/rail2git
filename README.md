# rail2git

Git-native test management. Migrates a TestRail instance into a Markdown spec
store and keeps that store honest with CI.

**Status: M1 + M4 + M6.** `capture`, `validate`, `ids`, `import`, `index`,
`reconcile`, `ingest`, `rollup` and `dedup` work end to end. Not built:
embeddings/LLM reconcile (M3).

## The split

This repo holds the logic. [`test-specs`](../test-specs) holds only data — no
code. If a change needs behaviour, it belongs here.

## Commands

```bash
# Snapshot a suite straight from TestRail (rate-limited, resumable by re-running).
# Credentials come from TESTRAIL_URL / TESTRAIL_EMAIL / TESTRAIL_API_KEY, or a
# JSON file with {url, email, token} at ~/.rail2git/testrail.json.
rail2git capture --project 17 --suite 929 --out snap.json
# Replay a saved capture instead: pass --cases and --sections files.
rail2git capture --cases c.json --sections s.json --project 17 --suite 929 --out snap.json
rail2git index --repo ../sample-repo [--out index.json]   # tests + TestRail bindings
rail2git reconcile --snapshot snapshot.json --repo ../sample-repo [--out DIR]
rail2git ingest --junit results.xml --specs ../test-specs --repo ../sample-repo \
  --commit "$GITHUB_SHA" --apply          # per-run state into _status/
rail2git rollup --specs ../test-specs --apply   # _status/ -> runtime: blocks
rail2git dedup --repo ../sample-repo --out DIR     # duplicate clusters (report only)
rail2git duplicates --snapshot snapshot.json --specs ../test-specs \
  --out DIR/duplicate-titles.md           # same title in one section, with a verdict
rail2git validate ../test-specs        # schema + body sections + duplicate ids
rail2git ids --meta ../test-specs/_meta/products.yaml --product advanced-analytics -n 5
rail2git import --snapshot snapshot.json --specs ../test-specs \
  --meta ../test-specs/_meta/products.yaml --product advanced-analytics \
  --repo ../sample-repo --repo ../demo-repo                                 # dry run

# One store, or specs beside the tests. Naming --specs means one store; leaving
# it out writes each spec into the repo that owns its test, under <repo>/specs.
rail2git import --snapshot snapshot.json --repo ../sample-repo --repo ../demo-repo \
  --meta ../test-specs/_meta/products.yaml --product advanced-analytics \
  [--specs-mode follow|primary] [--home-repo sample-repo] [--template body.md]

# After import, these edit the store in place. All dry-run by default.
rail2git ownership  --specs ../test-specs --owners ../test-specs/_meta/owners.yaml --apply
rail2git triage     --snapshot snapshot.json --mapping DIR/mapping.json \
  --rules ../test-specs/_meta/triage.yaml --apply
rail2git bind       --mapping DIR/mapping.json --specs ../test-specs --apply
rail2git refresh    --snapshot snapshot.json --specs ../test-specs --apply
rail2git supersede  --specs ../test-specs --from C2462394 --into TC-2083 --apply
  # retire a duplicate: deprecated + superseded_by, or just the link if already deprecated

# In CI: choose what to run from what the specs declare.
rail2git select --specs ../test-specs --component looker-events --priority P1 > selected.txt
rail2git select --specs ../test-specs --priority P0 --unbound   # the specs with no test
rail2git select --specs ../test-specs --repo demo-repo --priority P1   # multi-repo store
```

`bind` writes the tests that automate a case into `automation.test_refs`, from
reconcile's mapping — that is the field that makes a spec traceable to code
rather than only to a TestRail id. `refresh` re-renders spec bodies from the
capture while leaving frontmatter alone, so a rendering fix can be applied to
an existing store without losing owners, components, tags or deprecations.

Pass `--repo` for every repo that might hold a binding. With an index, `automated`
means *a test binds this case* — TestRail's own flags no longer earn the word, and
any case flagged automated but unbound is imported as `manual-backlog` and reported.

With more than one repo, each `test_refs` entry gains a `repo` key, and `select
--repo NAME` emits only that repo's node ids. One repo stays unqualified, so a
single-repo store never pays for a disambiguation it does not need.

`--template` replaces the Markdown body (`{{objective}}`, `{{steps}}`,
`{{preconditions}}`, `{{expected}}`, `{{notes}}`, `{{title}}`, `{{case_id}}`);
the frontmatter stays canonical, because that is what the schema validates.

`import` is dry-run by default. It validates every rendered document *before*
writing any of them, refuses a snapshot whose suite does not belong to the
product, and skips any case whose legacy id already appears in a spec's
`traceability.covers` — so re-running is always safe.

## Layout

```
rail2git/
  model.py      TestRailCase, AutomatedTest, Mapping — the three shared records
  spec.py       frontmatter split/load, JSON Schema validation, body sections
  ids.py        per-product TC id ranges
  indexer.py    repo scan -> AutomatedTest + CodeBinding (AST for python, tokenizer for ts/js)
  reconcile.py  cases x index -> buckets + review suggestions (deterministic only)
  capture.py    raw TestRail JSON -> normalised snapshot (the packer)
  testrail.py   API v2 client: credentials, paging, sliding-window throttle, 429 backoff
  junit.py      JUnit XML -> TestRun
  runtime.py    TestRun -> _status/ -> runtime: block; dangling-ref check
  dedup.py      shared-case / same-leaf / name clusters (report only)
  codeowners.py last-match-wins owner attribution
  snapshot.py   normalised TestRail snapshot -> TestRailCase
  render.py     TestRailCase -> spec document
  importer.py   plan (dry) and apply (validate-then-write)
  cli.py        argparse entry point
  schemas/      test-spec.schema.json — the canonical contract
```

## The contract

`schemas/test-spec.schema.json` is canonical here, not in `test-specs`: it is
executable code, it is versioned with the validator that enforces it, and
`test-specs` carries no code. Reviewers of a spec PR read the doc; reviewers of
a schema change read this repo.

## Design rules this repo follows

1. **`plan` is free and dry; `apply` writes.** Not yet enforced — the CLI has no
   `apply` until the renderer is wired to TestRail input.
2. **One line of output per error**, path-prefixed, so CI logs are greppable.
3. **Stable key order** in rendered frontmatter, so diffs are readable.
4. **A flag is a hypothesis, never input.** TestRail's `custom_automated` is set
   when a test last pushed a result, not when code last changed.
