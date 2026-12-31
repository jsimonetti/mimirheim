"""The names of the inputs in the form of the owner page.

The name of an input is the path of its setting, joined with dots, such as
``batteries.main.capacity_kwh``. The names of the entries of a collection come
from the user, so they can have a dot, a quote or any other character. In a path
such a character is escaped as in a URL: the device ``rest.a`` is ``rest%2Ea``.
Only letters without accents, digits, ``_`` and ``-`` stay as they are.
See ADR-0020 of mimirheim_shared.

This module is the only place in Python that joins or splits a path.
``static/entry-name.js`` has the same rule for the scripts of the page.

A page has the hidden input ``NAMES_INPUT`` to say that its names are escaped. A
page that was loaded before the editor was updated does not have it, see
``escaped_form``.

What this module does not do:
- It does not know which settings exist. ``submission.py`` does.
"""

from __future__ import annotations

import urllib.parse
from collections.abc import Sequence

# The hidden input that says that the names on the page are escaped.
NAMES_INPUT = "__names"
NAMES_ESCAPED = "escaped"

# The hidden input beside a field, with the value from the file as JSON. No
# setting can have such a name, because parse_submission reads only names that
# the FormSpec has.
SHOWN_PREFIX = "__shown."

# The hidden input in every entry of a collection. An entry of which every field
# is switched off sends nothing else, and must not look like a removed entry. For a
# Named Collection the value is the name in the file as JSON, or null for a new
# entry. An empty value says nothing: it comes from a page of an older editor.
ENTRY_PREFIX = "__entry."


def encode_part(name: str) -> str:
    """Return the name of a setting or entry as it is written in a path.

    Args:
        name: The name in the configuration file.
    """
    # `quote` never escapes "." and "~".
    return urllib.parse.quote(name, safe="").replace(".", "%2E").replace("~", "%7E")


def decode_part(part: str) -> str:
    """Return the name in the configuration file for one part of a path.

    Args:
        part: The text between two dots of a path.
    """
    return urllib.parse.unquote(part)


def join_path(path: Sequence[str]) -> str:
    """Return the name of the input for a setting.

    Args:
        path: The names from the top level to the setting, as in the file.
    """
    return ".".join(map(encode_part, path))


def split_path(field_name: str) -> list[str]:
    """Return the names from the top level to the setting, as in the file.

    Args:
        field_name: The name of an input, without a prefix such as ``SHOWN_PREFIX``.
    """
    return [decode_part(part) for part in field_name.split(".")]


def escaped_form(raw: dict[str, str]) -> tuple[dict[str, str], bool]:
    """Return a submitted form with escaped names, whichever editor made the page.

    On an older page a dot in the name of an entry looks like the start of a next
    part. The caller must therefore check that every name fits the settings.

    Args:
        raw: The submitted form.

    Returns:
        The form, and whether the page comes from an older editor.
    """
    if raw.get(NAMES_INPUT) == NAMES_ESCAPED:
        return raw, False
    form = {}
    for name, value in raw.items():
        prefix = next((p for p in (SHOWN_PREFIX, ENTRY_PREFIX) if name.startswith(p)), "")
        form[prefix + join_path(name[len(prefix) :].split("."))] = value
    return form, True
