"""Check that each rule in a spec has a test, and that no test names an unknown rule.

``scripts/check.py`` runs this as one of its steps. It prints one line per
problem, and nothing when there are none. It can also be run on its own::

    uv run python scripts/spec_rules.py [ROOT]

A spec is a Markdown file in ``docs/specs/`` or ``<package>/docs/specs/``. Its
only tables are tables of rules, with one rule per row::

    | ID | Rule | Source |
    |---|---|---|
    | EV-01 | A car that is not plugged in does not charge. | README, "EV charger" |

A test names the rule that it protects with a marker, also on one parameter set::

    @pytest.mark.rule("EV-01")
    def test_a_car_that_is_not_plugged_in_does_not_charge() -> None:

The rules in ``tests/validator`` share these IDs. Once a spec uses a prefix such
as ``EV``, each validator rule with that prefix must be in a spec too.

What this script does not do:
- It does not know whether a test fails when its rule is broken. Break the rule
  in the code to find out.
- It does not run or import tests. It reads markers with ``ast``, so a test that
  is skipped or expected to fail counts as well. Benchmarks do not count,
  because the check command does not run them.
"""

from __future__ import annotations

import ast
import re
import sys
from collections.abc import Iterator
from pathlib import Path

_ID = re.compile(r"[A-Z]+-\d\d")
_TEST_DIRECTORIES = ("tests", "scripts", "mimirheim_helpers", "mimirheim_shared")
_BENCHMARKS = "tests/benchmarks"


def _spec_rows(file: Path) -> Iterator[tuple[int, list[str]]]:
    """Yield the line number and the cells of each table row that is not a heading."""
    for number, line in enumerate(file.read_text(encoding="utf-8").splitlines(), 1):
        if line.startswith("|"):
            cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
            if cells[0] != "ID" and not re.fullmatch(r":?-+:?", cells[0]):
                yield number, cells


def _read_specs(root: Path) -> tuple[dict[str, str], list[str]]:
    """Return the place of each rule by ID, and the problems in the specs."""
    places: dict[str, str] = {}
    problems = []
    for file in sorted([*root.glob("docs/specs/*.md"), *root.glob("*/docs/specs/*.md")]):
        path = file.relative_to(root).as_posix()
        rows = list(_spec_rows(file))
        if not rows:
            problems.append(f"{path}:1: no rules found")
        for number, cells in rows:
            if len(cells) != 3 or not all(cells) or not _ID.fullmatch(cells[0]):
                problems.append(
                    f"{path}:{number}: a rule needs an ID such as EV-03, a text and a source"
                )
            elif cells[0] in places:
                problems.append(f"{path}:{number}: {cells[0]} is also in {places[cells[0]]}")
            else:
                places[cells[0]] = f"{path}:{number}"
    return places, problems


def _decorator_ids(file: Path, name: str, functions: str = "") -> Iterator[tuple[int, str | None]]:
    """Yield the line and the argument of each call to ``name`` in a decorator.

    Args:
        file: The Python file to read.
        name: The called name as it is written, such as ``pytest.mark.rule``.
        functions: Only look at functions whose name starts with this.

    Yields:
        The argument, or None when it is not a single string.
    """
    source = file.read_text(encoding="utf-8")
    if f"{name}(" not in source:
        return
    for function in ast.walk(ast.parse(source, filename=str(file))):
        if not isinstance(function, ast.FunctionDef | ast.AsyncFunctionDef):
            continue
        if not function.name.startswith(functions):
            continue
        for node in (node for d in function.decorator_list for node in ast.walk(d)):
            if isinstance(node, ast.Call) and ast.unparse(node.func) == name:
                match node.args, node.keywords:
                    case [ast.Constant(value=str(rule))], []:
                        yield node.lineno, rule
                    case _:
                        yield node.lineno, None


def _test_files(root: Path) -> list[Path]:
    """Return the test files that the check command runs."""
    files = {
        file
        for directory in _TEST_DIRECTORIES
        for pattern in ("test_*.py", "*_test.py")
        for file in (root / directory).rglob(pattern)
    }
    return sorted(file for file in files if not file.is_relative_to(root / _BENCHMARKS))


def find_problems(root: Path) -> list[str]:
    """Return one line for each problem in the specs, the tests and the validator.

    Args:
        root: Repository root to check.
    """
    places, problems = _read_specs(root)
    tested = set()
    for file in _test_files(root):
        for line, rule in _decorator_ids(file, "pytest.mark.rule", "test"):
            place = f"{file.relative_to(root).as_posix()}:{line}"
            if rule is None:
                problems.append(f"{place}: write the rule ID as one string")
            elif rule not in places:
                problems.append(f"{place}: {rule} is in no spec")
            else:
                tested.add(rule)
    prefixes = {rule.split("-")[0] for rule in places}
    for file in sorted((root / "tests/validator/rules").glob("*.py")):
        for line, rule in _decorator_ids(file, "rule"):
            if rule and rule.split("-")[0] in prefixes and rule not in places:
                place = f"{file.relative_to(root).as_posix()}:{line}"
                problems.append(f"{place}: {rule} is in no spec")
    problems += [
        f"{place}: no test is marked with {rule}"
        for rule, place in places.items()
        if rule not in tested
    ]
    return problems


def main() -> int:
    """Print all problems and return the process exit code."""
    root = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(__file__).resolve().parents[1]
    problems = find_problems(root)
    for problem in problems:
        print(problem)
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
