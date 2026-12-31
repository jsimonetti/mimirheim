"""Renaming entries of a Named Collection, with their settings and comments.

The user renames a device in the Config Editor. The values of the page are not
enough to write the device under its new name, because the page does not send
every setting. The Config Editor therefore says which entry it was, and the
Config Owner first gives the entries in its file their new names (ADR-0019).
The values of the page are written after that, as for any other entry.

As in ``remove_settings``, the names are changed in the text, so that all
comments stay where they are. The result is read again and compared with what it
must be.

What this module does not do:
- It does not decide whether a request is allowed to rename. ``config_service``
  does that.
- It does not read or write files.
"""

from __future__ import annotations

import json
import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

import yaml
from ruamel.yaml import YAML

from mimirheim_shared.remove_settings import (
    SettingNotRemovableError,
    comparable,
    content,
    dump_text,
    find_setting,
    load_text,
    text_without,
)

# The path of an entry with its new name, and its name in the file. None if the
# entry is new and only has the same name as one in the file.
Rename = tuple[Sequence[str], str | None]


class EntryNotRenamableError(Exception):
    """An entry cannot get its new name without losing or mixing up settings.

    The message names the entry and none of its values.
    """


@dataclass
class _Collection:
    """The new names in one collection."""

    path: list[str]
    new_names: dict[str, str] = field(default_factory=dict)  # by the name in the file
    taken: set[str] = field(default_factory=set)  # names that belong to another entry now

    @property
    def dropped(self) -> set[str]:
        """The names in the file of which the entry goes, because its name is taken."""
        return self.taken - set(self.new_names)


def settings_renamed(settings: dict[str, Any], renames: Sequence[Rename]) -> dict[str, Any]:
    """Return ``settings`` with entries under their new names. The input does not change.

    An entry of which another one takes the name is left out, unless it gets a
    new name itself. Two entries can thus swap names.

    Args:
        settings: Nested settings, as read from a file.
        renames: The entries with a new name. The path of an entry in a renamed
            entry has the new name of the outer one.

    Raises:
        EntryNotRenamableError: If an entry is not in ``settings``, or if two
            entries were the same one.
    """
    for collection in _by_collection(renames):
        settings = _with_new_names(settings, collection)
    return settings


def document_renamed(document: Any, renames: Sequence[Rename], round_trip: YAML) -> Any:
    """Return a ruamel.yaml document with entries under their new names.

    The comments in a renamed entry and on its lines go with it. The comments on
    the lines above an entry stay where they are, also if that entry goes.

    Args:
        document: The document, as ruamel.yaml read it.
        renames: See ``settings_renamed``.
        round_trip: The ruamel.yaml instance that reads and writes the file.

    Raises:
        EntryNotRenamableError: See ``settings_renamed``. Also if an entry shares
            text with another part of the file.
    """
    text = dump_text(document, round_trip)
    for collection in _by_collection(renames):
        wanted = _with_new_names(yaml.safe_load(text) or {}, collection)
        candidate: str | None = text
        try:
            for name in sorted(collection.dropped):
                text = text_without(text, [*collection.path, name], round_trip)
            candidate = _replace_names(text, collection)
        except SettingNotRemovableError:
            candidate = None
        if candidate is None or content(candidate) != comparable(wanted):
            names = ", ".join(".".join([*collection.path, name]) for name in sorted(collection.taken))
            raise EntryNotRenamableError(
                f"{names}: An entry is linked to another part of the file, so it cannot get another "
                "name here. Rename it by hand. Nothing was saved."
            )
        text = candidate
    return load_text(text, round_trip)


def _by_collection(renames: Sequence[Rename]) -> list[_Collection]:
    """Group the renames, with the outer collections first."""
    collections: dict[tuple[str, ...], _Collection] = {}
    for path, was in sorted(renames, key=lambda rename: len(rename[0])):
        *parent, name = path
        collection = collections.setdefault(tuple(parent), _Collection(parent))
        if was in collection.new_names or name in collection.taken:
            raise EntryNotRenamableError(
                f"{'.'.join(path)}: The request gives an entry two names. Nothing was saved."
            )
        collection.taken.add(name)
        if was is not None:
            collection.new_names[was] = name
    return list(collections.values())


def _with_new_names(settings: dict[str, Any], collection: _Collection) -> dict[str, Any]:
    entries = find_setting(settings, collection.path)
    if not isinstance(entries, dict):
        entries = {}
    for was, name in collection.new_names.items():
        if was not in entries:
            raise EntryNotRenamableError(
                f"{'.'.join([*collection.path, name])}: The file no longer has the entry {was}, so its "
                "settings cannot be kept. Nothing was saved. Reload this page and try again."
            )
    if not entries:
        return settings
    renamed = {
        collection.new_names.get(name, name): entry
        for name, entry in entries.items()
        if name not in collection.dropped
    }
    return _with_value(settings, collection.path, renamed)


def _with_value(settings: dict[str, Any], path: Sequence[str], value: Any) -> dict[str, Any]:
    """Return a copy of ``settings`` with another value for a setting that it has."""
    name, *deeper = path
    return settings | {name: _with_value(settings[name], deeper, value) if deeper else value}


def _replace_names(text: str, collection: _Collection) -> str:
    """Return ``text`` with new names for the entries of a collection."""
    node: Any = yaml.compose(text, Loader=yaml.SafeLoader)
    for name in collection.path:
        pairs = node.value if isinstance(node, yaml.MappingNode) else []
        node = next((value for key, value in pairs if key.value == name), None)
    if not isinstance(node, yaml.MappingNode):
        return text
    # From the last to the first, so that the places in the text stay right.
    for key, _ in reversed(node.value):
        if key.value in collection.new_names:
            new_name = _as_yaml(collection.new_names[key.value])
            text = text[: key.start_mark.index] + new_name + text[key.end_mark.index :]
    return text


def _as_yaml(name: str) -> str:
    """Return a name as it is written before the colon."""
    if re.fullmatch(r"[^\W\d][\w-]*", name) and yaml.safe_load(name) == name:
        return name
    # Every JSON text is also a YAML text with double quotes.
    return json.dumps(name, ensure_ascii=False)
