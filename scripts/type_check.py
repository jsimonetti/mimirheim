"""Check types with mypy and fail on every error that is not already recorded.

``scripts/check.py`` runs this as one of its steps. It prints nothing when all
is well. It can also be run on its own::

    uv run python scripts/type_check.py          # check
    uv run python scripts/type_check.py --prune  # drop fixed errors from the baseline

The errors that existed when type checking was introduced are in
``type_baseline.txt``, next to this script. That list can only shrink:

- An error that is not in the list fails the check.
- An entry that matches no error fails the check too, so a fixed error cannot
  leave room for a new one. ``--prune`` removes such entries and never adds any.

Each entry is one error: file, enclosing function or class, mypy error code,
message and source line. There is no line number in it, so an entry stays valid
when code around it moves. Changing the reported line itself makes the error
count as new. An error that occurs twice in a function has two entries.

The mypy settings are in ``pyproject.toml``. The cache is in ``.mypy_cache`` in
the repository root, so checkouts in different directories never share one.

What this script does not do:
- It does not verify the solver model, because solver expressions are ``Any``.
- It does not check ``mimirheim_helpers`` or tests.
"""

from __future__ import annotations

import argparse
import ast
import contextlib
import json
import re
import sys
from collections import Counter
from functools import cache
from pathlib import Path

import mypy.api

ROOT = Path(__file__).resolve().parents[1]
BASELINE = Path(__file__).resolve().with_name("type_baseline.txt")


@cache
def _source(path: str) -> tuple[list[str], list[tuple[int, int, str]]]:
    """Return the lines of a file and the line range of each function and class.

    The ranges are ordered from the outside in.
    """
    text = (ROOT / path).read_text(encoding="utf-8")
    scopes: list[tuple[int, int, str]] = []

    def visit(parent: ast.AST, prefix: str) -> None:
        for node in ast.iter_child_nodes(parent):
            name = prefix
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                name = f"{prefix}.{node.name}" if prefix else node.name
                scopes.append((node.lineno, node.end_lineno or node.lineno, name))
            visit(node, name)

    visit(ast.parse(text), "")
    return text.split("\n"), scopes


def _entry(error: dict[str, object]) -> str:
    """Return the baseline entry of one mypy error."""
    path, line = str(error["file"]), int(str(error["line"]))
    lines, scopes = _source(path)
    scope = "<module>"
    for first, last, name in scopes:
        if first <= line <= last:
            scope = name
    # Some messages refer to another line, for example that of a first definition.
    message = re.sub(r"\bline \d+", "line N", str(error["message"]))
    return " :: ".join((path, scope, str(error["code"]), message, lines[line - 1].strip()))


def _run_mypy() -> list[dict[str, object]]:
    """Return the errors that mypy finds.

    Raises:
        SystemExit: If mypy could not check the code, for example because of a
            syntax error.
    """
    # mypy resolves the paths in its settings against the current directory.
    with contextlib.chdir(ROOT):
        output, problems, status = mypy.api.run(
            [
                f"--config-file={ROOT / 'pyproject.toml'}",
                f"--cache-dir={ROOT / '.mypy_cache'}",
                "--output=json",
                "--no-error-summary",
            ]
        )
    # 0: no errors, 1: type errors. Anything else means the check did not finish.
    if status not in (0, 1) or problems:
        print(output + problems)
        raise SystemExit(status or 1)
    messages = [json.loads(line) for line in output.splitlines()]
    return [message for message in messages if message["severity"] == "error"]


def main() -> int:
    """Compare the errors with the baseline and return the process exit code."""
    parser = argparse.ArgumentParser(description="Check types against the recorded errors.")
    parser.add_argument(
        "--prune", action="store_true", help="remove entries of fixed errors from the baseline"
    )
    prune = parser.parse_args().prune

    baseline = BASELINE.read_text(encoding="utf-8").splitlines()
    unmatched = Counter(line for line in baseline if line and not line.startswith("#"))
    new: list[dict[str, object]] = []
    for error in _run_mypy():
        entry = _entry(error)
        if unmatched[entry]:
            unmatched[entry] -= 1
        else:
            new.append(error)

    for error in new:
        print(f"{error['file']}:{error['line']}: {error['message']}  [{error['code']}]")

    fixed = list(unmatched.elements())
    if fixed and prune:
        for entry in fixed:
            baseline.remove(entry)
        BASELINE.write_text("".join(f"{line}\n" for line in baseline), encoding="utf-8")
        print(f"Removed {len(fixed)} entries from {BASELINE.name}.")
    elif fixed:
        print(
            f"{len(fixed)} recorded errors no longer occur. If they are fixed, run "
            "'uv run python scripts/type_check.py --prune':"
        )
        print("\n".join(fixed))
    return 1 if new or (fixed and not prune) else 0


if __name__ == "__main__":
    sys.exit(main())
