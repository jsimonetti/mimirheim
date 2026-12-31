"""Which settings the page showed, and which of those the user emptied.

An empty field in a submitted form has two meanings: the setting was never in
the file, or the user wants to remove it. To tell them apart, the page has a
hidden input beside every field that shows a value from the file, with that
value as JSON. A setting is removed only if this input comes back together with
an empty field (mimirheim_shared ADR-0018). Nothing is removed if the page did
not show the setting, or if the page comes from an editor without these inputs.

An optional section has such an input beside its Presence Toggle. The section is
removed as a whole if the input comes back and the toggle does not.

The hidden inputs are in the same `<fieldset>` as their field, so the browser
leaves out both if the fieldset is disabled. The script that renames an entry
also renames them, because it replaces the path anywhere in a name.

What this module does not do:
- It does not remove anything. The Config Owner does, after it has compared the
  value with its file.
- It does not turn a form into values. `submission.py` does that.
"""

from __future__ import annotations

import json
import math
import re
from collections.abc import Iterator
from typing import Any

from mimirheim_shared.config_service import RemovedSetting
from mimirheim_shared.field_shape import FieldShape
from mimirheim_shared.formspec import FormSpec
from mimirheim_shared.remove_settings import MISSING, find_setting

from config_editor.render import RenderedField

# The hidden input beside a field, with the value from the file as JSON. No
# setting can have such a name, because parse_submission reads only names that
# the FormSpec has.
SHOWN_PREFIX = "__shown."

# The hidden input in every entry of a collection. An entry of which every field
# is switched off sends nothing else, and must not look like a removed entry.
ENTRY_PREFIX = "__entry."

# The numbers that a browser accepts in <input type="number">. It shows an empty
# field for any other text, although the user emptied nothing.
_BROWSER_NUMBER = re.compile(r"-?(\d+(\.\d+)?|\.\d+)([eE][-+]?\d+)?")


def shown_value(field: RenderedField, saved_values: dict[str, Any] | None) -> str | None:
    """Return the value from the file that the page shows for a field, as JSON.

    Args:
        field: The field, rendered with `saved_values`.
        saved_values: The settings in the Config Owner's file, if known.

    Returns:
        The JSON text, or None if the setting is not in the file, if the browser
        cannot show its value, or if the field cannot be emptied. The user can
        then not ask to remove it.
    """
    value = find_setting(saved_values, field.name.split("."))
    if value is MISSING or not _is_visible(field, value):
        return None
    return json.dumps(value)


def _is_visible(field: RenderedField, value: Any) -> bool:
    if field.spec.shape is FieldShape.SCALAR_LIST:
        # A single entry that the browser shows as empty makes the list unreliable.
        return isinstance(value, list) and value != [] and all(_is_text_visible(field, v) for v in value)
    if field.entries is not None:
        kind = dict if field.spec.shape is FieldShape.NAMED_COLLECTION else list
        return isinstance(value, kind) and len(value) > 0
    if field.spec.shape is FieldShape.OPTIONAL_OBJECT:
        return isinstance(value, dict)
    if field.nested_groups is not None or field.options is not None or field.input_type == "checkbox":
        # A section without a toggle has only its own fields, and a choice or checkbox is never empty.
        return False
    return _is_text_visible(field, value)


def _is_text_visible(field: RenderedField, value: Any) -> bool:
    """Return whether a browser shows something for `value` in a text or number input."""
    if not isinstance(value, str | int | float):
        return False
    text = str(value)
    if field.input_type == "number":
        return _BROWSER_NUMBER.fullmatch(text) is not None and math.isfinite(float(text))
    # A browser removes line breaks from the value of a text input.
    return text.strip("\r\n") != ""


def emptied_settings(form_spec: FormSpec, raw: dict[str, str]) -> list[RemovedSetting]:
    """Return the settings that the page showed and the user emptied or switched off.

    For a list or collection this means that no entry with a value is left. A
    field in an entry of an Ordered Collection is not included, because such a
    list is always replaced as a whole. For a section that was switched off, the
    result has the section and not the settings in it.

    Args:
        form_spec: The FormSpec that the page was made from.
        raw: The submitted form.
    """
    return list(_emptied(form_spec, raw, []))


def _emptied(form_spec: FormSpec, raw: dict[str, str], path: list[str]) -> Iterator[RemovedSetting]:
    for name, spec in form_spec.fields.items():
        if spec.hidden:
            continue
        own_path = [*path, name]
        field_name = ".".join(own_path)
        nested = spec.nested_form_spec

        if spec.shape is FieldShape.OPTIONAL_OBJECT and field_name not in raw:
            # Off, or part of something that the page does not show. Only in
            # the first case the hidden input is there.
            shown = _shown(raw, field_name)
            if isinstance(shown, dict) and not _keys(raw, f"{field_name}."):
                yield RemovedSetting(path=own_path, shown=shown)
            continue

        if spec.shape in (FieldShape.NESTED_OBJECT, FieldShape.OPTIONAL_OBJECT) and nested is not None:
            yield from _emptied(nested, raw, own_path)
            continue

        if spec.shape is FieldShape.NAMED_COLLECTION and nested is not None:
            for key in _keys(raw, f"{ENTRY_PREFIX}{field_name}."):
                yield from _emptied(nested, raw, [*own_path, key])

        shown = _shown(raw, field_name)
        if shown is MISSING:
            continue
        # A page that was loaded before the program was updated can have another
        # kind of field. `isinstance` makes sure that both speak of the same one.
        if spec.shape is FieldShape.SCALAR_LIST:
            entries = [value for key, value in raw.items() if key.startswith(f"{field_name}.")]
            emptied = isinstance(shown, list) and field_name not in raw and not any(entries)
        elif spec.shape in (FieldShape.NAMED_COLLECTION, FieldShape.ORDERED_COLLECTION):
            entries = _keys(raw, f"{field_name}.") + _keys(raw, f"{ENTRY_PREFIX}{field_name}.")
            emptied = isinstance(shown, list | dict) and field_name not in raw and not entries
        else:
            emptied = not isinstance(shown, list | dict) and raw.get(field_name) == ""
        if emptied:
            yield RemovedSetting(path=own_path, shown=shown)


def is_section(form_spec: FormSpec, path: list[str]) -> bool:
    """Return whether a setting is a section with a Presence Toggle.

    Args:
        form_spec: The FormSpec that has the setting.
        path: The names from the top level to the setting, with the names of
            the entries of collections.
    """
    name, *deeper = path
    spec = form_spec.fields[name]
    if spec.shape is FieldShape.NAMED_COLLECTION:
        deeper = deeper[1:]
    if deeper and spec.nested_form_spec is not None:
        return is_section(spec.nested_form_spec, deeper)
    return spec.shape is FieldShape.OPTIONAL_OBJECT


def _shown(raw: dict[str, str], field_name: str) -> Any:
    """Return the value that the page showed for a field, or `MISSING`."""
    try:
        return json.loads(raw[SHOWN_PREFIX + field_name])
    except (KeyError, ValueError):
        return MISSING


def _keys(raw: dict[str, str], prefix: str) -> list[str]:
    """Return the names directly below `prefix`, each once."""
    return list(dict.fromkeys(name[len(prefix) :].split(".", 1)[0] for name in raw if name.startswith(prefix)))


def with_value(values: dict[str, Any], path: list[str], value: Any) -> None:
    """Put a value into nested settings, and make the sections that are missing.

    Args:
        values: The settings to change.
        path: The names from the top level to the setting.
        value: The value. None makes the page show an empty field, where a
            missing setting makes it show the default.
    """
    for name in path[:-1]:
        if not isinstance(values.get(name), dict):
            values[name] = {}
        values = values[name]
    values[path[-1]] = value
