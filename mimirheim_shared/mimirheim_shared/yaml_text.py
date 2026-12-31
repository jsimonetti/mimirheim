"""How a value is written in a configuration file, so that the programs read the same value.

The programs read their files with PyYAML, which follows YAML 1.1. ruamel.yaml
writes the files, because it keeps the comments, but it follows YAML 1.2. The two
do not agree about texts such as ``yes`` and ``1:30``, or numbers such as
``1e-05``. This module makes ruamel.yaml ask PyYAML whether a text needs quotes.
Every save uses ``new_yaml`` (ADR-0015).

What this module does not do:
- It does not decide which values are written, and does not write files.
- It does not change what is in a file already: ``enabled: yes`` stays, because
  the programs read it as true.
"""

from __future__ import annotations

import json
import re
from typing import Any

import yaml
from ruamel.yaml import YAML
from ruamel.yaml.constructor import RoundTripConstructor
from ruamel.yaml.emitter import RoundTripEmitter
from ruamel.yaml.nodes import ScalarNode
from ruamel.yaml.representer import RoundTripRepresenter
from ruamel.yaml.scalarstring import PlainScalarString

# PyYAML reads these as the end of a line. Only double quotes can hold them.
_RARE_LINE_ENDS = ("\x85", "\u2028", "\u2029")


class _PlainText(PlainScalarString):
    """A value without quotes, such as ``yes``, ``012`` or ``abc``, as it is in the file.

    ruamel.yaml gives a new text the type of the value that it replaces. Such a
    text does not come from the file, so ``from_file`` is only set on reading.
    """

    from_file = False


class _Constructor(RoundTripConstructor):
    """Reads each value without quotes as the text in the file, also numbers and true or false."""

    def construct_non_recursive_object(self, node: Any, tag: str | None = None) -> Any:
        if isinstance(node, ScalarNode) and not node.style and not node.ctag.handle and node.value:
            text = _PlainText(node.value, anchor=node.anchor)
            text.from_file = True
            return text
        return super().construct_non_recursive_object(node, tag)


class _Representer(RoundTripRepresenter):
    """Writes the values from the file as they were, and new numbers so that PyYAML reads numbers."""

    def represent_plain_text(self, data: _PlainText) -> Any:
        if not data.from_file:
            return self.represent_str(data)
        # With the kind that ruamel.yaml sees in the text, it adds no quotes or tag.
        kind = self.dumper.resolver.resolve(ScalarNode, str(data), (True, False))
        return self.represent_scalar(kind, data, anchor=data.yaml_anchor(any=True))

    def represent_number(self, data: float) -> Any:
        node = self.represent_float(data)
        if "e" in node.value and "." not in node.value:
            # PyYAML reads 1e-05 as a text, and 1.0e-05 as a number.
            node.value = node.value.replace("e", ".0e")
        return node


_Representer.add_representer(_PlainText, _Representer.represent_plain_text)
_Representer.add_representer(float, _Representer.represent_number)


class _Emitter(RoundTripEmitter):
    """Leaves out the quotes only if PyYAML then reads the same text."""

    def analyze_scalar(self, scalar: Any) -> Any:
        analysis = super().analyze_scalar(scalar)
        is_text = self.event.ctag == "tag:yaml.org,2002:str"
        if is_text and not getattr(scalar, "from_file", False):
            # Between brackets, more characters have a meaning.
            if analysis.allow_block_plain:
                analysis.allow_block_plain = _reads_as(scalar, scalar)
            if analysis.allow_flow_plain:
                analysis.allow_flow_plain = _reads_as(f"[{scalar}]", [scalar])
            if any(character in scalar for character in _RARE_LINE_ENDS):
                analysis.allow_single_quoted = False
        return analysis

    def choose_scalar_style(self) -> Any:
        style = super().choose_scalar_style()
        # ruamel.yaml marks a place to go on at the next line with "\a" before a space.
        text = self.event.value.replace("\a ", " ")
        if style in ("|", ">") and not _reads_as("|1+\n" + re.sub("(?m)^", " ", text), text):
            # A block has no way to write a control character.
            return '"'
        return style


def _reads_as(text: str, value: Any) -> bool:
    try:
        return bool(yaml.safe_load(text) == value)
    except (yaml.YAMLError, ValueError):
        # ValueError: a date that does not exist, such as 2026-99-99.
        return False


def is_kept(existing: Any, value: Any) -> bool:
    """Return whether a value in a document is a text without quotes that the programs read as ``value``.

    It can then stay as it is. ruamel.yaml would add quotes to ``1e5``, which is a
    text for the programs. The other way round, ``yes`` in the file is true for
    the programs, so it is not the text ``yes``.

    Args:
        existing: The value in a document of ruamel.yaml.
        value: The value that is submitted.
    """
    from_file = getattr(existing, "from_file", False)
    return from_file and isinstance(value, str) and _reads_as(existing, value)


def in_double_quotes(text: str) -> str:
    """Return a text in double quotes, as it can be anywhere in a file.

    Args:
        text: The text.
    """
    # Every JSON text is also a YAML text.
    quoted = json.dumps(text, ensure_ascii=False)
    for character in quoted:
        if character in _RARE_LINE_ENDS or not character.isprintable():
            quoted = quoted.replace(character, f"\\U{ord(character):08X}")
    return quoted


def new_yaml() -> YAML:
    """Return a reader and writer for one save.

    It is never shared. After an error halfway through a file, such as a full
    disk, ruamel.yaml keeps the state of that file, and every later save with the
    same object fails. Two saves at the same time would mix their state too.
    """
    round_trip = YAML()
    round_trip.Constructor = _Constructor
    round_trip.Representer = _Representer
    round_trip.Emitter = _Emitter
    round_trip.preserve_quotes = True
    round_trip.width = 4096
    return round_trip
