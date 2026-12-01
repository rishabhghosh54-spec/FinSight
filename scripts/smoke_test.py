"""Check the local Python environment without downloading or persisting data."""

import sqlite3
import sys
from contextlib import closing
from importlib import import_module

DEPENDENCY_IMPORTS = (
    "pandas",
    "numpy",
    "matplotlib",
    "seaborn",
    "plotly",
    "streamlit",
    "pytest",
    "pytest_cov",
    "sklearn",
    "ipykernel",
)


def main() -> int:
    """Return a nonzero exit code if any environment check fails."""
    print(f"Interpreter: {sys.executable}")
    if sys.version_info[:2] != (3, 12):
        print(f"Expected Python 3.12.x, found {sys.version.split()[0]}.", file=sys.stderr)
        return 1
    print(f"Python {sys.version.split()[0]}: OK")

    passed = True
    for module_name in DEPENDENCY_IMPORTS:
        try:
            import_module(module_name)
        except Exception as exc:
            print(f"{module_name}: {type(exc).__name__}: {exc}", file=sys.stderr)
            passed = False
        else:
            print(f"{module_name}: OK")

    try:
        with closing(sqlite3.connect(":memory:")) as connection:
            result = connection.execute("SELECT 1").fetchone()
        if result != (1,):
            raise RuntimeError(f"Unexpected query result: {result!r}")
    except (sqlite3.Error, RuntimeError) as exc:
        print(f"SQLite: {exc}", file=sys.stderr)
        passed = False
    else:
        print(f"SQLite {sqlite3.sqlite_version} (in memory): OK")

    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
