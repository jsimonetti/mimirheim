"""Removing settings from the text of a configuration file, with all other comments kept.

The user empties a field in the Config Editor, and the Config Owner removes the
setting from its file (ADR-0018). ``atomic_write`` calls this module.

ruamel.yaml keeps the comment above a setting with the setting before it, so
deleting a setting there also deletes the comment of the next one. This module
therefore cuts the lines of the setting from the text. Text that has no lines of
its own for the setting, such as ``{a: 1, b: 2}``, is left to ruamel.yaml. The
result is always read again and compared with what it must be.

What this module does not do:
- It does not decide whether a setting may go. ``config_service`` does that.
- It does not read or write files.
"""

from __future__ import annotations

import io
import re
from collections import Counter
from collections.abc import Iterable, Sequence
from typing import Any

import yaml
from ruamel.yaml import YAML
from ruamel.yaml.error import YAMLError as RoundTripError

# Stands for "there is no such setting", because None is a value in YAML.
MISSING = object()


class SettingNotRemovableError(Exception):
    """A setting cannot be removed without changing something else in the file.

    The message names the setting and never its value.
    """


def find_setting(settings: Any, path: Sequence[str]) -> Any:
    """Return the value at ``path``, or ``MISSING``.

    Args:
        settings: Nested settings, as read from a file.
        path: The names from the top level to the setting.
    """
    for name in path:
        if not isinstance(settings, dict) or name not in settings:
            return MISSING
        settings = settings[name]
    return settings


def settings_without(settings: dict[str, Any], path: Sequence[str]) -> dict[str, Any]:
    """Return ``settings`` without the setting at ``path``. The input does not change.

    Args:
        settings: Nested settings that have a setting at ``path``.
        path: The names from the top level to the setting.
    """
    name, *deeper = path
    copy = dict(settings)
    if deeper:
        copy[name] = settings_without(settings[name], deeper)
    else:
        del copy[name]
    return copy


def document_without(document: Any, paths: Iterable[Sequence[str]], round_trip: YAML) -> Any:
    """Return a ruamel.yaml document without the settings at ``paths``.

    The comment on the line of a removed setting goes with it, and so do
    comments between the entries of a removed list or section. All other
    comments stay, also the ones on the lines above the setting: they can be a
    heading for more than one setting. A section that loses its last setting
    stays as ``{}``.

    Args:
        document: The document, as ruamel.yaml read it.
        paths: The settings to remove. One that is not there is skipped.
        round_trip: The ruamel.yaml instance that reads and writes the file.

    Returns:
        The new document.

    Raises:
        SettingNotRemovableError: If a setting cannot be removed without
            changing another setting or losing another comment.
    """
    text = dump_text(document, round_trip)
    for path in paths:
        text = text_without(text, path, round_trip)
    return load_text(text, round_trip)


def text_without(text: str, path: Sequence[str], round_trip: YAML) -> str:
    """Return the text of a file without the setting at ``path``. See ``document_without``.

    Args:
        text: The text, in the layout that ruamel.yaml writes.
        path: The setting to remove. If it is not there, nothing changes.
        round_trip: The ruamel.yaml instance that reads and writes the file.

    Raises:
        SettingNotRemovableError: See ``document_without``.
    """
    settings = yaml.safe_load(text) or {}
    if find_setting(settings, path) is MISSING:
        return text
    wanted = comparable(settings_without(settings, path))
    candidate = _cut_lines(text, path)
    if candidate is None:
        candidate = _delete_key(text, path, round_trip)
    if candidate is None or content(candidate) != wanted:
        raise SettingNotRemovableError(
            f"{'.'.join(path)}: This setting is linked to another part of the file, so it "
            "cannot be removed here. Remove it by hand. Nothing was saved."
        )
    return candidate


def load_text(text: str, round_trip: YAML) -> Any:
    """Return the ruamel.yaml document for the text of a file.

    Args:
        text: The text, which can have only comments left.
        round_trip: The ruamel.yaml instance that reads and writes the file.
    """
    if yaml.safe_load(text) is None:
        # Only comments are left. ruamel.yaml keeps them only if there is a value.
        text += "{}\n"
    return round_trip.load(text)


def dump_text(document: Any, round_trip: YAML) -> str:
    """Return the text that ruamel.yaml writes for a document.

    Args:
        document: The document, as ruamel.yaml read it.
        round_trip: The ruamel.yaml instance that reads and writes the file.
    """
    stream = io.StringIO()
    round_trip.dump(document, stream)
    return stream.getvalue()


def comparable(settings: dict[str, Any]) -> str:
    """Return settings in a form to compare. It tells 1 from True and can hold NaN.

    Args:
        settings: Nested settings, as read from a file.
    """
    return repr(settings)


def content(text: str) -> str | None:
    """Return the settings in the text of a file in a form to compare, or None if it is not valid.

    Args:
        text: The text of the file.
    """
    try:
        return comparable(yaml.safe_load(text) or {})
    except yaml.YAMLError:
        return None


def _cut_lines(text: str, path: Sequence[str]) -> str | None:
    """Return ``text`` without the lines of a setting, or None if it has no lines of its own."""
    section: Any = yaml.compose(text, Loader=yaml.SafeLoader)
    section_key = key = value = None
    for name in path:
        if not isinstance(section, yaml.MappingNode) or section.flow_style:
            return None
        matches = [pair for pair in section.value if pair[0].value == name]
        if len(matches) != 1:
            return None
        section_key, parent = key, section
        key, value = matches[0]
        section = value
    assert key is not None

    lines = text.split("\n")
    first, last = key.start_mark.line, max(key.end_mark.line, last_line(value))
    if len(parent.value) == 1 and section_key is not None:
        # `section:` without anything below it would have no value.
        place = section_key.end_mark
        line = lines[place.line]
        lines[place.line] = re.sub(r"^\s*:", ": {}", line[place.column :], count=1)
        lines[place.line] = line[: place.column] + lines[place.line]
    return "\n".join(lines[:first] + lines[last + 1 :])


def last_line(node: Any) -> int:
    """Return the last line with content of a value.

    The end that PyYAML gives for a list or section below its name is where the
    next setting starts, after the comments in between.

    Args:
        node: The value, as ``yaml.compose`` returns it.
    """
    if isinstance(node, yaml.CollectionNode) and not node.flow_style:
        children = node.value if isinstance(node, yaml.SequenceNode) else [n for pair in node.value for n in pair]
        return max([node.start_mark.line, *map(last_line, children)])
    # A text block with `|` ends at the start of the line after it.
    ends_before = isinstance(node, yaml.ScalarNode) and node.style in ("|", ">")
    line: int = node.end_mark.line
    return line - 1 if ends_before and node.end_mark.column == 0 else line


def _delete_key(text: str, path: Sequence[str], round_trip: YAML) -> str | None:
    """Return ``text`` after ruamel.yaml deleted the setting, or None if that loses a comment."""
    try:
        document = round_trip.load(text)
        section = document
        for name in path[:-1]:
            section = section[name]
        del section[path[-1]]
        candidate = dump_text(document, round_trip)
    except (RoundTripError, KeyError):
        # KeyError: the setting comes from another section, through `<<`.
        return None
    return None if _comment_lines(text) - _comment_lines(candidate) else candidate


def _comment_lines(text: str) -> Counter[str]:
    return Counter(line.strip() for line in text.split("\n") if line.lstrip().startswith("#"))
