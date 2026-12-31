"""Tests for scripts/extract_config_docs.py.

The script reads the schema files as text. These tests compare the pages with
the models that pydantic builds from the same files, so a field, default or
bound that the script overlooks is found. The topic page is tested in
``test_contract_snapshot.py``, which has the topics at hand.
"""

import ast
import importlib
import re
from pathlib import Path
from typing import Any, get_args

import extract_config_docs
import pytest
from pydantic import BaseModel
from pydantic_core import PydanticUndefined

from mimirheim.config.schema import MimirheimConfig

_ROOT = Path(__file__).resolve().parents[2]
_TARGETS = extract_config_docs._build_targets(_ROOT, Path("unused"))

_SECTION = re.compile(r"^## `(\w+)`$", re.MULTILINE)
_CELL = re.compile(r"(?<!\\)\|")


def _sections(page: str) -> dict[str, dict[str, list[str]]]:
    """Return the table rows of a page: class name, field name, remaining cells."""
    parts = _SECTION.split(page)[1:]
    sections = {}
    for name, text in zip(parts[::2], parts[1::2], strict=True):
        rows = [_CELL.split(line)[1:-1] for line in text.splitlines() if line.startswith("| `")]
        sections[name] = {row[0].strip(" `"): [cell.strip() for cell in row[1:]] for row in rows}
    return sections


def _text_of(page: str, name: str) -> str:
    """Return the section of a page about one class."""
    parts = _SECTION.split(page)
    return parts[parts.index(name) + 1]


def _page(target: extract_config_docs.Target) -> str:
    classes = extract_config_docs.extract_classes(target.source_path.read_text(encoding="utf-8"))
    return extract_config_docs.render_page(target.title, target.intro, classes, target.root_class)


def _models_in(annotation: Any) -> list[type[BaseModel]]:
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


@pytest.mark.parametrize("target", _TARGETS, ids=lambda target: target.key)
def test_every_page_lists_the_fields_that_pydantic_uses(
    target: extract_config_docs.Target,
) -> None:
    if target.key == "mimirheim":
        name = "mimirheim.config.schema"
    else:
        name = f"{target.source_path.parent.name}.config"
    module = importlib.import_module(name)
    models = {
        name: value
        for name, value in vars(module).items()
        if isinstance(value, type)
        and issubclass(value, BaseModel)
        and value.__module__ == module.__name__
    }
    page = _page(target)
    sections = _sections(page)
    assert set(sections) == set(models)
    for name, model in models.items():
        rows = sections[name]
        own_fields = set(model.model_fields) & set(model.__annotations__)
        assert set(rows) == own_fields, name
        inherited = set(model.model_fields) - own_fields
        assert bool(inherited) == ("It also has the fields of" in _text_of(page, name)), name
        for field_name in own_fields:
            field = model.model_fields[field_name]
            type_cell, default_cell, description = rows[field_name]
            place = f"{name}.{field_name}"
            assert ("required" in default_cell) == field.is_required(), place
            if field.default is not PydanticUndefined and not field.is_required():
                assert ast.literal_eval(default_cell.strip("`")) == field.default, place
            for bound in field.metadata:
                for attribute, sign in extract_config_docs._BOUNDS.items():
                    if (value := getattr(bound, attribute, None)) is not None:
                        assert sign in type_cell and str(value) in type_cell, place
            expected = " ".join((field.description or "").split())
            assert " ".join(description.replace("\\|", "|").split()) == expected, place


def test_the_mimirheim_page_says_where_each_field_goes() -> None:
    page = _page(next(target for target in _TARGETS if target.key == "mimirheim"))
    parts = _SECTION.split(page)[1:]
    rows = _sections(page)
    listed = set()
    for name, text in zip(parts[::2], parts[1::2], strict=True):
        location = re.search(r"^Location: (.*)$", text, re.MULTILINE)
        assert location, f"{name} is not used anywhere"
        for path in re.findall(r"`([^`]+)`", location[1]) or [""]:
            plain = path.replace(".{name}", "").replace("[]", "")
            listed |= {f"{plain}.{field}".lstrip(".") for field in rows[name]}
    assert len(listed) > 150
    assert listed == _schema_paths(MimirheimConfig)


def test_pages_are_written_below_the_given_directory(tmp_path: Path) -> None:
    assert extract_config_docs.main(["--only", "scheduler", "--output", str(tmp_path)]) == 0
    assert [file.name for file in (tmp_path / "Reference").iterdir()] == ["Config-Scheduler.md"]
    assert extract_config_docs.main(["--only", "unknown", "--output", str(tmp_path)]) == 1


def test_a_pipe_in_a_type_does_not_end_the_table_cell() -> None:
    source = 'class A(BaseModel):\n    x: int | None = Field(default=None, description="a | b")\n'
    page = extract_config_docs.render_page("t", "", extract_config_docs.extract_classes(source))
    assert "| `x` | `int \\| None` | `None` | a \\| b |" in page
