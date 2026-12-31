"""What README.md says about the configuration must match the config schema.

The schema rejects unknown fields, so a field that exists only in the README
gives a user who copies it an invalid configuration. README.md section 9 links
each section to its reference in the wiki, which is generated from the schema.

What this module does not check:
- The generated reference. See ``scripts/tests/test_extract_config_docs.py``.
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


def test_every_config_path_mentioned_in_the_readme_exists() -> None:
    mentioned = set(_mentioned_paths(_README))
    assert mentioned, "No config paths were recognised in the README."
    assert sorted(path for path in mentioned if not _exists(path)) == []


def test_every_section_links_to_its_reference() -> None:
    """The wiki page has one heading per schema class, which gives the anchor."""
    rows = re.findall(
        r"^\| `(\w+)(?:\.\{name\})?` \| \[(\w+)\]\(\S+/wiki/Config-Mimirheim#(\w+)\) \|",
        _README,
        re.MULTILINE,
    )
    assert {section for section, _, _ in rows} == set(MimirheimConfig.model_fields)
    for section, name, anchor in rows:
        models = _models_in(MimirheimConfig.model_fields[section].annotation)
        assert [model.__name__ for model in models] == [name]
        assert anchor == name.lower()


def test_the_readme_does_not_repeat_the_field_tables() -> None:
    assert "| Field |" not in _README
    assert "| Config field |" not in _README


@pytest.mark.parametrize("name", ["mimirheim/config/example.yaml", "README.md minimal example"])
def test_example_config_validates(name: str) -> None:
    if name.endswith(".yaml"):
        text = (_ROOT / name).read_text(encoding="utf-8")
    else:
        text = _README.split("### Minimal example", 1)[1].split("```yaml\n", 1)[1].split("```", 1)[0]
    MimirheimConfig.model_validate(yaml.safe_load(text))
