"""Argument shapes the CLI promises to accept.

`rail2git ingest --junit /tmp/junit/*/test-results.xml` is how people type it;
the shell expands the glob into several words, so the flag has to take them all
or the command fails with "unrecognized arguments" as soon as a run uploads
more than one artifact.
"""

from rail2git.cli import build_parser


def parse(argv):
    return build_parser().parse_args(argv)


def test_junit_takes_a_glob_expanded_to_several_files():
    args = parse(
        ["ingest", "--junit", "a/test-results.xml", "b/test-results.xml",
         "--specs", ".", "--repo", "."]
    )
    assert args.junit == ["a/test-results.xml", "b/test-results.xml"]


def test_junit_can_still_be_repeated():
    args = parse(
        ["ingest", "--junit", "a.xml", "--junit", "b.xml", "--specs", ".", "--repo", "."]
    )
    assert args.junit == ["a.xml", "b.xml"]


def test_repo_can_be_repeated():
    args = parse(["ingest", "--junit", "a.xml", "--specs", ".", "--repo", "one", "--repo", "two"])
    assert args.repo == ["one", "two"]
