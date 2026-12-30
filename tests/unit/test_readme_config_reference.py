"""The configuration reference in README.md must match the config schema.

README.md section 9 lists every configuration field in tables. The schema
rejects unknown fields, so a field that exists only in the README gives a user
who copies it an invalid configuration.

A table is read when its first column is called ``Field``. Its fields belong to
the section named in the ``####`` heading above it. A ``#####`` heading that
names a field, such as ``building_thermal``, moves the table one level down.

What this module does not check:
- Types, defaults and descriptions in the tables.
- The wiki, which is a separate repository.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any, get_args

import pytest
import yaml
from pydantic import BaseModel

from mimirheim.config.schema import MimirheimConfig

_ROOT = Path(__file__).resolve().parents[2]
_README = (_ROOT / "README.md").read_text(encoding="utf-8")


def _models_in(annotation: Any) -> list[type[BaseModel]]:
    """Return the config models that a field annotation refers to."""
    if isinstance(annotation, type) and issubclass(annotation, BaseModel):
        return [annotation]
    return [model for arg in get_args(annotation) for model in _models_in(arg)]


def _schema_paths(model: type[BaseModel], prefix: str = "") -> set[str]:
    """Return the dotted path of every field, without device names."""
    paths = set()
    for name, field in model.model_fields.items():
        paths.add(prefix + name)
        for child in _models_in(field.annotation):
            paths |= _schema_paths(child, f"{prefix}{name}.")
    return paths


_SCHEMA_PATHS = _schema_paths(MimirheimConfig)


def _is_group(path: str) -> bool:
    """Return whether a path only holds other fields, such as ``outputs``."""
    return any(other.startswith(f"{path}.") for other in _SCHEMA_PATHS)


def _listed_paths(markdown: str) -> Iterator[str]:
    """Yield the path of every field in the ``Field`` tables of the reference."""
    reference = markdown.split("### Full reference", 1)[1].split("\n### ", 1)[0]
    section = ""
    parents = [""]
    in_table = False
    for line in reference.splitlines():
        if heading := re.match(r"(#{4,5}) (.*)", line):
            names = re.findall(r"`([\w.]+)`", heading[2])
            if heading[1] == "####":
                section = names[0] if names else ""
                parents = [f"{section}."]
            else:
                parents = [f"{section}.{name}." for name in names]
        elif not line.startswith("|"):
            in_table = False
        elif line.startswith("| Field |"):
            in_table = True
        elif in_table and (cell := re.match(r"\| `([\w.]+)`", line)):
            yield from (parent + cell[1] for parent in parents)


def _mentioned_paths(markdown: str) -> Iterator[str]:
    """Yield config paths in running text, such as ``batteries.*.inputs.soc``."""
    for path in re.findall(r"`\{?([a-z_]+(?:\.(?:\*|\{name\}|[a-z_]+))+)\}?`", markdown):
        parts = [part for part in path.split(".") if part not in ("*", "{name}")]
        if parts[0] in MimirheimConfig.model_fields or parts[0] == "capabilities":
            yield ".".join(parts)


def _exists(path: str) -> bool:
    """Return whether a mentioned path is a field.

    Inside a device section the README writes ``inputs.soc.topic`` without the
    section name, so a path may also be the end of a longer one.
    """
    return any(known == path or known.endswith(f".{path}") for known in _SCHEMA_PATHS)


def test_every_field_in_the_readme_exists_in_the_schema() -> None:
    listed = set(_listed_paths(_README))
    assert len(listed) > 100, "The README's field tables were not recognised."
    assert sorted(listed - _SCHEMA_PATHS) == []


def test_every_config_path_mentioned_in_the_readme_exists() -> None:
    mentioned = set(_mentioned_paths(_README))
    assert mentioned, "No config paths were recognised in the README."
    assert sorted(path for path in mentioned if not _exists(path)) == []


def test_every_schema_field_is_listed_in_the_readme() -> None:
    listed = set(_listed_paths(_README))
    # A list of objects or an optional object may have a row of its own as well
    # as rows for its fields; only the fields themselves are required.
    required = {path for path in _SCHEMA_PATHS if not _is_group(path)}
    assert sorted(required - listed) == []


def test_unknown_field_in_a_table_is_reported() -> None:
    markdown = (
        "### Full reference\n\n#### `batteries` (dict)\n\n"
        "| Field | Type |\n|---|---|\n| `capacity_kwh` | float |\n| `bogus` | float |\n\n"
        "##### `inputs`\n\n| Field | Type |\n|---|---|\n| `soc.bogus` | float |\n"
    )
    assert set(_listed_paths(markdown)) - _SCHEMA_PATHS == {
        "batteries.bogus",
        "batteries.inputs.soc.bogus",
    }


@pytest.mark.parametrize("name", ["mimirheim/config/example.yaml", "README.md minimal example"])
def test_example_config_validates(name: str) -> None:
    if name.endswith(".yaml"):
        text = (_ROOT / name).read_text(encoding="utf-8")
    else:
        text = _README.split("### Minimal example", 1)[1].split("```yaml\n", 1)[1].split("```", 1)[0]
    MimirheimConfig.model_validate(yaml.safe_load(text))
