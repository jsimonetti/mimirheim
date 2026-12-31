"""Parses a submitted form's dotted/indexed field names back into nested Candidate Values.

`render.py` names every rendered `<input>`/`<select>`/checkbox after its full
dotted/indexed path (e.g. `"batteries.battery_main.capacity_kwh"`,
`"charge_segments.0.power_max_kw"`) so a plain HTML form POST -- no JSON
payload, no client-side JSON-Schema-to-form library (ADR-0003) -- can express
arbitrarily nested structure. `field_name.py` escapes special characters in the
name of an entry. `parse_submission` is the inverse: given a
Descriptor's FormSpec and the flat `{name: value}` dict `server.py` parses a
POST body into, it rebuilds the nested dict/list a Config Owner's
`validate_and_write` expects as Candidate Values.

A field that the user emptied and a section that is off are left out as well:
`shown.emptied_settings` reports those, and the Config Owner removes them on a separate request field.

This module does no I/O and never talks to a Config Owner itself; it only
transforms an already-parsed form body.
"""

from __future__ import annotations

from typing import Any

from mimirheim_shared.field_shape import FieldShape
from mimirheim_shared.formspec import FormSpec

from config_editor.field_name import ENTRY_PREFIX, decode_part, split_path


def parse_submission(form_spec: FormSpec, raw: dict[str, str], name_prefix: str = "") -> dict[str, Any]:
    """Rebuild nested Candidate Values from a flat, dotted/indexed submitted form.

    A field absent from `raw` (and, for a structural field, with no
    dotted-deeper key under its own prefix present either) is left out of
    the returned dict entirely rather than set to `None` or `{}`: it was
    never rendered at all, whether because it is conditionally hidden, an
    Ordered/Named Collection with no existing entries, or an optional object
    currently absent, and the submission must not be read as an explicit
    instruction to clear it. This mirrors `overlay_values`
    (`mimirheim_shared.atomic_write`), which only touches the keys present
    in the values handed to it.

    Args:
        form_spec: The Descriptor's FormSpec describing the fields that were
            rendered.
        raw: The flat `{dotted_name: submitted_value}` dict parsed from the
            POST body (`server.py`'s `_parse_form_body`), with escaped names
            (`field_name.escaped_form`, ADR-0020 of mimirheim_shared).
        name_prefix: The dotted path already consumed by the caller when
            recursing (e.g. `"batteries.battery_main"` while parsing that
            entry's own fields). Empty at the top level.

    Returns:
        The nested dict of Candidate Values this level of `form_spec`
        describes.
    """
    result: dict[str, Any] = {}

    for name, spec in form_spec.fields.items():
        if spec.hidden:
            continue

        field_name = f"{name_prefix}.{name}" if name_prefix else name
        shape = spec.shape or FieldShape.SCALAR

        if shape is FieldShape.NESTED_OBJECT and spec.nested_form_spec is not None:
            nested = parse_submission(spec.nested_form_spec, raw, field_name)
            if nested:
                result[name] = nested
            continue

        if shape is FieldShape.OPTIONAL_OBJECT and spec.nested_form_spec is not None:
            nested = parse_submission(spec.nested_form_spec, raw, field_name)
            # A section that is on without a value is not the same as one that
            # is off. The Presence Toggle has the name of the section.
            if nested or raw.get(field_name) == "on":
                result[name] = nested
            continue

        if shape is FieldShape.NAMED_COLLECTION and spec.nested_form_spec is not None:
            entries: dict[str, Any] = {}
            for part in sorted(_entry_keys(raw, field_name)):
                entries[decode_part(part)] = parse_submission(spec.nested_form_spec, raw, f"{field_name}.{part}")
            if entries:
                result[name] = entries
            continue

        if shape is FieldShape.ORDERED_COLLECTION and spec.nested_form_spec is not None:
            indices = sorted(int(child) for child in _entry_keys(raw, field_name))
            rows = [
                parse_submission(spec.nested_form_spec, raw, f"{field_name}.{index}")
                for index in indices
            ]
            if rows:
                result[name] = rows
            continue

        if shape is FieldShape.SCALAR_LIST:
            # Each entry is a bare leaf value at "field_name.index", with no
            # nested_form_spec to recurse into. A blank entry (an emptied
            # number/text input, e.g. a freshly Added but not yet filled-in
            # row) is dropped from the list rather than passed through as a
            # literal "", for the same reason a blank scalar field is
            # treated as unset below.
            indices = sorted(int(child) for child in _immediate_children(raw, field_name))
            rows = [
                raw[f"{field_name}.{index}"]
                for index in indices
                if raw[f"{field_name}.{index}"] != ""
            ]
            if rows:
                result[name] = rows
            continue

        # SCALAR or ENUM_SELECT: a leaf field, submitted as a single value at
        # its own exact dotted path. A blank optional field (an empty number
        # or text input) submits "" rather than being absent from `raw`; an
        # empty string fails pydantic validation for every non-string type
        # (e.g. "Input should be a valid number"), so it is treated the same
        # as an unrendered field -- omitted here, leaving the on-disk value
        # untouched -- rather than passed through as a literal "".
        if field_name in raw and raw[field_name] != "":
            result[name] = raw[field_name]

    return result


def fits_settings(form_spec: FormSpec, raw: dict[str, str]) -> bool:
    """Return whether every name in a submitted form is that of a setting or entry.

    `parse_submission` skips other names. On a page of an older editor such a name
    can be a device with a dot in its name, of which the settings would be lost.

    Args:
        form_spec: The Descriptor's FormSpec.
        raw: The submitted form, with escaped names.
    """
    return all(
        _is_setting(form_spec, split_path(name.removeprefix(ENTRY_PREFIX)), is_entry=name.startswith(ENTRY_PREFIX))
        for name in raw
        if name.startswith(ENTRY_PREFIX) or not name.startswith("__")
    )


def _is_setting(form_spec: FormSpec, path: list[str], *, is_entry: bool) -> bool:
    """Return whether the page can have an input with this path, or an entry if `is_entry`."""
    name, *deeper = path
    spec = form_spec.fields.get(name)
    if spec is None:
        return False
    is_collection = spec.shape in (FieldShape.NAMED_COLLECTION, FieldShape.ORDERED_COLLECTION)
    if not deeper:
        return not is_entry and not is_collection and spec.shape is not FieldShape.NESTED_OBJECT
    if spec.shape is FieldShape.SCALAR_LIST:
        return len(deeper) == 1 and deeper[0].isdigit()
    if spec.nested_form_spec is None:
        return False
    if is_collection:
        deeper = deeper[1:]
        if not deeper:
            return is_entry
    return _is_setting(spec.nested_form_spec, deeper, is_entry=is_entry)


def _entry_keys(raw: dict[str, str], field_name: str) -> set[str]:
    """Return the escaped keys or the indices of the entries that a collection has on the page.

    An entry of which every section is switched off sends no field, only its own
    hidden input. Without that input the entry would look like a removed one.

    Args:
        raw: The flat submitted form dict.
        field_name: The dotted path of the collection.
    """
    return _immediate_children(raw, field_name) | _immediate_children(raw, ENTRY_PREFIX + field_name)


def _immediate_children(raw: dict[str, str], prefix: str) -> set[str]:
    """Return the set of immediate next path segments under a dotted `prefix`.

    E.g. for `prefix="batteries"` and `raw` containing
    `"batteries.battery_main.capacity_kwh"`, returns `{"battery_main"}` --
    one entry per existing Named Collection key or Ordered Collection index,
    regardless of how many of that entry's own fields were submitted.

    Args:
        raw: The flat submitted form dict.
        prefix: The dotted path whose immediate children to collect.

    Returns:
        The set of distinct next path segments found under `prefix`.
    """
    marker = f"{prefix}."
    children = set()
    for key in raw:
        if key.startswith(marker):
            children.add(key[len(marker) :].split(".", 1)[0])
    return children
