"""Writing lists into the text of a configuration file, with their comments kept.

ruamel.yaml keeps a comment with the value before it. If a list gets another
value there, the comments in the list are lost, and so is the comment above the
setting after it. A setting that is added at the end of a section ends up below
that comment. This module therefore makes these two changes in the text, before
``atomic_write`` writes all other values (ADR-0015).

An entry of a list has no name, so the entries before and after are matched:

1. Entries with the same values are the same entry, also in another place.
2. If between two of those as many entries went as came, these were changed.
3. All others were removed or added.

A comment never decides about a setting. Every change is read again and compared
with what it must be. If it differs, the change is not made here, and
``atomic_write`` writes the value without the comments.

What this module does not do:
- It does not validate, and it does not decide which values are written.
- It does not read or write files.
"""

from __future__ import annotations

import copy
import math
import re
from collections.abc import Callable, Iterator, Sequence
from typing import Any

import yaml
from ruamel.yaml import YAML

from mimirheim_shared.remove_settings import MISSING, dump_text, last_line, load_text

# A piece of text between two places, and what comes there instead.
_Edit = tuple[int, int, str]

# The path of a list with its new value, or of a section with its new settings.
_Change = tuple[list[str], Any]


class _NoPlaceError(Exception):
    """The text has no place of its own for a change, for example in ``{a: 1}``."""


def document_with_lists(document: Any, values: dict[str, Any], round_trip: YAML) -> tuple[Any, dict[str, Any]]:
    """Write the lists in ``values``, and settings that a section does not have yet.

    Args:
        document: The document, as ruamel.yaml read it.
        values: The values to write, nested like the document.
        round_trip: The ruamel.yaml instance that reads and writes the file.

    Returns:
        The new document, and the values that still have to be written. These are
        ``values`` without the lists that are in the document now. No entry of a
        collection is left out, because that would mean that it was removed. If
        there is nothing to do here, it is the same document.
    """
    if next(_changes(document, values, []), None) is None:
        return document, values
    text = _text_of(document, round_trip)
    settings = read_settings(text)
    if settings is MISSING:
        # Rare: ruamel.yaml writes some texts in a way that PyYAML does not accept.
        return document, values
    text, _, written = _write(text, settings, list(_changes(settings, values, [])))
    if not written:
        return document, values
    return load_text(text, round_trip), _without(values, written)


def _write(
    text: str, settings: dict[str, Any], changes: list[_Change]
) -> tuple[str, dict[str, Any], list[list[str]]]:
    """Make the changes in the text. Leave out the ones that give a wrong result.

    All changes are tried at once, because reading a file takes long. If the
    result is wrong, each half is tried by itself.

    Returns:
        The new text, the settings in it, and the paths of the values that it has now.
    """
    wanted = settings
    for path, value in changes:
        wanted = _with_values(wanted, path, value)
    for change in (_edits, _new_list):
        if (candidate := _changed(text, changes, change)) is not None and _is_same(read_settings(candidate), wanted):
            written = [[*path, name] for path, value in changes if isinstance(value, dict) for name in value]
            return candidate, wanted, written + [path for path, value in changes if isinstance(value, list)]
        if len(changes) > 1:
            break
    else:
        return text, settings, []
    middle = len(changes) // 2
    text, settings, first = _write(text, settings, changes[:middle])
    text, settings, second = _write(text, settings, changes[middle:])
    return text, settings, first + second


def _changes(settings: Any, values: dict[str, Any], path: list[str]) -> Iterator[_Change]:
    """Yield each list with its path, and for each section the settings that it does not have."""
    missing = {name: value for name, value in values.items() if name not in settings}
    if missing and settings and path:
        # The top level is left out: no other section comes after it.
        yield path, missing
    for name, value in values.items():
        before = settings.get(name)
        if isinstance(before, list) and isinstance(value, list):
            yield [*path, name], value
        elif isinstance(before, dict) and isinstance(value, dict):
            yield from _changes(before, value, [*path, name])


def _with_values(settings: Any, path: Sequence[str], value: Any) -> Any:
    """Return a copy of ``settings`` with a list, or with more settings in a section."""
    if not path:
        return {**settings, **value} if isinstance(value, dict) else value
    name, *deeper = path
    return {**settings, name: _with_values(settings[name], deeper, value)}


def _without(values: dict[str, Any], written: list[list[str]]) -> dict[str, Any]:
    """Return ``values`` without the lists at or below the paths in ``written``."""
    result = {}
    for name, value in values.items():
        below = [path[1:] for path in written if path[0] == name]
        if isinstance(value, dict):
            # An empty path stands for the section itself, with all that is in it.
            result[name] = _without(value, [[key] for key in value] if [] in below else below)
        elif not (isinstance(value, list) and below):
            result[name] = value
    return result


def has_settings(document: Any, settings: dict[str, Any], round_trip: YAML) -> bool:
    """Return whether a program reads ``settings`` from a document, with the same types.

    Args:
        document: A document of ruamel.yaml.
        settings: The settings that it must have.
        round_trip: The ruamel.yaml instance that reads and writes the file.
    """
    return _is_same(read_settings(_text_of(document, round_trip)), settings)


def _text_of(document: Any, round_trip: YAML) -> str:
    """Return the text of a document that is written again later.

    ruamel.yaml changes the comments in a document while it writes it. The second
    text can then differ from the first one, and even be invalid.
    """
    return dump_text(copy.deepcopy(document), round_trip)


def _is_same(one: Any, other: Any) -> bool:
    """Return whether two values are equal and of the same type, whatever the order of settings."""
    return difference(one, other) is None


def difference(one: Any, other: Any) -> list[str] | None:
    """Return the names down to the first difference between two values, or None if they are the same.

    The type of a value counts, and the order of settings does not. A name that
    is only in ``one`` is left out, because it can be a value that was read as a
    name. An entry of a list has no name.

    Args:
        one: A value, as PyYAML read it, or ``MISSING``.
        other: The value that it must be.
    """
    if type(one) is not type(other):
        return []
    if isinstance(one, dict):
        for name in other:
            deeper = difference(one[name], other[name]) if name in one else []
            if deeper is not None:
                return [str(name), *deeper]
        return None if len(one) == len(other) else []
    if isinstance(one, list):
        return None if len(one) == len(other) and all(map(_is_same, one, other, strict=True)) else []
    if isinstance(one, float) and math.isnan(one):
        return None if math.isnan(other) else []
    return None if one == other else []


def read_settings(text: str) -> Any:
    """Return what a program reads from the text of a file, or ``MISSING`` if it is not valid.

    Args:
        text: The text of the file.
    """
    try:
        return yaml.safe_load(text)
    except (yaml.YAMLError, ValueError):
        # ValueError: a date that does not exist, such as 2026-99-99.
        return MISSING


def _changed(text: str, changes: list[_Change], change: Callable[[str, Any, Any, Any], list[_Edit]]) -> str | None:
    """Return the text after ``change`` for every path, or None if it has no place for one of them."""
    root = yaml.compose(text, Loader=yaml.SafeLoader)
    names: dict[int, dict[str, Any]] = {}
    edits = []
    try:
        for path, value in changes:
            key, node = None, root
            for name in path:
                if not isinstance(node, yaml.MappingNode):
                    raise _NoPlaceError
                if id(node) not in names:
                    names[id(node)] = {pair[0].value: pair for pair in node.value}
                if name not in names[id(node)]:
                    # The section comes from another one, through `<<`.
                    raise _NoPlaceError
                key, node = names[id(node)][name]
            edits += change(text, key, node, value)
    except (_NoPlaceError, yaml.YAMLError):
        # YAMLError: a value that YAML cannot express, such as an object.
        return None
    return _apply(text, edits)


def _new_list(text: str, key: Any, node: Any, value: Any) -> list[_Edit]:
    """Return what to change for a completely new list. The comments in the old one are lost."""
    if not isinstance(value, list):
        raise _NoPlaceError
    if node.flow_style:
        return [(node.start_mark.index, node.end_mark.index, _in_line(value))]
    first = _line_start(text, node.start_mark.index)
    end = _line_end(text, node)
    if value:
        return [(first, end, _as_lines(value, node.start_mark.column))]
    # `prices:` without anything below it would have no value.
    place = key.end_mark.index
    line_end = _next_line(text, place)
    key_line = re.sub(r"^\s*:", ": []", text[place:line_end], count=1)
    return [(place, line_end, key_line), (first, end, "")]


def _apply(text: str, edits: list[_Edit]) -> str:
    """Return the text after all edits, which must not overlap.

    Two sections can end at the same place. The one that comes first in ``edits``
    is the outer one, and gets its new settings after those of the inner one.
    """
    for start, end, new in sorted(edits, key=lambda edit: edit[:2], reverse=True):
        text = text[:start] + new + text[end:]
    return text


def _edits(text: str, key: Any, node: Any, value: Any) -> list[_Edit]:
    """Return what to change in the text of ``node`` so that it has ``value``.

    For a section, ``value`` can have a part of the settings. The others stay.
    ``key`` is the name of the node, or None if it is an entry of a list.
    """
    before = _value_of(node)
    if _is_same(before, value):
        return []
    if isinstance(before, dict) and isinstance(value, dict) and not node.flow_style:
        return _section_edits(text, node, value)
    if isinstance(before, list) and isinstance(value, list) and not node.flow_style:
        return _list_edits(text, key, node, value)
    first, last = node.start_mark, node.end_mark
    if isinstance(node, yaml.CollectionNode) and not node.flow_style or "\n" in text[first.index : last.index]:
        raise _NoPlaceError
    if isinstance(before, dict) and isinstance(value, dict):
        value = {**before, **value}
    return [(first.index, last.index, _in_line(value))]


def _section_edits(text: str, node: Any, value: dict[str, Any]) -> list[_Edit]:
    names = {key.value: (key, child) for key, child in node.value}
    edits = []
    for name in value.keys() & names.keys():
        edits += _edits(text, *names[name], value[name])
    missing = {name: new for name, new in value.items() if name not in names}
    if missing:
        end = _line_end(text, node)
        edits.append((end, end, _as_lines(missing, node.start_mark.column)))
    return edits


def _list_edits(text: str, key: Any, node: Any, value: list[Any]) -> list[_Edit]:
    """Return one edit that replaces the lines of a list, with its comments."""
    if key is None or not node.value or not value:
        raise _NoPlaceError
    column = node.start_mark.column
    before = [_value_of(entry) for entry in node.value]
    kept, moved = _matched(before, value)

    # The lines above each entry, with comments, and the lines of the entry.
    above, lines = [], []
    start = place = _next_line(text, key.end_mark.index)
    for entry in node.value:
        first = _first_line(text, place, column)
        end = _line_end(text, entry)
        above.append(text[place:first])
        lines.append((first, end))
        place = end

    result = []
    # The comments above a removed entry stay where they were.
    waiting = [i for i in range(len(before)) if i not in moved.values()]
    for index, new in enumerate(value):
        old = kept.get(index)
        if old is not None:
            result += [above[i] for i in waiting if i <= old]
            waiting = [i for i in waiting if i > old]
        elif index in moved:
            old = moved[index]
            result.append(above[old])
        if old is None:
            result.append(_as_lines([new], column))
        else:
            first, end = lines[old]
            edits = _edits(text, None, node.value[old], new)
            result.append(_apply(text[first:end], [(a - first, b - first, c) for a, b, c in edits]))
    result += [above[i] for i in waiting]
    return [(start, place, "".join(result))]


def _matched(before: list[Any], after: list[Any]) -> tuple[dict[int, int], dict[int, int]]:
    """Return for each entry of ``after`` which one of ``before`` it is.

    Returns:
        The entries that stayed in the same order, and the ones that moved. An
        entry that is in neither is new.
    """
    # best[i][j]: how many entries of before[i:] and after[j:] can be matched in order.
    best = [[0] * (len(after) + 1) for _ in range(len(before) + 1)]
    for i in reversed(range(len(before))):
        for j in reversed(range(len(after))):
            best[i][j] = max(best[i + 1][j], best[i][j + 1])
            if _is_same_entry(before[i], after[j]):
                best[i][j] = max(best[i][j], best[i + 1][j + 1] + 1)
    kept = {}
    i = j = 0
    while i < len(before) and j < len(after):
        if _is_same_entry(before[i], after[j]) and best[i][j] == best[i + 1][j + 1] + 1:
            kept[j] = i
            i, j = i + 1, j + 1
        elif best[i][j] == best[i + 1][j]:
            i += 1
        else:
            j += 1

    moved: dict[int, int] = {}
    for j in range(len(after)):
        if j not in kept:
            used = {*kept.values(), *moved.values()}
            same = (i for i in range(len(before)) if i not in used and _is_same_entry(before[i], after[j]))
            if (found := next(same, None)) is not None:
                moved[j] = found

    # Between two entries that stayed, as many went as came: they were changed.
    borders = [(-1, -1), *((i, j) for j, i in sorted(kept.items())), (len(before), len(after))]
    for (i, j), (next_i, next_j) in zip(borders, borders[1:], strict=False):
        gone = [k for k in range(i + 1, next_i) if k not in moved.values()]
        came = [k for k in range(j + 1, next_j) if k not in moved]
        if len(gone) == len(came):
            kept |= dict(zip(came, gone, strict=True))
    return kept, moved


def _is_same_entry(before: Any, after: Any) -> bool:
    """Return whether an entry has the values that it had. Settings can be added, such as defaults."""
    if isinstance(before, dict) and isinstance(after, dict):
        return all(name in after and _is_same_entry(value, after[name]) for name, value in before.items())
    if isinstance(before, list) and isinstance(after, list):
        return len(before) == len(after) and all(map(_is_same_entry, before, after, strict=True))
    # 5 in the file is 5.0 after validation. True is not 1.
    return isinstance(before, bool) == isinstance(after, bool) and bool(before == after)


def _value_of(node: Any) -> Any:
    """Return the value of a node, as the programs read it."""
    loader = yaml.SafeLoader("")
    try:
        return loader.construct_document(node)
    finally:
        loader.dispose()


def _first_line(text: str, place: int, column: int) -> int:
    """Return where the next line with the dash of an entry starts."""
    dash = re.compile(rf"^ {{{column}}}-(?=\s)", re.MULTILINE).search(text, place)
    if dash is None:
        raise _NoPlaceError
    return dash.start()


def _line_start(text: str, index: int) -> int:
    return text.rfind("\n", 0, index) + 1


def _next_line(text: str, index: int) -> int:
    end = text.find("\n", index)
    return len(text) if end < 0 else end + 1


def _line_end(text: str, node: Any) -> int:
    """Return where the line after the last line of a value starts, before any comment there."""
    index = node.start_mark.index
    for _ in range(last_line(node) - node.start_mark.line):
        index = _next_line(text, index)
    return _next_line(text, index)


def _in_line(value: Any) -> str:
    """Return a value as it is written on one line."""
    text = yaml.safe_dump([value], default_flow_style=True, allow_unicode=True, sort_keys=False, width=math.inf)
    return text.strip()[1:-1]


def _as_lines(value: Any, column: int) -> str:
    """Return a list or section as it is written on its own lines, from ``column``."""
    text = yaml.safe_dump(value, default_flow_style=False, allow_unicode=True, sort_keys=False, width=math.inf)
    return "".join(" " * column + line for line in text.splitlines(keepends=True))
