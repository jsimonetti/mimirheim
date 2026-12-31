"""Which topic a program uses when a topic field is left empty.

A Config Owner derives the topics that a user does not set, from a prefix and
from names such as that of a battery. The Config Editor shows them, so that a
user can compare them with the settings of another program. It cannot import the
code of a Config Owner, and a second copy of the naming rules would drift.

This module therefore runs the derivation of the Config Owner itself, on a
configuration in which each value is a placeholder with the path of its field.
The topics that come out are templates::

    pv_arrays.*.topic_forecast: "{mqtt.topic_prefix}/input/pv/{pv_arrays.*}/forecast"

``*`` stands for the name of an entry in a Named Collection. ``{pv_arrays.*}``
is that name itself. The Descriptor carries the templates
(``config_service.build_descriptor``) and the page of the Config Editor fills
them in. See ADR-0017.

What this module does not do:
- It does not know any topic or naming rule.
- It does not validate. Only the methods named ``_derive_..._topics`` of the
  model run, because other validators reject placeholders.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from typing import Any

from pydantic import BaseModel
from pydantic_core import PydanticUndefined

from mimirheim_shared.field_shape import FieldShape, derive_field_shape, nested_model_of

_DERIVATION = re.compile(r"_derive_\w*topics")


def default_topic_templates(
    model: type[BaseModel], fixed_values: dict[str, Any] | None = None
) -> dict[str, str]:
    """Return a template for every topic field that ``model`` fills in when it is empty.

    Args:
        model: The validation model of a Config Owner. Its derivation is in
            methods named ``_derive_..._topics``.
        fixed_values: Settings that do not come from the configuration file,
            nested like the file. They are used as they are in the templates.

    Returns:
        The path of each field mapped to its template. Empty if the model
        derives no topics.
    """
    derivations = [name for name in vars(model) if _DERIVATION.fullmatch(name)]
    if not derivations:
        return {}
    probe = _placeholders(model, "", fixed_values or {})
    before = {path for path, _text in _texts(probe, "")}
    for name in derivations:
        getattr(probe, name)()
    return {path: text for path, text in _texts(probe, "") if path not in before}


def _placeholders(model: type[BaseModel], prefix: str, fixed: dict[str, Any]) -> BaseModel:
    """Build ``model`` without validation, with the path of each text field as its value.

    Every optional section is present and every Named Collection has one entry,
    so that the derivation reaches all topic fields. A field that is empty by
    default stays empty, because the derivation fills only those.
    """
    values: dict[str, Any] = {}
    for name, field in model.model_fields.items():
        path = f"{prefix}{name}"
        nested = nested_model_of(field.annotation)
        shape = derive_field_shape(field.annotation)
        own_fixed = fixed.get(name)
        if nested is not None and shape in (FieldShape.NESTED_OBJECT, FieldShape.OPTIONAL_OBJECT):
            values[name] = _placeholders(nested, f"{path}.", own_fixed or {})
        elif nested is not None and shape is FieldShape.NAMED_COLLECTION:
            values[name] = {f"{{{path}.*}}": _placeholders(nested, f"{path}.*.", {})}
        elif own_fixed is not None:
            values[name] = own_fixed
        else:
            default = field.get_default(call_default_factory=True)
            is_text = isinstance(default, str) or default is PydanticUndefined
            values[name] = f"{{{path}}}" if is_text else default
    return model.model_construct(**values)


def _texts(value: Any, path: str) -> Iterator[tuple[str, str]]:
    """Yield the path and text of every field that holds text or a list of texts."""
    if isinstance(value, BaseModel):
        for name in type(value).model_fields:
            yield from _texts(getattr(value, name), f"{path}.{name}" if path else name)
    elif isinstance(value, dict):
        for entry in value.values():
            yield from _texts(entry, f"{path}.*")
    elif isinstance(value, list) and value and all(isinstance(item, str) for item in value):
        yield path, ", ".join(value)
    elif isinstance(value, str):
        yield path, value
