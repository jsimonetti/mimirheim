"""Unit tests for config_editor.server.ConfigEditorServer.

Tests call `handle_request` directly for every assertion, never issuing a
real HTTP request: discovery (listing registered Config Owners, including a
real Descriptor built from mimirheim core's own Config Service `describe()`
step), Tier collapse (Expert fields rendered behind an Advanced disclosure),
and Conditional Visibility (a field hidden or shown depending on another
field's schema default). This is the same directly-call-`handle_request`
pattern the ticket's prior prototype, config_editor_v2, used (see git history
on branch `feat/config-editor-v2`; that prototype is not part of this
working tree).

`ConfigEditorServer.__init__` still binds a real listening socket (it only
ever `serve_forever()`s it once): the `server` fixture below closes that
socket on teardown so no test leaks a file descriptor, even though no test
here ever accepts a connection on it.

The `allowed_ip` restriction (do_GET/do_POST rejecting a source IP that does
not match) is exercised through `handle_request`'s own `client_ip` parameter,
not a live socket connection, keeping it on the same no-live-socket seam as
every other test here: `do_GET`/`do_POST` just forward `self.client_address[0]`
into that parameter.
"""

from __future__ import annotations

import errno
import logging
import re
import socket
import threading
import urllib.parse
from collections.abc import Iterator
from pathlib import Path
from unittest.mock import MagicMock

import pytest
import yaml

from mimirheim_shared.config_service import (
    Descriptor,
    RestartResponse,
    ValidateAndWriteRequest,
    ValidateAndWriteResult,
    build_descriptor,
    handle_validate_and_write,
)
from mimirheim_shared.field_shape import FieldShape
from mimirheim_shared.formspec import FieldSpec, FormSpec, Tier
from mimirheim_shared.visibility import Comparison, ComparisonOperator

from config_editor.config import ConfigEditorConfig
from config_editor.formspec import CONFIG_EDITOR_CONFIG_FORM_SPEC
from config_editor.registry import ConfigOwnerRegistry
from config_editor.render import RenderedGroup, build_groups
from config_editor.server import ConfigEditorServer

_BATTERIES_FIXTURE_PATH = (
    Path(__file__).parent / "fixtures" / "sample_mimirheim_config_with_batteries.yaml"
)


@pytest.fixture
def registry() -> ConfigOwnerRegistry:
    return ConfigOwnerRegistry()


@pytest.fixture
def config_service_client() -> MagicMock:
    """Fakes ConfigEditorMqttClient; submit_validate_and_write defaults to success,
    get_current_values defaults to no current values (schema defaults alone)."""
    client = MagicMock()
    client.submit_validate_and_write.return_value = ValidateAndWriteResult(request_id="req-1", success=True)
    client.get_current_values.return_value = {}
    client.submit_restart_request.return_value = RestartResponse(request_id="req-1")
    return client


@pytest.fixture
def server(registry: ConfigOwnerRegistry, config_service_client: MagicMock) -> Iterator[ConfigEditorServer]:
    instance = ConfigEditorServer(registry, config_service_client)
    yield instance
    instance._httpd.server_close()


def _get(server: ConfigEditorServer, path: str) -> tuple[int, str]:
    status, _headers, body = server.handle_request("GET", path, body=b"")
    return status, body.decode("utf-8")


def _post(server: ConfigEditorServer, path: str, form: dict[str, str]) -> tuple[int, str]:
    body = urllib.parse.urlencode(form).encode("utf-8")
    status, _headers, response_body = server.handle_request("POST", path, body=body)
    return status, response_body.decode("utf-8")


def _conditional_fieldset_tag(body: str, field_name: str) -> str:
    """Extracts a Conditional Visibility field's own opening <fieldset ...> tag.

    Used to assert on its `disabled`/`d-none` state without depending on
    attribute order, since a conditionally-visible field is always rendered
    (never omitted): render_conditional_field (owner.html) wraps it in a
    <fieldset data-conditional-field="{field_name}">.
    """
    marker = f'data-conditional-field="{field_name}"'
    marker_index = body.index(marker)
    tag_start = body.rindex("<fieldset", 0, marker_index)
    tag_end = body.index(">", marker_index)
    return body[tag_start:tag_end]


def test_index_lists_no_owners_when_registry_is_empty(server: ConfigEditorServer) -> None:
    status, body = _get(server, "/")

    assert status == 200
    assert "No configuration owners discovered yet" in body
    assert "/owners/" not in body


def test_index_lists_mimirheim_core_from_its_real_descriptor(
    registry: ConfigOwnerRegistry, server: ConfigEditorServer
) -> None:
    """Registers a real Descriptor built via mimirheim core's own describe() step."""
    from mimirheim.io import config_service as core_config_service

    descriptor = Descriptor.model_validate_json(core_config_service.payload_bytes())
    registry.update(descriptor)

    status, body = _get(server, "/")

    assert status == 200
    assert "Mimirheim" in body
    assert "/owners/mimirheim-core" in body


def test_index_lists_mimirheim_core_and_helpers_in_separate_sections(
    registry: ConfigOwnerRegistry, server: ConfigEditorServer
) -> None:
    from mimirheim.io import config_service as core_config_service

    core_descriptor = Descriptor.model_validate_json(core_config_service.payload_bytes())
    helper_descriptor = Descriptor(
        owner_id="nordpool",
        display_name="Nordpool",
        json_schema={"properties": {}},
        form_spec=FormSpec(fields={"enabled": FieldSpec(label="Enabled", description="Enabled.")}),
    )
    registry.update(core_descriptor)
    registry.update(helper_descriptor)

    status, body = _get(server, "/")

    assert status == 200
    core_index = body.index('id="core-owner-list"')
    helper_index = body.index('id="helper-owner-list"')
    core_link_index = body.index("/owners/mimirheim-core")
    helper_link_index = body.index("/owners/nordpool")
    assert core_index < helper_index
    assert core_index < core_link_index < helper_index
    assert helper_index < helper_link_index


def test_unknown_owner_page_returns_404(server: ConfigEditorServer) -> None:
    status, _body = _get(server, "/owners/does-not-exist")

    assert status == 404


def test_unknown_path_returns_404(server: ConfigEditorServer) -> None:
    status, _body = _get(server, "/nonsense")

    assert status == 404


def test_owner_page_renders_basic_fields_directly(
    registry: ConfigOwnerRegistry, server: ConfigEditorServer
) -> None:
    registry.update(
        Descriptor(
            owner_id="nordpool",
            display_name="Nordpool prices",
            json_schema={"properties": {}},
            form_spec=FormSpec(
                fields={"area": FieldSpec(label="Price area", description="Nordpool bidding area.")}
            ),
        )
    )

    status, body = _get(server, "/owners/nordpool")

    assert status == 200
    assert "Price area" in body
    assert "Nordpool bidding area." in body


def test_owner_page_collapses_expert_fields_behind_advanced_disclosure(
    registry: ConfigOwnerRegistry, server: ConfigEditorServer
) -> None:
    registry.update(
        Descriptor(
            owner_id="nordpool",
            display_name="Nordpool prices",
            json_schema={"properties": {}},
            form_spec=FormSpec(
                fields={
                    "area": FieldSpec(label="Price area", description="Nordpool bidding area.", tier=Tier.BASIC),
                    "poll_interval": FieldSpec(
                        label="Poll interval", description="Seconds between polls.", tier=Tier.EXPERT
                    ),
                }
            ),
        )
    )

    status, body = _get(server, "/owners/nordpool")

    assert status == 200
    # Basic field renders outside any <details> disclosure.
    assert body.index("Price area") < body.index("<details")
    # Expert field is inside the <details>...</details> Advanced disclosure.
    details_start = body.index("<details")
    details_end = body.index("</details>")
    assert details_start < body.index("Poll interval") < details_end
    assert "Advanced" in body[details_start:details_end]


def test_owner_page_hides_advanced_disclosure_when_no_expert_field_is_visible(
    registry: ConfigOwnerRegistry, server: ConfigEditorServer
) -> None:
    registry.update(
        Descriptor(
            owner_id="nordpool",
            display_name="Nordpool prices",
            json_schema={
                "properties": {
                    "enabled": {"type": "boolean", "default": False},
                    "poll_interval": {"type": "integer", "default": 60},
                }
            },
            form_spec=FormSpec(
                fields={
                    "enabled": FieldSpec(label="Enable it", description="Enable it.", tier=Tier.BASIC),
                    "poll_interval": FieldSpec(
                        label="Poll interval",
                        description="Seconds between polls.",
                        tier=Tier.EXPERT,
                        visible_if=Comparison(field="enabled", operator=ComparisonOperator.EQ, value=True),
                    ),
                }
            ),
        )
    )

    status, body = _get(server, "/owners/nordpool")

    assert status == 200
    details_start = body.index("<details")
    details_end = body.index(">", details_start)
    assert "d-none" in body[details_start:details_end]


def test_owner_page_applies_conditional_visibility(
    registry: ConfigOwnerRegistry, server: ConfigEditorServer
) -> None:
    registry.update(
        Descriptor(
            owner_id="homeassistant-helper",
            display_name="HA helper",
            json_schema={
                "properties": {
                    "enabled": {"type": "boolean", "default": False},
                    "discovery_prefix": {"type": "string", "default": "homeassistant"},
                }
            },
            form_spec=FormSpec(
                fields={
                    "enabled": FieldSpec(label="Enable HA discovery", description="Turn on autodiscovery."),
                    "discovery_prefix": FieldSpec(
                        label="Discovery prefix",
                        description="HA discovery topic prefix.",
                        visible_if=Comparison(field="enabled", operator=ComparisonOperator.EQ, value=True),
                    ),
                }
            ),
        )
    )

    status, body = _get(server, "/owners/homeassistant-helper")

    assert status == 200
    assert "Enable HA discovery" in body
    # The field is still rendered (never omitted), so visibility.js can
    # reveal it live on change; it starts inside a disabled/hidden fieldset.
    assert "Discovery prefix" in body
    tag = _conditional_fieldset_tag(body, "discovery_prefix")
    assert "disabled" in tag
    assert "d-none" in tag


def test_owner_page_shows_conditionally_visible_field_when_condition_holds(
    registry: ConfigOwnerRegistry, server: ConfigEditorServer
) -> None:
    registry.update(
        Descriptor(
            owner_id="homeassistant-helper",
            display_name="HA helper",
            json_schema={
                "properties": {
                    "enabled": {"type": "boolean", "default": True},
                    "discovery_prefix": {"type": "string", "default": "homeassistant"},
                }
            },
            form_spec=FormSpec(
                fields={
                    "enabled": FieldSpec(label="Enable HA discovery", description="Turn on autodiscovery."),
                    "discovery_prefix": FieldSpec(
                        label="Discovery prefix",
                        description="HA discovery topic prefix.",
                        visible_if=Comparison(field="enabled", operator=ComparisonOperator.EQ, value=True),
                    ),
                }
            ),
        )
    )

    status, body = _get(server, "/owners/homeassistant-helper")

    assert status == 200
    assert "Discovery prefix" in body
    tag = _conditional_fieldset_tag(body, "discovery_prefix")
    assert "disabled" not in tag
    assert "d-none" not in tag


def _register_optional_object_owner(registry: ConfigOwnerRegistry) -> None:
    registry.update(
        Descriptor(
            owner_id="owner-with-optional",
            display_name="Owner with optional section",
            json_schema={"properties": {}},
            form_spec=FormSpec(
                fields={
                    "balanced_weights": FieldSpec(
                        label="Balanced weights",
                        description="Optional weighting.",
                        shape=FieldShape.OPTIONAL_OBJECT,
                        nested_form_spec=FormSpec(
                            fields={
                                "cost_weight": FieldSpec(label="Cost weight", description="Weight.")
                            }
                        ),
                    )
                }
            ),
        )
    )


def test_presence_toggle_renders_a_disabled_hidden_fieldset_when_currently_absent(
    registry: ConfigOwnerRegistry, server: ConfigEditorServer, config_service_client: MagicMock
) -> None:
    _register_optional_object_owner(registry)
    config_service_client.get_current_values.return_value = {"balanced_weights": None}

    status, body = _get(server, "/owners/owner-with-optional")

    assert status == 200
    assert 'data-presence-toggle' in body
    assert 'name="balanced_weights"' in body
    assert "checked" not in body.split("data-presence-toggle", 1)[1].split(">", 1)[0]
    assert "hidden disabled>" in body


def test_presence_toggle_renders_an_enabled_visible_fieldset_when_currently_present(
    registry: ConfigOwnerRegistry, server: ConfigEditorServer, config_service_client: MagicMock
) -> None:
    _register_optional_object_owner(registry)
    config_service_client.get_current_values.return_value = {
        "balanced_weights": {"cost_weight": 0.5}
    }

    status, body = _get(server, "/owners/owner-with-optional")

    assert status == 200
    assert "hidden disabled>" not in body
    assert 'name="balanced_weights.cost_weight"' in body


def test_presence_toggle_javascript_is_present_exactly_once(
    registry: ConfigOwnerRegistry, server: ConfigEditorServer, config_service_client: MagicMock
) -> None:
    _register_optional_object_owner(registry)
    config_service_client.get_current_values.return_value = {"balanced_weights": None}

    status, body = _get(server, "/owners/owner-with-optional")

    assert status == 200
    # The <input> attribute, the Presence Toggle change handler's own JS
    # selector, and readFieldValue's own JS selector (Conditional Visibility
    # reads a Presence Toggle's checked state as its sibling value) -- one
    # occurrence each, not duplicated per rendered field.
    assert body.count("data-presence-toggle") == 3
    assert "addEventListener(\"change\"" in body


def test_presence_toggle_renders_as_a_bootstrap_switch(
    registry: ConfigOwnerRegistry, server: ConfigEditorServer, config_service_client: MagicMock
) -> None:
    _register_optional_object_owner(registry)
    config_service_client.get_current_values.return_value = {"balanced_weights": None}

    status, body = _get(server, "/owners/owner-with-optional")

    assert status == 200
    assert "form-switch" in body
    assert 'role="switch"' in body


def _register_boolean_owner(registry: ConfigOwnerRegistry) -> None:
    registry.update(
        Descriptor(
            owner_id="ha-helper",
            display_name="HA helper",
            json_schema={"properties": {"enabled": {"type": "boolean"}}},
            form_spec=FormSpec(fields={"enabled": FieldSpec(label="Enabled", description="Turn it on.")}),
        )
    )


def test_boolean_field_renders_as_a_bootstrap_switch_not_a_plain_checkbox(
    registry: ConfigOwnerRegistry, server: ConfigEditorServer, config_service_client: MagicMock
) -> None:
    _register_boolean_owner(registry)
    config_service_client.get_current_values.return_value = {"enabled": True}

    status, body = _get(server, "/owners/ha-helper")

    assert status == 200
    assert 'type="checkbox"' in body
    assert "form-switch" in body
    assert 'role="switch"' in body
    assert 'checked' in body


def test_boolean_field_renders_a_hidden_false_fallback_after_the_checkbox(
    registry: ConfigOwnerRegistry, server: ConfigEditorServer, config_service_client: MagicMock
) -> None:
    _register_boolean_owner(registry)
    config_service_client.get_current_values.return_value = {"enabled": True}

    status, body = _get(server, "/owners/ha-helper")

    assert status == 200
    assert '<input type="hidden" name="enabled" value="false">' in body
    # The checkbox must precede its hidden fallback in document order: a
    # browser submits same-named fields in document order, and
    # _parse_form_body keeps only the first value, so a checked box's "on"
    # has to arrive before the fallback's "false" for the checked state to
    # win.
    assert body.index('type="checkbox"') < body.index('type="hidden" name="enabled"')


def test_unchecking_a_boolean_field_submits_false_rather_than_omitting_it(
    registry: ConfigOwnerRegistry, server: ConfigEditorServer, config_service_client: MagicMock
) -> None:
    _register_boolean_owner(registry)
    # An unchecked switch sends nothing at all; only its hidden fallback is
    # submitted, matching what a real browser would send.
    status, _body = _post(server, "/owners/ha-helper", {"enabled": "false"})

    assert status == 200
    config_service_client.submit_validate_and_write.assert_called_once_with(
        "ha-helper", {"enabled": "false"}, keep_invalid_file_as=None, remove=[], renamed=[]
    )


def test_checking_a_boolean_field_submits_on_even_with_the_hidden_fallback_present(
    registry: ConfigOwnerRegistry, server: ConfigEditorServer, config_service_client: MagicMock
) -> None:
    _register_boolean_owner(registry)
    # Mimics a real browser submitting a *checked* switch: both the checkbox
    # ("on") and its hidden false-fallback are sent, in the document order
    # they are rendered in (checkbox first).
    body = urllib.parse.urlencode([("enabled", "on"), ("enabled", "false")]).encode("utf-8")

    status, _headers, _response_body = server.handle_request("POST", "/owners/ha-helper", body=body)

    assert status == 200
    config_service_client.submit_validate_and_write.assert_called_once_with(
        "ha-helper", {"enabled": "on"}, keep_invalid_file_as=None, remove=[], renamed=[]
    )


def _register_numeric_owner(registry: ConfigOwnerRegistry, *, field_schema: dict) -> None:
    registry.update(
        Descriptor(
            owner_id="numeric-owner",
            display_name="Numeric owner",
            json_schema={"properties": {"value": field_schema}},
            form_spec=FormSpec(fields={"value": FieldSpec(label="Value", description="A number.")}),
        )
    )


def test_integer_field_renders_number_input_with_step_one(
    registry: ConfigOwnerRegistry, server: ConfigEditorServer
) -> None:
    _register_numeric_owner(registry, field_schema={"type": "integer"})

    status, body = _get(server, "/owners/numeric-owner")

    assert status == 200
    assert 'type="number"' in body
    assert 'step="1"' in body


def test_float_field_renders_number_input_with_step_any(
    registry: ConfigOwnerRegistry, server: ConfigEditorServer
) -> None:
    _register_numeric_owner(registry, field_schema={"type": "number"})

    status, body = _get(server, "/owners/numeric-owner")

    assert status == 200
    assert 'type="number"' in body
    assert 'step="any"' in body


def test_float_field_with_multiple_of_uses_it_as_step(
    registry: ConfigOwnerRegistry, server: ConfigEditorServer
) -> None:
    _register_numeric_owner(registry, field_schema={"type": "number", "multipleOf": 0.05})

    status, body = _get(server, "/owners/numeric-owner")

    assert status == 200
    assert 'step="0.05"' in body


def test_numeric_field_with_ge_le_renders_matching_min_max(
    registry: ConfigOwnerRegistry, server: ConfigEditorServer
) -> None:
    _register_numeric_owner(registry, field_schema={"type": "integer", "minimum": 1, "maximum": 65535})

    status, body = _get(server, "/owners/numeric-owner")

    assert status == 200
    assert 'min="1"' in body
    assert 'max="65535"' in body


def test_numeric_field_with_no_declared_bound_has_no_min_or_max_attribute(
    registry: ConfigOwnerRegistry, server: ConfigEditorServer
) -> None:
    _register_numeric_owner(registry, field_schema={"type": "number"})

    status, body = _get(server, "/owners/numeric-owner")

    assert status == 200
    assert "min=" not in body
    assert "max=" not in body


def _register_suggested_value_owner(registry: ConfigOwnerRegistry) -> None:
    registry.update(
        Descriptor(
            owner_id="suggested-owner",
            display_name="Suggested owner",
            json_schema={"properties": {"import_limit_kw": {"type": "number"}}},
            form_spec=FormSpec(
                fields={
                    "import_limit_kw": FieldSpec(
                        label="Import limit", description="Grid import limit in kW.", suggested_value=5000
                    )
                }
            ),
        )
    )


def test_scalar_field_with_suggested_value_renders_it_as_help_text(
    registry: ConfigOwnerRegistry, server: ConfigEditorServer
) -> None:
    _register_suggested_value_owner(registry)

    status, body = _get(server, "/owners/suggested-owner")

    assert status == 200
    assert "Suggested: 5000" in body


def test_suggested_value_never_prefills_the_input(
    registry: ConfigOwnerRegistry, server: ConfigEditorServer
) -> None:
    _register_suggested_value_owner(registry)

    status, body = _get(server, "/owners/suggested-owner")

    assert status == 200
    assert 'value="5000"' not in body


def test_field_with_on_disk_value_and_suggested_value_shows_on_disk_value_not_suggestion(
    registry: ConfigOwnerRegistry, server: ConfigEditorServer, config_service_client: MagicMock
) -> None:
    _register_suggested_value_owner(registry)
    config_service_client.get_current_values.return_value = {"import_limit_kw": 7500}

    status, body = _get(server, "/owners/suggested-owner")

    assert status == 200
    assert 'value="7500"' in body
    assert 'value="5000"' not in body
    assert "Suggested: 5000" in body


def test_suggested_value_is_not_rendered_for_nested_object_field(
    registry: ConfigOwnerRegistry, server: ConfigEditorServer
) -> None:
    registry.update(
        Descriptor(
            owner_id="nested-suggested",
            display_name="Nested suggested",
            json_schema={"properties": {}},
            form_spec=FormSpec(
                fields={
                    "mqtt": FieldSpec(
                        label="MQTT",
                        description="Broker connection.",
                        shape=FieldShape.NESTED_OBJECT,
                        suggested_value="ignored",
                        nested_form_spec=FormSpec(
                            fields={"host": FieldSpec(label="Host", description="Broker host.")}
                        ),
                    )
                }
            ),
        )
    )

    status, body = _get(server, "/owners/nested-suggested")

    assert status == 200
    assert "Suggested:" not in body


def test_suggested_value_is_not_rendered_for_named_collection_field(
    registry: ConfigOwnerRegistry, server: ConfigEditorServer
) -> None:
    registry.update(
        Descriptor(
            owner_id="named-collection-suggested",
            display_name="Named collection suggested",
            json_schema={
                "properties": {
                    "batteries": {"type": "object", "additionalProperties": {"$ref": "#/$defs/Battery"}}
                },
                "$defs": {"Battery": {"type": "object", "properties": {"capacity_kwh": {"type": "number"}}}},
            },
            form_spec=FormSpec(
                fields={
                    "batteries": FieldSpec(
                        label="Batteries",
                        description="Named battery devices.",
                        shape=FieldShape.NAMED_COLLECTION,
                        suggested_value="ignored",
                        nested_form_spec=FormSpec(
                            fields={
                                "capacity_kwh": FieldSpec(label="Capacity", description="Usable capacity in kWh.")
                            }
                        ),
                    )
                }
            ),
        )
    )

    status, body = _get(server, "/owners/named-collection-suggested")

    assert status == 200
    assert "Suggested:" not in body


def test_suggested_value_is_not_rendered_for_ordered_collection_field(
    registry: ConfigOwnerRegistry, server: ConfigEditorServer
) -> None:
    registry.update(
        Descriptor(
            owner_id="ordered-collection-suggested",
            display_name="Ordered collection suggested",
            json_schema={
                "properties": {"charge_segments": {"type": "array", "items": {"$ref": "#/$defs/Segment"}}},
                "$defs": {"Segment": {"type": "object", "properties": {"power_max_kw": {"type": "number"}}}},
            },
            form_spec=FormSpec(
                fields={
                    "charge_segments": FieldSpec(
                        label="Charge segments",
                        description="Piecewise charge efficiency.",
                        shape=FieldShape.ORDERED_COLLECTION,
                        suggested_value="ignored",
                        nested_form_spec=FormSpec(
                            fields={
                                "power_max_kw": FieldSpec(label="Max power", description="Max power in kW.")
                            }
                        ),
                    )
                }
            ),
        )
    )

    status, body = _get(server, "/owners/ordered-collection-suggested")

    assert status == 200
    assert "Suggested:" not in body


def _register_named_collection_owner(
    registry: ConfigOwnerRegistry, config_service_client: MagicMock
) -> None:
    registry.update(
        Descriptor(
            owner_id="named-collection-owner",
            display_name="Named collection owner",
            json_schema={
                "properties": {
                    "batteries": {"type": "object", "additionalProperties": {"$ref": "#/$defs/Battery"}}
                },
                "$defs": {"Battery": {"type": "object", "properties": {"capacity_kwh": {"type": "number"}}}},
            },
            form_spec=FormSpec(
                fields={
                    "batteries": FieldSpec(
                        label="Batteries",
                        description="Named battery devices.",
                        shape=FieldShape.NAMED_COLLECTION,
                        nested_form_spec=FormSpec(
                            fields={
                                "capacity_kwh": FieldSpec(label="Capacity", description="Usable capacity in kWh.")
                            }
                        ),
                    )
                }
            ),
        )
    )
    config_service_client.get_current_values.return_value = {"batteries": {"battery_main": {"capacity_kwh": 5.0}}}


def test_named_collection_renders_add_remove_and_rename_scaffolding(
    registry: ConfigOwnerRegistry, server: ConfigEditorServer, config_service_client: MagicMock
) -> None:
    _register_named_collection_owner(registry, config_service_client)

    status, body = _get(server, "/owners/named-collection-owner")

    assert status == 200
    assert 'data-add-entry' in body
    assert 'data-collection-shape="named_collection"' in body
    assert 'data-entries' in body
    assert '<template data-entry-template>' in body
    assert 'data-remove-entry' in body
    # A Named Collection entry's identifying field is a rename input, not a
    # static label: position carries no meaning for it (ADR-0008), and it
    # never gets reorder controls either (ticket 07), for the same reason.
    # (The shared <script> block always mentions the data-move-entry
    # selector string, so scope that check to the form markup preceding it.)
    assert 'data-entry-name-input' in body
    assert 'value="battery_main"' in body
    assert 'data-move-entry' not in body.split("<script>", 1)[0]


def _register_ordered_collection_owner(
    registry: ConfigOwnerRegistry, config_service_client: MagicMock
) -> None:
    registry.update(
        Descriptor(
            owner_id="ordered-collection-owner",
            display_name="Ordered collection owner",
            json_schema={
                "properties": {"charge_segments": {"type": "array", "items": {"$ref": "#/$defs/Segment"}}},
                "$defs": {"Segment": {"type": "object", "properties": {"power_max_kw": {"type": "number"}}}},
            },
            form_spec=FormSpec(
                fields={
                    "charge_segments": FieldSpec(
                        label="Charge segments",
                        description="Piecewise charge efficiency.",
                        shape=FieldShape.ORDERED_COLLECTION,
                        nested_form_spec=FormSpec(
                            fields={
                                "power_max_kw": FieldSpec(label="Max power", description="Max power in kW.")
                            }
                        ),
                    )
                }
            ),
        )
    )
    config_service_client.get_current_values.return_value = {"charge_segments": [{"power_max_kw": 2.5}]}


def test_ordered_collection_renders_add_and_remove_scaffolding_but_no_rename_input(
    registry: ConfigOwnerRegistry, server: ConfigEditorServer, config_service_client: MagicMock
) -> None:
    _register_ordered_collection_owner(registry, config_service_client)

    status, body = _get(server, "/owners/ordered-collection-owner")

    assert status == 200
    assert 'data-add-entry' in body
    assert 'data-collection-shape="ordered_collection"' in body
    assert 'data-entries' in body
    assert '<template data-entry-template>' in body
    assert 'data-remove-entry' in body
    # An Ordered Collection entry is position-identified: no rename input,
    # it keeps its static "#N" legend, and it gets Move up/down controls
    # (ticket 07) instead of a rename input. (The shared <script> block
    # always mentions the data-entry-name-input selector string, so scope
    # the check to the form markup preceding it.)
    form_markup = body.split("<script>", 1)[0]
    assert 'data-entry-name-input' not in form_markup
    assert '>#1<' in body
    assert 'data-move-entry="up"' in body
    assert 'data-move-entry="down"' in body


def _register_scalar_list_owner(registry: ConfigOwnerRegistry, config_service_client: MagicMock) -> None:
    registry.update(
        Descriptor(
            owner_id="scalar-list-owner",
            display_name="Scalar list owner",
            json_schema={
                "properties": {
                    "production_stages": {"type": "array", "items": {"type": "number"}}
                }
            },
            form_spec=FormSpec(
                fields={
                    "production_stages": FieldSpec(
                        label="Production stages",
                        description="Discrete power levels.",
                        shape=FieldShape.SCALAR_LIST,
                    )
                }
            ),
        )
    )
    config_service_client.get_current_values.return_value = {"production_stages": [0.0, 1.5]}


def test_scalar_list_renders_bare_inputs_with_add_move_and_remove_scaffolding_but_no_rename_input(
    registry: ConfigOwnerRegistry, server: ConfigEditorServer, config_service_client: MagicMock
) -> None:
    _register_scalar_list_owner(registry, config_service_client)

    status, body = _get(server, "/owners/scalar-list-owner")

    assert status == 200
    assert 'data-add-entry' in body
    assert 'data-collection-shape="scalar_list"' in body
    assert 'data-entries' in body
    assert '<template data-entry-template>' in body
    assert 'data-remove-entry' in body
    # A Scalar List entry is a bare value with no nested FormSpec: no rename
    # input and no render_groups recursion, just the widget itself plus Move
    # up/down (order matters, like an Ordered Collection) and Remove.
    form_markup = body.split("<script>", 1)[0]
    assert 'data-entry-name-input' not in form_markup
    assert 'data-move-entry="up"' in body
    assert 'data-move-entry="down"' in body
    assert 'name="production_stages.0"' in body
    assert 'value="0.0"' in body
    assert 'name="production_stages.1"' in body
    assert 'value="1.5"' in body


def test_scalar_list_submission_rebuilds_the_list_from_indexed_bare_inputs(
    registry: ConfigOwnerRegistry, server: ConfigEditorServer, config_service_client: MagicMock
) -> None:
    _register_scalar_list_owner(registry, config_service_client)

    status, _body = _post(
        server,
        "/owners/scalar-list-owner",
        {"production_stages.0": "0.0", "production_stages.1": "1.5", "production_stages.2": "3.0"},
    )

    assert status == 200
    config_service_client.submit_validate_and_write.assert_called_once_with(
        "scalar-list-owner", {"production_stages": ["0.0", "1.5", "3.0"]}, keep_invalid_file_as=None, remove=[], renamed=[]
    )


def test_suggested_value_is_not_rendered_for_optional_object_field(
    registry: ConfigOwnerRegistry, server: ConfigEditorServer
) -> None:
    registry.update(
        Descriptor(
            owner_id="optional-object-suggested",
            display_name="Optional object suggested",
            json_schema={"properties": {}},
            form_spec=FormSpec(
                fields={
                    "balanced_weights": FieldSpec(
                        label="Balanced weights",
                        description="Optional weighting.",
                        shape=FieldShape.OPTIONAL_OBJECT,
                        suggested_value="ignored",
                        nested_form_spec=FormSpec(
                            fields={"cost_weight": FieldSpec(label="Cost weight", description="Weight.")}
                        ),
                    )
                }
            ),
        )
    )

    status, body = _get(server, "/owners/optional-object-suggested")

    assert status == 200
    assert "Suggested:" not in body


def test_owner_page_with_no_tab_set_renders_no_tab_nav(
    registry: ConfigOwnerRegistry, server: ConfigEditorServer
) -> None:
    registry.update(
        Descriptor(
            owner_id="nordpool",
            display_name="Nordpool prices",
            json_schema={"properties": {}},
            form_spec=FormSpec(
                fields={"area": FieldSpec(label="Price area", description="Nordpool bidding area.")}
            ),
        )
    )

    status, body = _get(server, "/owners/nordpool")

    assert status == 200
    assert "Price area" in body
    assert 'ul class="nav' not in body


def test_owner_page_with_multiple_tabs_renders_a_clickable_top_level_nav(
    registry: ConfigOwnerRegistry, server: ConfigEditorServer
) -> None:
    registry.update(
        Descriptor(
            owner_id="multi-tab-owner",
            display_name="Multi tab owner",
            json_schema={"properties": {}},
            form_spec=FormSpec(
                fields={
                    "host": FieldSpec(label="Host", description="Broker host.", tab="MQTT"),
                    "batteries": FieldSpec(label="Batteries", description="Battery devices.", tab="Devices"),
                }
            ),
        )
    )

    status, body = _get(server, "/owners/multi-tab-owner")

    assert status == 200
    assert body.count("data-tab-toggle") >= 2
    assert ">MQTT<" in body
    assert ">Devices<" in body
    assert "Host" in body
    assert "Batteries" in body


def test_owner_page_with_multiple_subtabs_in_one_tab_renders_a_nested_nav(
    registry: ConfigOwnerRegistry, server: ConfigEditorServer
) -> None:
    registry.update(
        Descriptor(
            owner_id="subtab-owner",
            display_name="Subtab owner",
            json_schema={"properties": {}},
            form_spec=FormSpec(
                fields={
                    "battery_capacity": FieldSpec(
                        label="Battery capacity",
                        description="kWh.",
                        tab="Devices",
                        subtab="Battery",
                    ),
                    "ev_capacity": FieldSpec(
                        label="EV capacity", description="kWh.", tab="Devices", subtab="EV"
                    ),
                }
            ),
        )
    )

    status, body = _get(server, "/owners/subtab-owner")

    assert status == 200
    assert ">Battery<" in body
    assert ">EV<" in body
    assert "Battery capacity" in body
    assert "EV capacity" in body


def test_owner_page_with_one_tab_and_one_subtab_renders_no_nav_at_all(
    registry: ConfigOwnerRegistry, server: ConfigEditorServer
) -> None:
    registry.update(
        Descriptor(
            owner_id="single-tab-subtab-owner",
            display_name="Single tab/subtab owner",
            json_schema={"properties": {}},
            form_spec=FormSpec(
                fields={
                    "host": FieldSpec(
                        label="Host", description="Broker host.", tab="MQTT", subtab="Connection"
                    ),
                }
            ),
        )
    )

    status, body = _get(server, "/owners/single-tab-subtab-owner")

    assert status == 200
    assert "Host" in body
    assert 'ul class="nav' not in body


def test_owner_page_with_single_ungrouped_group_renders_no_group_heading(
    registry: ConfigOwnerRegistry, server: ConfigEditorServer
) -> None:
    registry.update(
        Descriptor(
            owner_id="ungrouped-owner",
            display_name="Ungrouped owner",
            json_schema={"properties": {}},
            form_spec=FormSpec(
                fields={"area": FieldSpec(label="Price area", description="Nordpool bidding area.")}
            ),
        )
    )

    status, body = _get(server, "/owners/ungrouped-owner")

    assert status == 200
    assert "Price area" in body
    assert ">General<" not in body


def test_owner_page_with_one_explicit_group_still_renders_its_heading(
    registry: ConfigOwnerRegistry, server: ConfigEditorServer
) -> None:
    registry.update(
        Descriptor(
            owner_id="one-group-owner",
            display_name="One group owner",
            json_schema={"properties": {}},
            form_spec=FormSpec(
                fields={
                    "area": FieldSpec(
                        label="Price area", description="Nordpool bidding area.", group="Capabilities"
                    )
                }
            ),
        )
    )

    status, body = _get(server, "/owners/one-group-owner")

    assert status == 200
    assert ">Capabilities<" in body


def _register_single_tab_owner(registry: ConfigOwnerRegistry) -> None:
    registry.update(
        Descriptor(
            owner_id="single-tab-owner",
            display_name="Single tab owner",
            json_schema={"properties": {}},
            form_spec=FormSpec(fields={"area": FieldSpec(label="Price area", description="Bidding area.")}),
        )
    )


def _register_multi_tab_owner(registry: ConfigOwnerRegistry) -> None:
    registry.update(
        Descriptor(
            owner_id="multi-tab-owner",
            display_name="Multi tab owner",
            json_schema={"properties": {}},
            form_spec=FormSpec(
                fields={
                    "host": FieldSpec(label="Host", description="Broker host.", tab="MQTT"),
                    "batteries": FieldSpec(label="Batteries", description="Battery devices.", tab="Devices"),
                }
            ),
        )
    )


def test_owner_page_header_holds_back_link_title_and_stays_pinned(
    registry: ConfigOwnerRegistry, server: ConfigEditorServer
) -> None:
    _register_single_tab_owner(registry)

    status, body = _get(server, "/owners/single-tab-owner")

    assert status == 200
    assert "<header" in body and "</header>" in body
    header = body[body.index("<header") : body.index("</header>")]
    assert "sticky-top" in header.split(">", 1)[0]
    assert "Back to Config Owners" in header
    assert "Single tab owner" in header


def test_owner_page_action_bar_has_enabled_save_restart_and_three_disabled_placeholders(
    registry: ConfigOwnerRegistry, server: ConfigEditorServer
) -> None:
    _register_single_tab_owner(registry)

    status, body = _get(server, "/owners/single-tab-owner")

    assert status == 200
    header = body[body.index("<header") : body.index("</header>")]
    assert '<button type="submit" form="owner-form" class="btn btn-primary">Save</button>' in header
    for label in ("Diff", "Validate", "Commit"):
        assert (
            f'<button type="button" class="btn btn-outline-secondary" disabled '
            f'title="Not yet implemented">{label}</button>' in header
        )
    assert 'data-restart-trigger' in header
    assert '>Restart</button>' in header
    assert 'title="Not yet implemented">Restart</button>' not in header


def test_owner_page_top_level_tab_nav_is_pinned_inside_header_not_its_content(
    registry: ConfigOwnerRegistry, server: ConfigEditorServer
) -> None:
    _register_multi_tab_owner(registry)

    status, body = _get(server, "/owners/multi-tab-owner")

    assert status == 200
    header = body[body.index("<header") : body.index("</header>")]
    after_header = body[body.index("</header>") :]
    assert ">MQTT<" in header
    assert ">Devices<" in header
    # The tab nav's own content (the fields) scrolls beneath the header, not inside it.
    assert "Host" not in header
    assert "Batteries" not in header
    assert "Host" in after_header
    assert "Batteries" in after_header


def test_owner_page_subtab_nav_and_fields_scroll_beneath_the_header(
    registry: ConfigOwnerRegistry, server: ConfigEditorServer
) -> None:
    registry.update(
        Descriptor(
            owner_id="subtab-owner",
            display_name="Subtab owner",
            json_schema={"properties": {}},
            form_spec=FormSpec(
                fields={
                    "battery_capacity": FieldSpec(
                        label="Battery capacity", description="kWh.", tab="Devices", subtab="Battery"
                    ),
                    "ev_capacity": FieldSpec(
                        label="EV capacity", description="kWh.", tab="Devices", subtab="EV"
                    ),
                }
            ),
        )
    )

    status, body = _get(server, "/owners/subtab-owner")

    assert status == 200
    after_header = body[body.index("</header>") :]
    assert ">Battery<" in after_header
    assert ">EV<" in after_header
    assert "Battery capacity" in after_header
    assert "EV capacity" in after_header


def test_owner_page_save_button_also_remains_at_the_bottom_of_the_form(
    registry: ConfigOwnerRegistry, server: ConfigEditorServer
) -> None:
    _register_single_tab_owner(registry)

    status, body = _get(server, "/owners/single-tab-owner")

    assert status == 200
    assert body.count(">Save</button>") == 2
    after_header = body[body.index("</header>") :]
    assert ">Save</button>" in after_header


def test_owner_page_clicking_tab_toggle_javascript_still_targets_the_relocated_content(
    registry: ConfigOwnerRegistry, server: ConfigEditorServer
) -> None:
    """The top-level nav now lives in <header> while its tab-content sits after
    it in the DOM, no longer as siblings, so the click handler must resolve the
    content by id rather than by nextElementSibling."""
    _register_multi_tab_owner(registry)

    status, body = _get(server, "/owners/multi-tab-owner")

    assert status == 200
    assert "data-tab-content-ref" in body
    assert 'id="top-level-tab-content"' in body


def _register_nordpool(registry: ConfigOwnerRegistry) -> None:
    registry.update(
        Descriptor(
            owner_id="nordpool",
            display_name="Nordpool prices",
            json_schema={"properties": {"area": {"type": "string", "default": "SE1"}}},
            form_spec=FormSpec(
                fields={"area": FieldSpec(label="Price area", description="Nordpool bidding area.")}
            ),
        )
    )


def test_post_unknown_owner_returns_404(server: ConfigEditorServer) -> None:
    status, _body = _post(server, "/owners/does-not-exist", {"area": "SE3"})

    assert status == 404


def test_post_success_shows_confirmation_and_forwards_values(
    registry: ConfigOwnerRegistry, server: ConfigEditorServer, config_service_client: MagicMock
) -> None:
    _register_nordpool(registry)

    status, body = _post(server, "/owners/nordpool", {"area": "SE3"})

    assert status == 200
    assert "Saved" in body
    assert "restart is required" in body
    config_service_client.submit_validate_and_write.assert_called_once_with(
        "nordpool", {"area": "SE3"}, keep_invalid_file_as=None, remove=[], renamed=[]
    )
    config_service_client.submit_restart_request.assert_not_called()


def test_post_restart_requests_restart_and_shows_confirmation(
    registry: ConfigOwnerRegistry, server: ConfigEditorServer, config_service_client: MagicMock
) -> None:
    _register_nordpool(registry)

    status, body = _post(server, "/owners/nordpool/restart", {})

    assert status == 200
    assert "Restart requested." in body
    config_service_client.submit_restart_request.assert_called_once_with("nordpool")


def test_post_restart_unknown_owner_returns_404(server: ConfigEditorServer) -> None:
    status, _body = _post(server, "/owners/does-not-exist/restart", {})

    assert status == 404


def test_post_restart_timeout_shows_error(
    registry: ConfigOwnerRegistry, server: ConfigEditorServer, config_service_client: MagicMock
) -> None:
    _register_nordpool(registry)
    config_service_client.submit_restart_request.side_effect = TimeoutError("no response")

    status, body = _post(server, "/owners/nordpool/restart", {})

    assert status == 200
    assert "Timed out waiting for a restart acknowledgement" in body


def test_post_validation_failure_shows_errors_and_keeps_submitted_values(
    registry: ConfigOwnerRegistry, server: ConfigEditorServer, config_service_client: MagicMock
) -> None:
    _register_nordpool(registry)
    config_service_client.submit_validate_and_write.return_value = ValidateAndWriteResult(
        request_id="req-1", success=False, errors=["area: not a valid bidding area"]
    )

    status, body = _post(server, "/owners/nordpool", {"area": "NOT-AN-AREA"})

    assert status == 200
    assert "area: not a valid bidding area" in body
    assert 'value="NOT-AN-AREA"' in body


def test_get_fetches_and_renders_current_values(
    registry: ConfigOwnerRegistry, server: ConfigEditorServer, config_service_client: MagicMock
) -> None:
    _register_nordpool(registry)
    config_service_client.get_current_values.return_value = {"area": "SE1"}

    status, body = _get(server, "/owners/nordpool")

    assert status == 200
    config_service_client.get_current_values.assert_called_once_with("nordpool")
    assert 'value="SE1"' in body


def _flatten_leaf_values(groups: list[RenderedGroup]) -> dict[str, str]:
    """Collects every leaf field's dotted name/value from a rendered tree.

    Mirrors exactly what a real browser submits for the same rendered page
    (every `<input>`/`<select>`, at every nesting level), without scraping
    the rendered HTML itself.
    """
    values: dict[str, str] = {}
    for group in groups:
        for rendered_field in (*group.basic_fields, *group.expert_fields):
            if rendered_field.entries is not None:
                for entry in rendered_field.entries:
                    values.update(_flatten_leaf_values(entry.groups))
            elif rendered_field.nested_groups is not None:
                values.update(_flatten_leaf_values(rendered_field.nested_groups))
            elif rendered_field.value is not None:
                values[rendered_field.name] = str(rendered_field.value)
    return values


def test_e2e_editing_a_nested_named_collection_field_round_trips(
    registry: ConfigOwnerRegistry, tmp_path: Path
) -> None:
    """Ticket 08's own end-to-end criterion: editing one battery's
    capacity_kwh round-trips through discovery, render, submit, and
    validate_and_write, leaving the sibling battery and unrelated fields
    (mqtt.host, its comment) untouched."""
    from mimirheim.config.schema import MimirheimConfig
    from mimirheim.io import config_service as core_config_service

    config_path = tmp_path / "mimirheim.yaml"
    config_path.write_text(_BATTERIES_FIXTURE_PATH.read_text())

    descriptor = Descriptor.model_validate_json(core_config_service.payload_bytes())
    registry.update(descriptor)

    config_service_client = MagicMock()
    config_service_client.get_current_values.side_effect = lambda owner_id, timeout=10.0: (
        yaml.safe_load(config_path.read_text()) or {}
    )

    def _submit(owner_id: str, values: dict, **_options: object) -> ValidateAndWriteResult:
        request = ValidateAndWriteRequest(request_id="req-1", values=values)
        response = handle_validate_and_write(
            request.model_dump_json().encode("utf-8"), config_path, MimirheimConfig
        )
        return ValidateAndWriteResult.model_validate_json(response)

    config_service_client.submit_validate_and_write.side_effect = _submit

    server = ConfigEditorServer(registry, config_service_client)
    try:
        # Discovery + render.
        status, body = _get(server, "/owners/mimirheim-core")
        assert status == 200
        assert "battery_main" in body
        assert "battery_sos2_example" in body
        assert 'name="batteries.battery_main.capacity_kwh"' in body

        # Build the full submission exactly as the rendered page would, then
        # change only one nested field.
        current_values = config_service_client.get_current_values("mimirheim-core")
        form = _flatten_leaf_values(build_groups(descriptor, values=current_values))
        form["batteries.battery_main.capacity_kwh"] = "6.0"

        status, body = _post(server, "/owners/mimirheim-core", form)

        assert status == 200
        assert "Saved" in body
        config_service_client.submit_validate_and_write.assert_called_once()

        written = yaml.safe_load(config_path.read_text())
        assert written["batteries"]["battery_main"]["capacity_kwh"] == 6.0
        # Sibling entry and unrelated top-level field survive untouched.
        assert written["batteries"]["battery_sos2_example"]["capacity_kwh"] == 10.0
        assert written["mqtt"]["host"] == "localhost"
        raw = config_path.read_text()
        assert "# usable capacity" in raw
    finally:
        server._httpd.server_close()


def test_e2e_named_collection_with_a_different_key_set_round_trips(
    registry: ConfigOwnerRegistry, tmp_path: Path
) -> None:
    """Ticket 06's own end-to-end criterion: a Named Collection submitted with
    a different key set than what was loaded -- one entry removed, a
    surviving entry renamed, and a new entry added -- round-trips correctly,
    exactly as the Remove/rename/Add controls would produce from a real
    browser submission."""
    from mimirheim.config.schema import MimirheimConfig
    from mimirheim.io import config_service as core_config_service

    config_path = tmp_path / "mimirheim.yaml"
    config_path.write_text(_BATTERIES_FIXTURE_PATH.read_text())

    descriptor = Descriptor.model_validate_json(core_config_service.payload_bytes())
    registry.update(descriptor)

    config_service_client = MagicMock()
    config_service_client.get_current_values.side_effect = lambda owner_id, timeout=10.0: (
        yaml.safe_load(config_path.read_text()) or {}
    )

    def _submit(owner_id: str, values: dict, **_options: object) -> ValidateAndWriteResult:
        request = ValidateAndWriteRequest(request_id="req-1", values=values)
        response = handle_validate_and_write(
            request.model_dump_json().encode("utf-8"), config_path, MimirheimConfig
        )
        return ValidateAndWriteResult.model_validate_json(response)

    config_service_client.submit_validate_and_write.side_effect = _submit

    server = ConfigEditorServer(registry, config_service_client)
    try:
        current_values = config_service_client.get_current_values("mimirheim-core")
        form = _flatten_leaf_values(build_groups(descriptor, values=current_values))

        # Remove battery_sos2_example entirely, as the Remove control would.
        for stale_key in [name for name in form if name.startswith("batteries.battery_sos2_example.")]:
            del form[stale_key]

        # Rename battery_main -> battery_renamed, as the rename input would,
        # rewriting every one of its own (including nested) field names.
        for old_name in [name for name in form if name.startswith("batteries.battery_main.")]:
            new_name = old_name.replace("batteries.battery_main.", "batteries.battery_renamed.", 1)
            form[new_name] = form.pop(old_name)

        # Add a brand-new entry, as the Add control would.
        form["batteries.battery_new.capacity_kwh"] = "7.0"
        form["batteries.battery_new.charge_segments.0.power_max_kw"] = "2.0"
        form["batteries.battery_new.charge_segments.0.efficiency"] = "0.9"
        form["batteries.battery_new.discharge_segments.0.power_max_kw"] = "2.0"
        form["batteries.battery_new.discharge_segments.0.efficiency"] = "0.9"

        status, body = _post(server, "/owners/mimirheim-core", form)

        assert status == 200
        assert "Saved" in body

        written = yaml.safe_load(config_path.read_text())
        assert set(written["batteries"].keys()) == {"battery_renamed", "battery_new"}
        assert written["batteries"]["battery_renamed"]["capacity_kwh"] == 5.4
        assert written["batteries"]["battery_new"]["capacity_kwh"] == 7.0
    finally:
        server._httpd.server_close()


def test_e2e_ordered_collection_with_a_different_entry_count_round_trips(
    registry: ConfigOwnerRegistry, tmp_path: Path
) -> None:
    """Ticket 06's own end-to-end criterion, for an Ordered Collection: a
    resized entry list (one segment added) round-trips correctly, exactly as
    the Add control would produce from a real browser submission."""
    from mimirheim.config.schema import MimirheimConfig
    from mimirheim.io import config_service as core_config_service

    config_path = tmp_path / "mimirheim.yaml"
    config_path.write_text(_BATTERIES_FIXTURE_PATH.read_text())

    descriptor = Descriptor.model_validate_json(core_config_service.payload_bytes())
    registry.update(descriptor)

    config_service_client = MagicMock()
    config_service_client.get_current_values.side_effect = lambda owner_id, timeout=10.0: (
        yaml.safe_load(config_path.read_text()) or {}
    )

    def _submit(owner_id: str, values: dict, **_options: object) -> ValidateAndWriteResult:
        request = ValidateAndWriteRequest(request_id="req-1", values=values)
        response = handle_validate_and_write(
            request.model_dump_json().encode("utf-8"), config_path, MimirheimConfig
        )
        return ValidateAndWriteResult.model_validate_json(response)

    config_service_client.submit_validate_and_write.side_effect = _submit

    server = ConfigEditorServer(registry, config_service_client)
    try:
        current_values = config_service_client.get_current_values("mimirheim-core")
        form = _flatten_leaf_values(build_groups(descriptor, values=current_values))

        # Append a second charge segment for battery_main, as the Add control would.
        form["batteries.battery_main.charge_segments.1.power_max_kw"] = "1.0"
        form["batteries.battery_main.charge_segments.1.efficiency"] = "0.8"

        status, body = _post(server, "/owners/mimirheim-core", form)

        assert status == 200
        assert "Saved" in body

        written = yaml.safe_load(config_path.read_text())
        segments = written["batteries"]["battery_main"]["charge_segments"]
        assert len(segments) == 2
        assert segments[0]["power_max_kw"] == 2.5
        assert segments[1] == {"power_max_kw": 1.0, "efficiency": 0.8}
    finally:
        server._httpd.server_close()


def test_e2e_reordered_ordered_collection_round_trips(registry: ConfigOwnerRegistry, tmp_path: Path) -> None:
    """Ticket 07's own end-to-end criterion: submitting an Ordered Collection
    with its entries' index prefixes swapped -- exactly what the Move
    up/down controls' pairwise index swap (owner.html's swapEntryIndices)
    would produce, given parse_submission (submission.py) reconstructs list
    order purely by sorting index values -- writes the new order to the
    on-disk file."""
    from mimirheim.config.schema import MimirheimConfig
    from mimirheim.io import config_service as core_config_service

    config_path = tmp_path / "mimirheim.yaml"
    config_path.write_text(_BATTERIES_FIXTURE_PATH.read_text())

    descriptor = Descriptor.model_validate_json(core_config_service.payload_bytes())
    registry.update(descriptor)

    config_service_client = MagicMock()
    config_service_client.get_current_values.side_effect = lambda owner_id, timeout=10.0: (
        yaml.safe_load(config_path.read_text()) or {}
    )

    def _submit(owner_id: str, values: dict, **_options: object) -> ValidateAndWriteResult:
        request = ValidateAndWriteRequest(request_id="req-1", values=values)
        response = handle_validate_and_write(
            request.model_dump_json().encode("utf-8"), config_path, MimirheimConfig
        )
        return ValidateAndWriteResult.model_validate_json(response)

    config_service_client.submit_validate_and_write.side_effect = _submit

    server = ConfigEditorServer(registry, config_service_client)
    try:
        current_values = config_service_client.get_current_values("mimirheim-core")
        form = _flatten_leaf_values(build_groups(descriptor, values=current_values))

        # battery_main starts with a single charge segment at index 0. Add a
        # second, as the Add control would, then swap the two entries'
        # index prefixes, as the Move up/down controls would.
        form["batteries.battery_main.charge_segments.1.power_max_kw"] = "1.0"
        form["batteries.battery_main.charge_segments.1.efficiency"] = "0.8"
        for name in list(form):
            if name.startswith("batteries.battery_main.charge_segments.0."):
                form[name.replace(".charge_segments.0.", ".charge_segments.9.", 1)] = form.pop(name)
        for name in list(form):
            if name.startswith("batteries.battery_main.charge_segments.1."):
                form[name.replace(".charge_segments.1.", ".charge_segments.0.", 1)] = form.pop(name)
        for name in list(form):
            if name.startswith("batteries.battery_main.charge_segments.9."):
                form[name.replace(".charge_segments.9.", ".charge_segments.1.", 1)] = form.pop(name)

        status, body = _post(server, "/owners/mimirheim-core", form)

        assert status == 200
        assert "Saved" in body

        written = yaml.safe_load(config_path.read_text())
        segments = written["batteries"]["battery_main"]["charge_segments"]
        assert len(segments) == 2
        # The added entry (originally at index 1) now sorts first; the
        # original on-disk entry (originally at index 0) now sorts second.
        assert segments[0] == {"power_max_kw": 1.0, "efficiency": 0.8}
        assert segments[1]["power_max_kw"] == 2.5
    finally:
        server._httpd.server_close()


# ---------------------------------------------------------------------------
# allowed_ip restriction
# ---------------------------------------------------------------------------

@pytest.fixture
def server_with_allowed_ip(
    registry: ConfigOwnerRegistry, config_service_client: MagicMock
) -> Iterator[ConfigEditorServer]:
    instance = ConfigEditorServer(registry, config_service_client, allowed_ip="172.30.32.1")
    yield instance
    instance._httpd.server_close()


def test_get_from_disallowed_ip_is_rejected(server_with_allowed_ip: ConfigEditorServer) -> None:
    status, _headers, _body = server_with_allowed_ip.handle_request(
        "GET", "/", body=b"", client_ip="10.0.0.5"
    )
    assert status == 403


def test_get_from_allowed_ip_is_served(server_with_allowed_ip: ConfigEditorServer) -> None:
    status, _headers, body = server_with_allowed_ip.handle_request(
        "GET", "/", body=b"", client_ip="172.30.32.1"
    )
    assert status == 200
    assert "No configuration owners discovered yet" in body.decode("utf-8")


def test_post_from_disallowed_ip_is_rejected(server_with_allowed_ip: ConfigEditorServer) -> None:
    status, _headers, _body = server_with_allowed_ip.handle_request(
        "POST", "/owners/mimirheim-core", body=b"", client_ip="10.0.0.5"
    )
    assert status == 403


def test_no_allowed_ip_configured_accepts_any_client_ip(server: ConfigEditorServer) -> None:
    """When allowed_ip is unset (the default), the client_ip parameter is ignored."""
    status, _headers, _body = server.handle_request("GET", "/", body=b"", client_ip="10.0.0.5")
    assert status == 200


def test_client_ip_omitted_is_not_restricted(server_with_allowed_ip: ConfigEditorServer) -> None:
    """Existing callers that never pass client_ip (e.g. every other test in this
    module) must keep working unrestricted, even when allowed_ip is configured:
    the restriction only applies once the real HTTP layer supplies a client_ip."""
    status, _headers, _body = server_with_allowed_ip.handle_request("GET", "/", body=b"")
    assert status == 200


# ---------------------------------------------------------------------------
# Static asset serving (vendored Bootstrap5)
# ---------------------------------------------------------------------------


def test_static_asset_served_for_real_vendored_file(server: ConfigEditorServer) -> None:
    status, headers, body = server.handle_request(
        "GET", "/static/vendor/bootstrap/bootstrap.min.css", body=b""
    )

    assert status == 200
    assert headers["Content-Type"] == "text/css"
    assert len(body) > 1000


def test_static_asset_path_traversal_is_rejected(server: ConfigEditorServer) -> None:
    status, _headers, _body = server.handle_request(
        "GET", "/static/../config.py", body=b""
    )

    assert status in (403, 404)


def test_static_asset_disallowed_extension_is_rejected(server: ConfigEditorServer) -> None:
    """LICENSE is a real vendored file, but has no allowed extension."""
    status, _headers, _body = server.handle_request(
        "GET", "/static/vendor/bootstrap/LICENSE", body=b""
    )

    assert status == 403


def test_static_asset_missing_file_returns_404(server: ConfigEditorServer) -> None:
    status, _headers, _body = server.handle_request(
        "GET", "/static/vendor/bootstrap/does-not-exist.css", body=b""
    )

    assert status == 404


# ---------------------------------------------------------------------------
# Reports proxy (reporter's output directory)
# ---------------------------------------------------------------------------


def _reporter_values(output_dir: Path, dump_dir: Path | None = None) -> dict[str, object]:
    reporting: dict[str, object] = {"output_dir": str(output_dir)}
    if dump_dir is not None:
        reporting["dump_dir"] = str(dump_dir)
    return {"reporting": reporting}


def test_reports_index_is_proxied_from_reporters_output_dir(
    server: ConfigEditorServer, config_service_client: MagicMock, tmp_path: Path
) -> None:
    (tmp_path / "index.html").write_text('<a href="report.html" target="_blank">r</a>')
    config_service_client.get_current_values.side_effect = lambda owner_id, timeout=10.0: (
        _reporter_values(tmp_path) if owner_id == "reporter" else {}
    )

    status, headers, body = server.handle_request("GET", "/reports", body=b"")

    assert status == 200
    assert headers["Content-Type"] == "text/html; charset=utf-8"
    # target="_blank" is stripped so report links stay inside this page.
    assert b'target="_blank"' not in body


def test_reports_index_missing_reporter_config_returns_404(
    server: ConfigEditorServer, config_service_client: MagicMock
) -> None:
    config_service_client.get_current_values.return_value = {}

    status, _headers, _body = server.handle_request("GET", "/reports", body=b"")

    assert status == 404


def test_reports_index_reporter_timeout_returns_404(
    server: ConfigEditorServer, config_service_client: MagicMock
) -> None:
    config_service_client.get_current_values.side_effect = TimeoutError("no response")

    status, _headers, _body = server.handle_request("GET", "/reports", body=b"")

    assert status == 404


def test_reports_reporting_section_is_cached_across_requests(
    server: ConfigEditorServer, config_service_client: MagicMock, tmp_path: Path
) -> None:
    """A page load serves several report files; each must not re-fetch over MQTT."""
    (tmp_path / "index.html").write_text("<p>report</p>")
    (tmp_path / "inventory.js").write_text("window.reports = [];")
    config_service_client.get_current_values.side_effect = lambda owner_id, timeout=10.0: (
        _reporter_values(tmp_path) if owner_id == "reporter" else {}
    )

    assert server.handle_request("GET", "/reports", body=b"")[0] == 200
    assert server.handle_request("GET", "/reports/inventory.js", body=b"")[0] == 200

    reporter_calls = [
        call for call in config_service_client.get_current_values.call_args_list if call.args[0] == "reporter"
    ]
    assert len(reporter_calls) == 1


def test_reports_reporting_section_refetches_after_a_timeout(
    server: ConfigEditorServer, config_service_client: MagicMock, tmp_path: Path
) -> None:
    """A transient timeout must not lock /reports out for the rest of the cache TTL."""
    (tmp_path / "index.html").write_text("<p>report</p>")
    responses = iter([TimeoutError("no response"), _reporter_values(tmp_path)])

    def fake_get_current_values(owner_id: str, timeout: float = 10.0) -> dict[str, object]:
        if owner_id != "reporter":
            return {}
        result = next(responses)
        if isinstance(result, Exception):
            raise result
        return result

    config_service_client.get_current_values.side_effect = fake_get_current_values

    assert server.handle_request("GET", "/reports", body=b"")[0] == 404
    assert server.handle_request("GET", "/reports", body=b"")[0] == 200


def test_reports_file_served_for_real_report_file(
    server: ConfigEditorServer, config_service_client: MagicMock, tmp_path: Path
) -> None:
    (tmp_path / "inventory.js").write_text("window.reports = [];")
    config_service_client.get_current_values.side_effect = lambda owner_id, timeout=10.0: (
        _reporter_values(tmp_path) if owner_id == "reporter" else {}
    )

    status, headers, body = server.handle_request("GET", "/reports/inventory.js", body=b"")

    assert status == 200
    assert headers["Content-Type"] == "text/javascript"
    assert body == b"window.reports = [];"


def test_reports_file_path_traversal_is_rejected(
    server: ConfigEditorServer, config_service_client: MagicMock, tmp_path: Path
) -> None:
    config_service_client.get_current_values.side_effect = lambda owner_id, timeout=10.0: (
        _reporter_values(tmp_path) if owner_id == "reporter" else {}
    )

    status, _headers, _body = server.handle_request("GET", "/reports/../config.py", body=b"")

    assert status in (403, 404)


def test_reports_file_disallowed_extension_is_rejected(
    server: ConfigEditorServer, config_service_client: MagicMock, tmp_path: Path
) -> None:
    (tmp_path / "secret.txt").write_text("nope")
    config_service_client.get_current_values.side_effect = lambda owner_id, timeout=10.0: (
        _reporter_values(tmp_path) if owner_id == "reporter" else {}
    )

    status, _headers, _body = server.handle_request("GET", "/reports/secret.txt", body=b"")

    assert status == 403


def test_reports_file_missing_returns_404(
    server: ConfigEditorServer, config_service_client: MagicMock, tmp_path: Path
) -> None:
    config_service_client.get_current_values.side_effect = lambda owner_id, timeout=10.0: (
        _reporter_values(tmp_path) if owner_id == "reporter" else {}
    )

    status, _headers, _body = server.handle_request("GET", "/reports/does-not-exist.html", body=b"")

    assert status == 404


def test_reports_dump_file_served_with_attachment_header(
    server: ConfigEditorServer, config_service_client: MagicMock, tmp_path: Path
) -> None:
    reports_dir = tmp_path / "reports"
    dump_dir = tmp_path / "dumps"
    reports_dir.mkdir()
    dump_dir.mkdir()
    (dump_dir / "2026-01-01T00-00-00Z_input.json").write_text("{}")
    config_service_client.get_current_values.side_effect = lambda owner_id, timeout=10.0: (
        _reporter_values(reports_dir, dump_dir) if owner_id == "reporter" else {}
    )

    status, headers, body = server.handle_request(
        "GET", "/reports/dumps/2026-01-01T00-00-00Z_input.json", body=b""
    )

    assert status == 200
    assert headers["Content-Type"] == "application/json"
    assert headers["Content-Disposition"] == 'attachment; filename="2026-01-01T00-00-00Z_input.json"'
    assert body == b"{}"


def test_reports_dump_file_disallowed_suffix_is_rejected(
    server: ConfigEditorServer, config_service_client: MagicMock, tmp_path: Path
) -> None:
    (tmp_path / "not_a_dump.json").write_text("{}")
    config_service_client.get_current_values.side_effect = lambda owner_id, timeout=10.0: (
        _reporter_values(tmp_path, tmp_path) if owner_id == "reporter" else {}
    )

    status, _headers, _body = server.handle_request(
        "GET", "/reports/dumps/not_a_dump.json", body=b""
    )

    assert status == 403


def test_reports_dump_dir_not_configured_returns_404(
    server: ConfigEditorServer, config_service_client: MagicMock, tmp_path: Path
) -> None:
    config_service_client.get_current_values.side_effect = lambda owner_id, timeout=10.0: (
        _reporter_values(tmp_path) if owner_id == "reporter" else {}
    )

    status, _headers, _body = server.handle_request(
        "GET", "/reports/dumps/2026-01-01T00-00-00Z_input.json", body=b""
    )

    assert status == 404


def test_index_page_references_vendored_bootstrap_css_and_uses_bootstrap_classes(
    server: ConfigEditorServer,
) -> None:
    status, body = _get(server, "/")

    assert status == 200
    assert '/static/vendor/bootstrap/bootstrap.min.css' in body
    assert "navbar" in body


def test_owner_page_references_vendored_bootstrap_assets_and_uses_bootstrap_classes(
    registry: ConfigOwnerRegistry, server: ConfigEditorServer
) -> None:
    _register_nordpool(registry)

    status, body = _get(server, "/owners/nordpool")

    assert status == 200
    assert '/static/vendor/bootstrap/bootstrap.min.css' in body
    assert "form-control" in body
    assert "btn btn-primary" in body


def test_no_page_loads_assets_from_a_network_location(
    registry: ConfigOwnerRegistry, server: ConfigEditorServer
) -> None:
    """Every asset a page references must be vendored, not fetched from a CDN."""
    _register_nordpool(registry)

    for path in ("/", "/owners/nordpool"):
        _status, body = _get(server, path)
        assert "https://" not in body
        assert "http://" not in body


# ---------------------------------------------------------------------------
# Config/Reports mode nav (reports proxied via an iframe, like the old editor)
# ---------------------------------------------------------------------------


def test_index_page_has_mode_nav_and_reports_pane(server: ConfigEditorServer) -> None:
    status, body = _get(server, "/")

    assert status == 200
    assert 'id="mode-btn-config"' in body
    assert 'id="mode-btn-reports"' in body
    assert 'id="reports-pane"' in body
    assert 'id="config-pane"' in body
    assert '/static/mode-toggle.js' in body


def test_owner_page_has_mode_nav_and_reports_pane(
    registry: ConfigOwnerRegistry, server: ConfigEditorServer
) -> None:
    _register_nordpool(registry)

    status, body = _get(server, "/owners/nordpool")

    assert status == 200
    assert 'id="mode-btn-config"' in body
    assert 'id="mode-btn-reports"' in body
    assert 'id="reports-pane"' in body
    assert 'id="config-pane"' in body
    assert '/static/mode-toggle.js' in body


def test_mode_toggle_script_is_served_as_a_static_asset(server: ConfigEditorServer) -> None:
    status, headers, body = server.handle_request("GET", "/static/mode-toggle.js", body=b"")

    assert status == 200
    assert headers["Content-Type"] == "text/javascript"
    assert b"reports-frame" in body


# ---------------------------------------------------------------------------
# Dark/light theme (ticket 12)
# ---------------------------------------------------------------------------


def test_index_omits_data_bs_theme_when_no_theme_cookie_is_set(server: ConfigEditorServer) -> None:
    """No cookie: the OS/browser preference decides, via CSS alone, so the
    server must not force a light or dark theme onto the page."""
    status, _headers, body = server.handle_request("GET", "/", body=b"")

    assert status == 200
    assert "data-bs-theme" not in body.decode("utf-8")


def test_index_renders_dark_theme_when_dark_cookie_is_set(server: ConfigEditorServer) -> None:
    status, _headers, body = server.handle_request(
        "GET", "/", body=b"", cookie="theme=dark"
    )

    assert status == 200
    assert 'data-bs-theme="dark"' in body.decode("utf-8")


def test_index_renders_light_theme_when_light_cookie_is_set(server: ConfigEditorServer) -> None:
    status, _headers, body = server.handle_request(
        "GET", "/", body=b"", cookie="theme=light"
    )

    assert status == 200
    assert 'data-bs-theme="light"' in body.decode("utf-8")


def test_owner_page_honours_theme_cookie(
    registry: ConfigOwnerRegistry, server: ConfigEditorServer
) -> None:
    _register_nordpool(registry)

    status, _headers, body = server.handle_request(
        "GET", "/owners/nordpool", body=b"", cookie="theme=dark"
    )

    assert status == 200
    assert 'data-bs-theme="dark"' in body.decode("utf-8")


def test_an_invalid_theme_cookie_value_is_ignored(server: ConfigEditorServer) -> None:
    status, _headers, body = server.handle_request(
        "GET", "/", body=b"", cookie="theme=purple"
    )

    assert status == 200
    assert "data-bs-theme" not in body.decode("utf-8")


def test_index_shows_a_theme_toggle_control(server: ConfigEditorServer) -> None:
    status, _headers, body = server.handle_request("GET", "/", body=b"")
    decoded = body.decode("utf-8")

    assert status == 200
    assert "/theme/dark" in decoded


def test_setting_theme_to_dark_sets_cookie_and_redirects(server: ConfigEditorServer) -> None:
    status, headers, _body = server.handle_request(
        "GET", "/theme/dark?next=/owners/nordpool", body=b""
    )

    assert status == 302
    assert headers["Location"] == "/owners/nordpool"
    assert "theme=dark" in headers["Set-Cookie"]


def test_setting_theme_to_light_sets_cookie_and_redirects(server: ConfigEditorServer) -> None:
    status, headers, _body = server.handle_request("GET", "/theme/light", body=b"")

    assert status == 302
    assert headers["Location"] == "/"
    assert "theme=light" in headers["Set-Cookie"]


def test_setting_theme_rejects_an_unrecognised_theme_name(server: ConfigEditorServer) -> None:
    status, _headers, _body = server.handle_request("GET", "/theme/purple", body=b"")

    assert status == 404


def test_setting_theme_rejects_an_off_site_next_redirect(server: ConfigEditorServer) -> None:
    """`next` must stay same-origin: a protocol-relative URL like `//evil.example`
    would otherwise let a crafted link redirect the user off-site."""
    status, headers, _body = server.handle_request(
        "GET", "/theme/dark?next=//evil.example", body=b""
    )

    assert status == 302
    assert headers["Location"] == "/"


def test_theme_css_is_served_and_reacts_to_prefers_color_scheme(server: ConfigEditorServer) -> None:
    status, headers, body = server.handle_request("GET", "/static/theme.css", body=b"")

    assert status == 200
    assert headers["Content-Type"] == "text/css"
    assert "prefers-color-scheme" in body.decode("utf-8")


def test_index_references_theme_css(server: ConfigEditorServer) -> None:
    status, _headers, body = server.handle_request("GET", "/", body=b"")

    assert status == 200
    assert "/static/theme.css" in body.decode("utf-8")


class TestNoSecretInOutput:
    """A fault while a page is made shows no configuration in the page or the log."""

    def test_an_answer_that_no_page_can_show_gives_an_error_page(
        self,
        server: ConfigEditorServer,
        registry: ConfigOwnerRegistry,
        config_service_client: MagicMock,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        registry.update(_simple_owner())
        config_service_client.get_current_values.side_effect = KeyError("zebra7kiwi")

        with caplog.at_level(logging.DEBUG):
            status, body = _get(server, "/owners/toy")

        assert status == 500
        assert "The config editor could not make this page" in body
        assert "/owners/toy" in caplog.text
        assert "KeyError" in caplog.text
        assert "zebra7kiwi" not in body + caplog.text

    def test_a_form_that_cannot_be_read_gives_an_error_page(
        self, server: ConfigEditorServer, registry: ConfigOwnerRegistry, caplog: pytest.LogCaptureFixture
    ) -> None:
        registry.update(_simple_owner())

        status, body = _post(server, "/owners/toy", {"__names": "escaped", "limits.zebra7kiwi": "1"})

        assert status == 500
        assert "ValueError" in caplog.text
        assert "zebra7kiwi" not in body + caplog.text

    def test_a_browser_request_is_logged_without_its_query_or_broken_text(
        self,
        server: ConfigEditorServer,
        caplog: pytest.LogCaptureFixture,
        capfd: pytest.CaptureFixture[str],
    ) -> None:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with caplog.at_level(logging.DEBUG):
                for request in (b"GET /?password=zebra7kiwi HTTP/1.0\r\n\r\n", b"password zebra7kiwi x y\r\n\r\n"):
                    with socket.create_connection(("127.0.0.1", server.server_port), timeout=5) as connection:
                        connection.sendall(request)
                        while connection.recv(4096):
                            pass
        finally:
            server.shutdown()
            thread.join()

        assert "GET / " in caplog.text
        assert "cannot be read" in caplog.text
        printed = capfd.readouterr()
        assert "zebra7kiwi" not in caplog.text + printed.out + printed.err


def _simple_owner() -> Descriptor:
    return Descriptor(
        owner_id="toy",
        display_name="Toy",
        json_schema={"properties": {"limits": {"type": "array", "items": {"type": "number"}}}},
        form_spec=FormSpec(
            fields={"limits": FieldSpec(label="Limits", description="Limits.", shape=FieldShape.SCALAR_LIST)}
        ),
    )


def test_a_save_that_cannot_be_written_shows_the_reason_and_the_entered_values(
    server: ConfigEditorServer,
    registry: ConfigOwnerRegistry,
    config_service_client: MagicMock,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    path = tmp_path / "editor.yaml"
    path.write_text("mqtt:\n  host: broker\n")

    def save(_owner_id: str, values: dict, **_kwargs: object) -> ValidateAndWriteResult:
        request = ValidateAndWriteRequest(request_id="r", values=values).model_dump_json().encode()
        return ValidateAndWriteResult.model_validate_json(
            handle_validate_and_write(request, path, ConfigEditorConfig)
        )

    def refuse(**_kwargs: object) -> None:
        raise PermissionError(errno.EACCES, "Permission denied")

    registry.update(build_descriptor("editor", "Editor", ConfigEditorConfig, CONFIG_EDITOR_CONFIG_FORM_SPEC))
    config_service_client.get_current_values.return_value = {"mqtt": {"host": "broker"}}
    config_service_client.submit_validate_and_write.side_effect = save
    monkeypatch.setattr("tempfile.mkstemp", refuse)

    status, body = _post(server, "/owners/editor", {"mqtt.host": "new-broker"})

    assert status == 200
    assert "Permission denied" in body
    assert "Timed out" not in body
    assert 'value="new-broker"' in body
    assert path.read_text() == "mqtt:\n  host: broker\n"


def test_the_script_renames_every_attribute_that_holds_the_path_of_an_entry(
    registry: ConfigOwnerRegistry, server: ConfigEditorServer
) -> None:
    """Else a new or renamed device keeps the old path somewhere, as conditional visibility did.

    The script itself needs a browser. This compares its list with the page of
    mimirheim, in which the template of a new entry has ``__new__`` in its paths.
    """
    from mimirheim.io import config_service as core_config_service

    registry.update(Descriptor.model_validate_json(core_config_service.payload_bytes()))
    _, body = _get(server, "/owners/mimirheim-core")

    with_path = set(re.findall(r'([\w-]+)="[^"]*\.__new__[^"]*"', body))
    listed = re.search(r"attributesToRewrite = \[(.*?)\]", body, re.DOTALL)
    assert listed is not None
    # data-topic-field keeps the name from the file on purpose (render_topic_hint).
    assert with_path - {"data-topic-field"} == set(re.findall(r'"([\w-]+)"', listed[1]))
    assert "data-conditional-field" in with_path
