"""Run the project test suite through pytest."""

from __future__ import annotations

import importlib.util
import pathlib
import subprocess
import sys


ROOT = pathlib.Path(__file__).resolve().parents[1]


def main() -> int:
    """Run pytest from the repository root.

    Returns:
        Process exit code from pytest, or ``1`` when pytest is missing.
    """
    if not importlib.util.find_spec("pytest"):
        print("pytest is required. Run: uv sync --group dev", file=sys.stderr)
        return 1
    return subprocess.call([sys.executable, "-m", "pytest"], cwd=ROOT)


if __name__ == "__main__":
    raise SystemExit(main())
