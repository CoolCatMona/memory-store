from __future__ import annotations

import importlib.util
import pathlib
import subprocess
import sys


ROOT = pathlib.Path(__file__).resolve().parents[1]


def main() -> int:
    if not importlib.util.find_spec("pytest"):
        print('pytest is required. Install test extras with: python -m pip install -e ".[test]"', file=sys.stderr)
        return 1
    return subprocess.call([sys.executable, "-m", "pytest"], cwd=ROOT)


if __name__ == "__main__":
    raise SystemExit(main())
