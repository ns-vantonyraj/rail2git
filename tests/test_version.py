"""The version is declared twice; a release is only trustworthy if they agree.

A wheel whose metadata says 0.1.0 while the code reports 0.2.0 is the kind of
thing nobody notices until a rollback installs the wrong build.
"""

import sys
from pathlib import Path

import pytest

import rail2git

try:
    import tomllib
except ModuleNotFoundError:  # pragma: no cover - Python < 3.11
    tomllib = None

PYPROJECT = Path(__file__).resolve().parents[1] / "pyproject.toml"


@pytest.mark.skipif(tomllib is None, reason="tomllib requires Python 3.11+")
def test_pyproject_and_package_versions_agree():
    declared = tomllib.loads(PYPROJECT.read_text(encoding="utf-8"))["project"]["version"]
    assert declared == rail2git.__version__


def test_version_is_semver_shaped():
    parts = rail2git.__version__.split(".")
    assert len(parts) == 3 and all(part.isdigit() for part in parts), rail2git.__version__
