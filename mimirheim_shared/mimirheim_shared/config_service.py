"""Descriptor and validate_and_write construction for the Config Service protocol.

A Config Owner's ``describe()`` step builds a Descriptor (its pydantic validation
schema plus its FormSpec) and publishes it retained to a well-known,
per-Config-Owner MQTT topic, cleared via last-will when the owner disconnects
(see ADR-0001, ADR-0005). Its ``validate_and_write()`` step accepts Candidate
Values submitted by a Config Editor over a second well-known topic, validates
them against its own pydantic model, and, only on success, writes them to its
configuration file, publishing a result either way. This module provides the
pure pieces of both steps: topic naming, the Descriptor/request/result shapes,
and the bytes to publish them with.

It deliberately does not touch an MQTT client. mimirheim_shared never owns or
constructs a connection (see ``mimirheim_shared/docs/adr/0005``): a Config
Owner's own connection-management code (mimirheim core's ``MqttClient``, or a
helper's own MQTT setup) is responsible for calling ``client.will_set(...)``
with ``descriptor_topic(...)`` and ``CLEARING_PAYLOAD`` before connecting,
``client.publish(...)`` with ``descriptor_payload(...)`` from its own
``on_connect`` handler, and subscribing to ``validate_and_write_request_topic(...)``
to receive Candidate Values and publish a ``validate_and_write_result_payload(...)``
to ``validate_and_write_response_topic(...)`` in reply. Neither request nor
response is retained: this is a point-in-time request/response exchange, not
a state a late subscriber needs to see.

A Config Editor correlates a response to its request by ``request_id``
(a caller-chosen opaque string, e.g. a UUID) rather than any native MQTT
request/response feature: mimirheim core's connection negotiates MQTT
3.1.1, which has no such feature.
"""

from __future__ import annotations

import errno
import json
import logging
import os
from collections.abc import Callable
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError
from pydantic_core import ErrorDetails, to_json
from ruamel.yaml.error import MarkedYAMLError as RoundTripError

from mimirheim_shared.atomic_write import (
    SettingsNotKeptError,
    overlay_values,
    unlinked,
    write_yaml_preserving_comments,
)
from mimirheim_shared.config_repair import (
    ConfigFileError,
    describe_failure,
    describe_place,
    next_kept_name,
    read_config_file,
    replace_keeping_original,
)
from mimirheim_shared.default_topics import default_topic_templates
from mimirheim_shared.formspec import FormSpec, resolve_field_shapes
from mimirheim_shared.remove_settings import (
    MISSING,
    SettingNotRemovableError,
    find_setting,
    settings_without,
)
from mimirheim_shared.rename_entries import EntryNotRenamableError, settings_renamed

logger = logging.getLogger(__name__)

# The MQTT idiom for clearing a retained message: an empty payload published
# retained removes it from the broker. Used both as the explicit clearing
# publish on graceful shutdown and as the last-will payload registered for
# ungraceful disconnects.
CLEARING_PAYLOAD: bytes = b""


def _topic_root() -> str:
    """Return the Config Service topic root, e.g. ``"mimir/config-service"``.

    Read from ``MQTT_PREFIX`` on every call rather than cached at import
    time, so a process (or a test using ``monkeypatch.setenv``) that sets
    the environment variable before calling a topic-naming function below
    sees the override without needing to reload this module. Independent of
    any Config Owner's own parsed configuration (e.g. mimirheim core's
    ``mqtt.topic_prefix``): see ``mimirheim_shared/docs/adr/0014`` for why
    every Config Owner in a deployment must agree on this root by
    construction rather than by each owner's own settings.
    """
    return f"{os.environ.get('MQTT_PREFIX', 'mimir')}/config-service"


def descriptor_topic(owner_id: str) -> str:
    """Return the well-known retained topic a Config Owner's Descriptor is published to.

    Args:
        owner_id: The Config Owner's stable identifier (e.g. ``"mimirheim-core"``).

    Returns:
        The topic string, e.g. ``"mimir/config-service/mimirheim-core/descriptor"``.
    """
    return f"{_topic_root()}/{owner_id}/descriptor"


class Descriptor(BaseModel):
    """The payload a Config Owner publishes retained, describing its configuration.

    Attributes:
        owner_id: The Config Owner's stable identifier.
        display_name: Human-readable name shown by the Config Editor.
        json_schema: The Config Owner's validation model, as a JSON Schema
            (``model.model_json_schema()``), with the topics of empty fields
            added as ``default_topics``, and ``can_remove_settings`` and
            ``can_rename_entries`` (see ``build_descriptor``).
        form_spec: The presentation-only FormSpec paired with the model.
    """

    model_config = ConfigDict(extra="forbid")

    owner_id: str
    display_name: str
    json_schema: dict[str, Any]
    form_spec: FormSpec


def build_descriptor(
    owner_id: str,
    display_name: str,
    model: type[BaseModel],
    form_spec: FormSpec,
    apply_env_overrides: Callable[[dict[str, Any]], dict[str, Any]] | None = None,
) -> Descriptor:
    """Build a Descriptor from a Config Owner's validation model and FormSpec.

    Args:
        owner_id: The Config Owner's stable identifier.
        display_name: Human-readable name shown by the Config Editor.
        model: The Config Owner's validation model.
        form_spec: The FormSpec paired with ``model``. Not checked for
            alignment here; each Config Owner's own test suite calls
            ``mimirheim_shared.alignment.assert_form_spec_complete`` for that.
        apply_env_overrides: Puts the settings from the environment into a
            configuration. Pass it if one of them is part of a topic, so that
            the default topics have the value that is really used.

    Returns:
        The assembled Descriptor. ``form_spec`` is resolved through
        ``resolve_field_shapes`` first, so every field (at every depth) that
        crosses the wire carries its effective Field Shape: the Config
        Editor never imports ``model`` itself, so this is its only way to
        know it. If the model derives topics for empty fields, ``json_schema``
        has a template for each of them under ``default_topics`` (ADR-0017).
        ``can_remove_settings`` in ``json_schema`` tells the Config Editor that
        it may send ``ValidateAndWriteRequest.remove`` (ADR-0018), and
        ``can_rename_entries`` that it may send ``renamed`` (ADR-0019).
    """
    json_schema = model.model_json_schema()
    json_schema["can_remove_settings"] = True
    json_schema["can_rename_entries"] = True
    fixed_values = apply_env_overrides({}) if apply_env_overrides is not None else {}
    if templates := default_topic_templates(model, fixed_values):
        json_schema["default_topics"] = templates
    return Descriptor(
        owner_id=owner_id,
        display_name=display_name,
        json_schema=json_schema,
        form_spec=resolve_field_shapes(model, form_spec),
    )


def descriptor_payload(descriptor: Descriptor) -> bytes:
    """Serialise a Descriptor to the bytes a Config Owner publishes retained.

    Args:
        descriptor: The Descriptor to serialise.

    Returns:
        UTF-8 encoded JSON bytes.
    """
    return descriptor.model_dump_json().encode("utf-8")


def get_current_values_request_topic(owner_id: str) -> str:
    """Return the well-known topic a Config Owner accepts get_current_values requests on.

    Args:
        owner_id: The Config Owner's stable identifier.

    Returns:
        The topic string, e.g.
        ``"mimir/config-service/mimirheim-core/get_current_values/request"``.
    """
    return f"{_topic_root()}/{owner_id}/get_current_values/request"


def get_current_values_response_topic(owner_id: str) -> str:
    """Return the well-known topic a Config Owner publishes get_current_values results to.

    Args:
        owner_id: The Config Owner's stable identifier.

    Returns:
        The topic string, e.g.
        ``"mimir/config-service/mimirheim-core/get_current_values/response"``.
    """
    return f"{_topic_root()}/{owner_id}/get_current_values/response"


class GetCurrentValuesRequest(BaseModel):
    """A Config Editor's request for a Config Owner's current on-disk values.

    Carries no field selection: a Config Owner always returns its full
    current configuration, matching the shape ``validate_and_write`` accepts
    Candidate Values in.

    Attributes:
        request_id: Opaque string chosen by the Config Editor (e.g. a UUID),
            echoed back on the matching ``GetCurrentValuesResult`` so the
            Editor can correlate a response to its request.
    """

    model_config = ConfigDict(extra="forbid")

    request_id: str


class InvalidConfigFile(BaseModel):
    """Why a Config Owner's configuration file cannot be read, and how it can be replaced.

    Attributes:
        error: What is wrong and on which line. Never quotes the file, which
            can hold a password.
        keep_as: The file name under which the Config Owner keeps the old file
            when a user replaces it.
    """

    model_config = ConfigDict(extra="forbid")

    error: str
    keep_as: str


class GetCurrentValuesResult(BaseModel):
    """A Config Owner's current on-disk configuration values, as requested.

    Attributes:
        request_id: Echoed from the ``GetCurrentValuesRequest`` this result
            answers.
        values: The Config Owner's current configuration, as parsed from its
            on-disk YAML file (``{}`` if the file does not exist yet, or if
            it cannot be read).
        invalid_file: Set only if the file is not valid YAML. Left out of the
            message otherwise, because an older Config Editor refuses a
            message with a field that it does not know (ADR-0016).
        read_error: Why the Config Owner could not read its file or send the
            values, for example because it has no access. Holds no value from the
            configuration. Left out of the message if there is no such error.
    """

    model_config = ConfigDict(extra="forbid")

    request_id: str
    values: dict[str, Any]
    invalid_file: InvalidConfigFile | None = Field(default=None, exclude_if=lambda value: value is None)
    read_error: str | None = Field(default=None, exclude_if=lambda value: value is None)


def get_current_values_result_payload(result: GetCurrentValuesResult) -> bytes:
    """Serialise a GetCurrentValuesResult to the bytes a Config Owner publishes.

    Args:
        result: The result to serialise.

    Returns:
        UTF-8 encoded JSON bytes.
    """
    return result.model_dump_json().encode("utf-8")


def handle_get_current_values(payload: bytes, config_path: Path) -> bytes:
    """Read a Config Owner's current on-disk values and build its response payload.

    This is the generic form of a Config Owner's ``get_current_values`` step,
    parameterised the same way ``handle_validate_and_write`` is so any Config
    Owner can reuse it rather than reimplementing the read. It never touches
    an MQTT client (see this module's own docstring); the caller publishes
    the returned bytes to its ``get_current_values`` response topic.

    If the file is not valid YAML, the response has no values. It says what is
    wrong and under which name the file is kept if the user replaces it.

    Any other error, such as a file that this process may not read, also gives a
    response without values, with the reason. The answer and the log leave out the
    message of an unexpected error, because it can quote a value.

    Args:
        payload: The raw MQTT message payload received on the Config Owner's
            ``get_current_values`` request topic.
        config_path: The path to the Config Owner's own YAML configuration
            file.

    Returns:
        UTF-8 encoded JSON bytes to publish to the Config Owner's
        ``get_current_values`` response topic.

    Raises:
        ValidationError: If ``payload`` is not a well-formed
            ``GetCurrentValuesRequest`` envelope. The caller cannot
            correlate a response to a request it could not parse, so this is
            left to propagate rather than published.
    """
    request = GetCurrentValuesRequest.model_validate_json(payload)

    try:
        return _read_values(request, config_path)
    except Exception as exc:
        # Broad, because the Config Editor waits for an answer.
        logger.error("Could not read %s: %s", config_path, describe_failure(exc))
        return get_current_values_result_payload(
            GetCurrentValuesResult(
                request_id=request.request_id, values={}, read_error=_explain_failed_read(exc, config_path)
            )
        )


def _read_values(request: GetCurrentValuesRequest, config_path: Path) -> bytes:
    """Read the file and return the answer.

    See ``handle_get_current_values``, which also answers if this raises.
    """
    try:
        result = GetCurrentValuesResult(
            request_id=request.request_id, values=read_config_file(config_path)
        )
    except ConfigFileError as exc:
        result = GetCurrentValuesResult(
            request_id=request.request_id,
            values={},
            invalid_file=InvalidConfigFile(error=str(exc), keep_as=next_kept_name(config_path)),
        )
    return get_current_values_result_payload(result)


def _explain_failure(action: str, exc: Exception, config_path: Path) -> str:
    """Say what a program could not do with its file, without a value from the configuration."""
    if isinstance(exc, OSError) and exc.strerror:
        return f"The program could not {action} {config_path}: {exc.strerror}."
    return (
        f"The program could not {action} {config_path}, because of an unexpected error "
        f"({type(exc).__name__}). Its log says where."
    )


def _explain_failed_read(exc: Exception, config_path: Path) -> str:
    """Say why the file could not be read, with what to do about it if that is known."""
    message = _explain_failure("read", exc, config_path)
    if isinstance(exc, OSError) and exc.errno in (errno.EACCES, errno.EPERM):
        message += (
            f" The program must be allowed to read the file and to open the directory {config_path.parent}."
        )
    return message


def validate_and_write_request_topic(owner_id: str) -> str:
    """Return the well-known topic a Config Owner accepts validate_and_write requests on.

    Args:
        owner_id: The Config Owner's stable identifier.

    Returns:
        The topic string, e.g.
        ``"mimir/config-service/mimirheim-core/validate_and_write/request"``.
    """
    return f"{_topic_root()}/{owner_id}/validate_and_write/request"


def validate_and_write_response_topic(owner_id: str) -> str:
    """Return the well-known topic a Config Owner publishes validate_and_write results to.

    Args:
        owner_id: The Config Owner's stable identifier.

    Returns:
        The topic string, e.g.
        ``"mimir/config-service/mimirheim-core/validate_and_write/response"``.
    """
    return f"{_topic_root()}/{owner_id}/validate_and_write/response"


class RemovedSetting(BaseModel):
    """A setting that the user removed by emptying its field or switching off its section.

    Attributes:
        path: The names from the top level to the setting.
        shown: The value that the page showed. The Config Owner removes the
            setting only if the file still has this value.
    """

    model_config = ConfigDict(extra="forbid")

    path: list[str] = Field(min_length=1)
    shown: Any


class RenamedEntry(BaseModel):
    """An entry of a Named Collection that has another name, or the name of another entry.

    Attributes:
        path: The names from the top level to the entry, with its new name. If
            the entry is in another renamed entry, that one has its new name too.
        was: The name of the entry in the file, whose settings and comments it
            keeps. None for a new entry with a name that is in the file: it gets
            nothing from the entry that had the name.
    """

    model_config = ConfigDict(extra="forbid")

    path: list[str] = Field(min_length=2)
    was: str | None


class ValidateAndWriteRequest(BaseModel):
    """Candidate Values a Config Editor submits for validation and writing.

    Attributes:
        request_id: Opaque string chosen by the Config Editor (e.g. a UUID).
            Echoed back on the matching ``ValidateAndWriteResult`` so the
            Editor can correlate a response to its request; neither the
            request nor the response topic is otherwise scoped per-request.
        values: The proposed field values, as a JSON-compatible dict shaped
            like the Config Owner's own validation model.
        keep_invalid_file_as: Set only if the user chose to replace a file
            that is not valid YAML. It repeats ``InvalidConfigFile.keep_as``,
            the name that the user saw in the warning. Left out of the message
            otherwise, because an older Config Owner refuses a message with a
            field that it does not know (ADR-0016).
        remove: The settings to remove from the file. A setting that is only
            absent from ``values`` stays. Left out of the message if empty, and
            sent only to a Config Owner whose Descriptor has
            ``can_remove_settings`` (ADR-0018). The paths have the new names of
            renamed entries.
        renamed: The entries that got another name. Left out of the message if
            empty, and sent only to a Config Owner whose Descriptor has
            ``can_rename_entries`` (ADR-0019).
    """

    model_config = ConfigDict(extra="forbid")

    request_id: str
    values: dict[str, Any]
    keep_invalid_file_as: str | None = Field(default=None, exclude_if=lambda value: value is None)
    remove: list[RemovedSetting] = Field(default_factory=list, exclude_if=lambda value: not value)
    renamed: list[RenamedEntry] = Field(default_factory=list, exclude_if=lambda value: not value)


class ValidateAndWriteResult(BaseModel):
    """The outcome of a validate_and_write request, published by the Config Owner.

    Attributes:
        request_id: Echoed from the ``ValidateAndWriteRequest`` this result
            answers.
        success: True if ``values`` validated against the Config Owner's
            model and were written to its configuration file.
        errors: Human-readable validation error messages. Empty on success.
    """

    model_config = ConfigDict(extra="forbid")

    request_id: str
    success: bool
    errors: list[str] = Field(default_factory=list)


def validate_and_write_result_payload(result: ValidateAndWriteResult) -> bytes:
    """Serialise a ValidateAndWriteResult to the bytes a Config Owner publishes.

    Args:
        result: The result to serialise.

    Returns:
        UTF-8 encoded JSON bytes.
    """
    return result.model_dump_json().encode("utf-8")


def _format_validation_error(error: ErrorDetails, removed: list[list[str]]) -> str:
    """Render one pydantic error dict as a single human-readable line.

    Args:
        error: One entry of ``ValidationError.errors()``.
        removed: The paths of the settings that the user removed. If one is
            missing now, the message says that it cannot be left out.

    Returns:
        ``"<dotted.field.path>: <message>"``, or just the message when the
        error is not attached to a specific field (an empty ``loc``).
    """
    names = [str(part) for part in error["loc"]]
    loc = ".".join(names)
    if error["type"] == "missing" and names in removed:
        return f"{loc}: This setting is required, so it cannot be left out. Nothing was saved."
    return f"{loc}: {error['msg']}" if loc else error["msg"]


def coerced_submission(dumped: dict[str, Any], submitted: dict[str, Any]) -> dict[str, Any]:
    """Restrict a validated model's dumped values to the keys actually submitted.

    ``model.model_validate(merged)`` coerces types and applies defaults
    across the whole merged configuration, but Candidate Values may be a
    partial submission (see ``handle_validate_and_write``), so only the keys
    present in ``submitted`` should be written back. Recurses into nested
    dicts so a partial update to one field of a nested section pulls out
    only that field, coerced, not the rest of the section.

    Args:
        dumped: ``model.model_dump(mode="json")`` of the validated, merged
            configuration.
        submitted: The Candidate Values as submitted, before validation.

    Returns:
        A dict shaped like ``submitted``, with each leaf replaced by its
        validated/coerced counterpart from ``dumped``.
    """
    result: dict[str, Any] = {}
    for key, value in submitted.items():
        dumped_value = dumped.get(key)
        if isinstance(value, dict) and isinstance(dumped_value, dict):
            result[key] = coerced_submission(dumped_value, value)
        else:
            result[key] = dumped_value
    return result


def handle_validate_and_write(
    payload: bytes,
    config_path: Path,
    model: type[BaseModel],
    apply_env_overrides: Callable[[dict[str, Any]], dict[str, Any]] | None = None,
) -> bytes:
    """Validate submitted Candidate Values against ``model`` and, only on success, write them.

    This is the generic form of a Config Owner's ``validate_and_write`` step,
    parameterised so any Config Owner's validation model can reuse it rather
    than reimplementing the sequence. Mimirheim core's own
    ``mimirheim.io.config_service.handle_validate_and_write`` is a thin
    wrapper around this function, parameterised with ``MimirheimConfig``. It
    never touches an MQTT client (see this module's own docstring); the
    caller publishes the returned bytes to its ``validate_and_write``
    response topic.

    Parses ``payload`` as a ``ValidateAndWriteRequest``. Candidate Values may
    be a partial update (e.g. just one changed section), matching
    ``write_yaml_preserving_comments``'s own overlay semantics, so they are
    validated against the *merged* result of overlaying them onto the current
    on-disk configuration, not in isolation: validating a partial submission
    by itself would reject an update to one field of an otherwise-required
    nested section. On failure, returns a result carrying the validation
    errors and performs no write. On success, calls
    ``write_yaml_preserving_comments`` to atomically overlay the *validated,
    coerced* counterpart of ``values`` (via ``model.model_dump``) onto
    ``config_path`` and returns a success result: this writes the type the
    Config Owner's model actually stores (e.g. a float), not whatever
    JSON-compatible value the Config Editor happened to submit (e.g. a
    string).

    A file that is not valid YAML is only replaced if the request says so with
    ``keep_invalid_file_as``, and the old file is then kept under that name.
    Without it, and if the file or the free name changed since the user saw the
    warning, the result is a failure and nothing is written. See ADR-0016.

    Settings in ``remove`` are removed from the file, and the rest is validated
    without them. If one of them is required, or has another value than the user
    saw, the result is a failure and nothing is written. See ADR-0018.

    Entries in ``renamed`` first get their new names in the file, so that they
    keep the settings that are not in ``values``. See ADR-0019.

    Any other error, such as a full disk or a directory without write access,
    also gives a failure with the reason, and the file stays as it was. The
    answer and the log leave out the message of an unexpected error, because it
    can quote a value.

    Args:
        payload: The raw MQTT message payload received on the Config Owner's
            ``validate_and_write`` request topic.
        config_path: The path to the Config Owner's own YAML configuration
            file, the one it was started with.
        model: The Config Owner's validation model. ``model.model_validate``
            is called on the merged Candidate Values.
        apply_env_overrides: Optional callback applied to the on-disk
            configuration before Candidate Values are overlaid onto it, e.g.
            a Config Owner's own MQTT-broker-from-environment overrides
            (Home Assistant Supervisor injection). A required field the
            environment supplies (e.g. ``mqtt.host``) is otherwise absent from
            both the on-disk file and an unrelated partial submission,
            which would fail validation here even though the Config Owner's
            own daemon runs fine, having applied the same overrides at
            startup. ``None`` (the default) leaves the on-disk configuration
            as-is, matching every existing caller before this parameter was
            added.

    Returns:
        UTF-8 encoded JSON bytes to publish to the Config Owner's
        ``validate_and_write`` response topic.

    Raises:
        ValidationError: If ``payload`` is not a well-formed
            ``ValidateAndWriteRequest`` envelope (as opposed to a
            well-formed envelope carrying invalid Candidate Values, which is
            reported in the returned result instead). The caller cannot
            correlate a response to a request it could not parse, so this is
            left to propagate rather than published.
    """
    request = ValidateAndWriteRequest.model_validate_json(payload)
    try:
        return _save(request, config_path, model, apply_env_overrides)
    except Exception as exc:
        # Broad, because the Config Editor waits for an answer. Whatever fails,
        # the new file takes the place of the old one only as the last step.
        logger.error("Could not save %s: %s", config_path, describe_failure(exc))
        return _failure_payload(request, [_explain_failed_save(exc, config_path)])


def _explain_failed_save(exc: Exception, config_path: Path) -> str:
    """Say why a save failed, without a value from the configuration.

    Args:
        exc: The error that stopped the save.
        config_path: The Config Owner's configuration file.

    Returns:
        A message for the user, with what to do about it if that is known.
    """
    advice = ""
    if not isinstance(exc, OSError):
        pass
    elif exc.errno == errno.EBUSY:
        # A file that is mounted by itself cannot be replaced by another file.
        advice = " This happens if only the file is mounted in a container. Mount its directory instead."
    elif exc.errno in (errno.EACCES, errno.EPERM, errno.EROFS) and exc.filename != str(config_path):
        advice = (
            f" The program must also be allowed to write to the directory {config_path.parent}, "
            "because it makes a new file there."
        )
    return f"{_explain_failure('save', exc, config_path)} Nothing was saved.{advice}"


def _save(
    request: ValidateAndWriteRequest,
    config_path: Path,
    model: type[BaseModel],
    apply_env_overrides: Callable[[dict[str, Any]], dict[str, Any]] | None,
) -> bytes:
    """Validate and write the values of a request, and return the answer.

    See ``handle_validate_and_write``, which also answers if this raises.
    """
    current: dict[str, Any] = {}
    file_error: ConfigFileError | None = None
    try:
        current = read_config_file(config_path)
    except ConfigFileError as exc:
        file_error = exc
    if refusal := _refuse_replacement(config_path, file_error, request.keep_invalid_file_as):
        return _failure_payload(request, [refusal])

    renamed = [(entry.path, entry.was) for entry in request.renamed]
    if refusals := _refuse_renames(request):
        return _failure_payload(request, refusals)
    try:
        current = settings_renamed(current, renamed)
    except EntryNotRenamableError as exc:
        return _failure_payload(request, [str(exc)])

    if refusals := _refuse_removals(current, request):
        return _failure_payload(request, refusals)
    removed = [s.path for s in request.remove if find_setting(current, s.path) is not MISSING]
    for path in removed:
        current = settings_without(current, path)

    if apply_env_overrides is not None:
        current = apply_env_overrides(current)
    merged = unlinked(current)
    overlay_values(merged, request.values, model)

    try:
        validated = model.model_validate(merged)
    except ValidationError as exc:
        return _failure_payload(request, [_format_validation_error(error, removed) for error in exc.errors()])

    coerced_values = coerced_submission(validated.model_dump(mode="json"), request.values)
    try:
        if request.keep_invalid_file_as is not None:
            replace_keeping_original(config_path, coerced_values, request.keep_invalid_file_as)
        else:
            write_yaml_preserving_comments(config_path, coerced_values, model, removed, renamed)
    except (SettingNotRemovableError, EntryNotRenamableError, SettingsNotKeptError) as exc:
        return _failure_payload(request, [str(exc)])
    except RoundTripError as exc:
        # ruamel.yaml is stricter than PyYAML, which read the file above.
        return _failure_payload(
            request,
            [
                f"The configuration file cannot be changed{describe_place(exc)}. A setting may "
                "occur twice. Correct the file by hand. Nothing was saved."
            ],
        )
    result = ValidateAndWriteResult(request_id=request.request_id, success=True)
    return validate_and_write_result_payload(result)


def _failure_payload(request: ValidateAndWriteRequest, errors: list[str]) -> bytes:
    """Build the response to a request that wrote nothing."""
    return validate_and_write_result_payload(
        ValidateAndWriteResult(request_id=request.request_id, success=False, errors=errors)
    )


def _refuse_renames(request: ValidateAndWriteRequest) -> list[str]:
    """Say which renames do not fit the values of the request, which has the complete collections."""
    refusals = []
    for entry in request.renamed:
        *collection, name = entry.path
        entries = find_setting(request.values, collection)
        new_names = {other.path[-1] for other in request.renamed if other.path[:-1] == collection}
        if (
            not isinstance(entries, dict)
            or name not in entries
            or (entry.was in entries and entry.was not in new_names)
        ):
            refusals.append(
                f"{'.'.join(entry.path)}: The request does not say what happens to this entry. Nothing was saved."
            )
    return refusals


def _refuse_removals(current: dict[str, Any], request: ValidateAndWriteRequest) -> list[str]:
    """Say which settings must not be removed, given the settings in the file.

    Args:
        current: The settings in the file, with the new names of renamed entries.
        request: The request with the settings to remove.

    Returns:
        One message per setting, or an empty list if all can go. A setting that
        is not in the file is no reason to refuse.
    """
    refusals = []
    for setting in request.remove:
        name = ".".join(setting.path)
        value = find_setting(current, setting.path)
        if find_setting(request.values, setting.path) is not MISSING:
            refusals.append(f"{name}: The request both sets and removes this setting. Nothing was saved.")
        elif value is not MISSING and _as_sent(value) != _as_sent(setting.shown):
            refusals.append(
                f"{name}: The file has another value for this setting than the page showed, so it "
                "was not removed. Nothing was saved."
            )
    return refusals


def _as_sent(value: Any) -> str:
    """Return a value as the Config Editor receives it, for example a date as text."""
    return json.dumps(json.loads(to_json(value, inf_nan_mode="null")), sort_keys=True)


def _refuse_replacement(
    config_path: Path, file_error: ConfigFileError | None, keep_as: str | None
) -> str | None:
    """Say why a save must not go on, given the state of the file and the user's choice.

    Args:
        config_path: The Config Owner's configuration file.
        file_error: What is wrong with the file, or None if it can be read.
        keep_as: The name for the old file that the user agreed to, or None.
            It is only compared, so a request cannot choose a path.

    Returns:
        The reason to refuse, or None if the save can go on.
    """
    if file_error is None:
        if keep_as is None:
            return None
        return "The configuration file is valid again. Nothing was saved. Reload this page to see its settings."
    if keep_as is None:
        return (
            f"{file_error} Nothing was saved. Correct the file by hand, or reload this page and "
            "choose to replace it."
        )
    if keep_as != next_kept_name(config_path):
        return f"{file_error} Nothing was saved, because the files changed. Reload this page and try again."
    return None


def state_topic(owner_id: str) -> str:
    """Return the well-known retained topic a Config Owner's Operational State is published to.

    Published and cleared in lockstep with the Descriptor (see
    ``mimirheim_shared/GLOSSARY.md``'s Operational State entry and
    ``mimirheim_shared/docs/adr/0010``), but on its own topic rather than a
    field of the Descriptor: the Descriptor describes what a Config Owner
    *can* be configured as, never whether it is currently running.

    Args:
        owner_id: The Config Owner's stable identifier.

    Returns:
        The topic string, e.g. ``"mimir/config-service/mimirheim-core/state"``.
    """
    return f"{_topic_root()}/{owner_id}/state"


class OperationalState(BaseModel):
    """The payload a Config Owner publishes retained, describing its Operational State.

    See ``mimirheim_shared/GLOSSARY.md``'s Operational State, Awaiting
    Configuration, and Operational entries, and ADR-0010 and ADR-0011.

    Attributes:
        state: ``"awaiting_configuration"`` if the Config Owner's
            configuration does not yet fully validate (or does not exist),
            ``"operational"`` once it does and the Config Owner is running
            its own function.
        detail: An optional human-readable elaboration, e.g. a summary of
            why validation is failing. ``None`` when there is nothing to add.
    """

    model_config = ConfigDict(extra="forbid")

    state: Literal["awaiting_configuration", "operational"]
    detail: str | None = None


def operational_state_payload(state: OperationalState) -> bytes:
    """Serialise an OperationalState to the bytes a Config Owner publishes retained.

    Args:
        state: The OperationalState to serialise.

    Returns:
        UTF-8 encoded JSON bytes.
    """
    return state.model_dump_json().encode("utf-8")


def restart_request_topic(owner_id: str) -> str:
    """Return the well-known topic a Config Owner accepts a Restart Request on.

    See ``mimirheim_shared/GLOSSARY.md``'s Restart Request entry and
    ADR-0012: a Config Owner acts on this request by clearing its Descriptor
    and Operational State, disconnecting gracefully, and exiting, relying on
    its container supervisor to start a fresh process.

    Args:
        owner_id: The Config Owner's stable identifier.

    Returns:
        The topic string, e.g.
        ``"mimir/config-service/mimirheim-core/restart/request"``.
    """
    return f"{_topic_root()}/{owner_id}/restart/request"


def restart_response_topic(owner_id: str) -> str:
    """Return the well-known topic a Config Owner publishes a Restart Request's response to.

    Args:
        owner_id: The Config Owner's stable identifier.

    Returns:
        The topic string, e.g.
        ``"mimir/config-service/mimirheim-core/restart/response"``.
    """
    return f"{_topic_root()}/{owner_id}/restart/response"


class RestartRequest(BaseModel):
    """A Config Editor's request that a Config Owner exit for its supervisor to restart it.

    Attributes:
        request_id: Opaque string chosen by the Config Editor (e.g. a UUID),
            echoed back on the matching ``RestartResponse`` so the Editor can
            correlate a response to its request, matching
            ``ValidateAndWriteRequest``'s existing correlation shape.
    """

    model_config = ConfigDict(extra="forbid")

    request_id: str


class RestartResponse(BaseModel):
    """A Config Owner's acknowledgement of a Restart Request, published before it exits.

    Attributes:
        request_id: Echoed from the ``RestartRequest`` this response
            acknowledges.
    """

    model_config = ConfigDict(extra="forbid")

    request_id: str


def restart_response_payload(response: RestartResponse) -> bytes:
    """Serialise a RestartResponse to the bytes a Config Owner publishes.

    Args:
        response: The response to serialise.

    Returns:
        UTF-8 encoded JSON bytes.
    """
    return response.model_dump_json().encode("utf-8")
