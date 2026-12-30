"""Check that no package imports from a package it must stay independent of.

``scripts/check.py`` runs this as one of its steps. It prints one line per
forbidden import, naming the file, the line and the rule, and prints nothing
when all rules hold. It can also be run on its own::

    uv run python scripts/import_boundaries.py [ROOT]

The rules are in ``RULES``. An import that breaks a rule today and is accepted
for now is recorded there as an exception. An exception that no longer matches
any import is an error, so the list cannot go stale.

What this script does not do:
- It does not import the code it checks. It reads import statements with
  ``ast``, including those inside functions and ``TYPE_CHECKING`` blocks.
- It does not see imports made through ``importlib``.
- It does not follow chains: only the direct imports of a file count.
"""

from __future__ import annotations

import ast
import sys
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path


@dataclass(frozen=True)
class Rule:
    """One import boundary.

    Attributes:
        name: Short identifier, printed with every violation.
        source: Directory whose Python files the rule covers, relative to the
            repository root. Directories named ``tests`` are skipped.
        forbidden: Modules these files must not import, submodules included.
        exceptions: Accepted imports, as a file path mapped to the modules that
            file may import, submodules included.
    """

    name: str
    source: str
    forbidden: tuple[str, ...]
    exceptions: dict[str, tuple[str, ...]] = field(default_factory=dict)


RULES = (
    Rule("devices-not-io", "mimirheim/devices", ("mimirheim.io",)),
    Rule("config-not-core-or-io", "mimirheim/config", ("mimirheim.core", "mimirheim.io")),
    Rule(
        "config-not-helpers",
        "mimirheim/config",
        ("helper_common",),
        exceptions={"mimirheim/config/schema.py": ("helper_common.topics",)},
    ),
    Rule(
        "core-not-devices",
        "mimirheim/core",
        ("mimirheim.devices",),
        exceptions={
            "mimirheim/core/control_arbitration.py": ("mimirheim.devices.derating",),
            # The model builder creates every device, so it may import them all.
            "mimirheim/core/model_builder.py": ("mimirheim.devices",),
            "mimirheim/core/objective.py": ("mimirheim.devices.grid",),
            "mimirheim/core/readiness.py": ("mimirheim.devices.ev",),
        },
    ),
    Rule("helpers-not-core", "mimirheim_helpers", ("mimirheim",)),
)


def _within(module: str, parents: tuple[str, ...]) -> str | None:
    """Return the entry of ``parents`` that is ``module`` or contains it."""
    return next((p for p in parents if module == p or module.startswith(p + ".")), None)


def _imports(tree: ast.Module, package: list[str]) -> Iterator[tuple[int, str]]:
    """Yield the line and full dotted name of everything a file imports.

    ``from a import b`` yields ``a.b``, because ``b`` can be a submodule.

    Args:
        tree: The parsed file.
        package: Dotted path of the directory holding the file, split at the
            dots. Relative imports are resolved against it.
    """
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                yield node.lineno, alias.name
        elif isinstance(node, ast.ImportFrom):
            base = package[: len(package) - node.level + 1] if node.level else []
            base = base + ([node.module] if node.module else [])
            for alias in node.names:
                yield node.lineno, ".".join([*base, alias.name])


def find_violations(root: Path) -> list[str]:
    """Return one line for each broken rule and each unused exception.

    Args:
        root: Repository root to check.
    """
    found: list[str] = []
    for rule in RULES:
        unused = {(path, module) for path, modules in rule.exceptions.items() for module in modules}
        for file in sorted((root / rule.source).rglob("*.py")):
            relative = file.relative_to(root)
            if "tests" in relative.parts:
                continue
            path = relative.as_posix()
            tree = ast.parse(file.read_text(encoding="utf-8"), filename=path)
            reported: set[int] = set()
            for line, module in _imports(tree, list(relative.parent.parts)):
                if _within(module, rule.forbidden) is None:
                    continue
                accepted = _within(module, rule.exceptions.get(path, ()))
                if accepted is not None:
                    unused.discard((path, accepted))
                elif line not in reported:
                    reported.add(line)
                    found.append(
                        f"{path}:{line}: {rule.name}: {rule.source} must not import {module}"
                    )
        found.extend(
            f"{path}: {rule.name}: no longer imports {module}; remove the exception from "
            "scripts/import_boundaries.py"
            for path, module in sorted(unused)
        )
    return found


def main() -> int:
    """Print all violations and return the process exit code."""
    root = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(__file__).resolve().parents[1]
    violations = find_violations(root)
    for violation in violations:
        print(violation)
    return 1 if violations else 0


if __name__ == "__main__":
    sys.exit(main())
