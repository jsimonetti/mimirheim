"""Home Assistant MQTT discovery publisher.

This module publishes a single MQTT discovery payload so that Home Assistant
automatically creates entities for all mimirheim outputs and control inputs without
manual HA YAML configuration.

The HA MQTT device JSON format is used (requires HA 2024.11+). A single
retained QoS-1 payload is published to:

    {discovery_prefix}/device/{device_id}/config

The payload describes the mimirheim device and all of its entities in one JSON
document. HA processes the ``components`` map and registers each entity under
the parent device. Device-level availability is used; every component inherits
it automatically without a per-component ``availability`` block.

Publishing an empty retained payload to the same topic removes the entire
device and all its entities from HA, which is simpler than the previous
per-entity format (no stale-topic cleanup needed).

HA MQTT device JSON discovery reference:
    https://www.home-assistant.io/integrations/mqtt/#discovery-messages

What this module does not do:

- It does not publish sensor state values. State comes from the normal mimirheim
  output topics (schedule, current, per-device setpoints).
- It does not manage entity lifecycle (deletion, renaming) beyond the single
  retained topic.
- It does not know what a device type sends or receives. That is in
  ``mimirheim.io.device_outputs``.
"""

import json
import logging
from typing import Any

from mimirheim.config.schema import MimirheimConfig
from mimirheim.devices.registry import DEVICE_CLASSES
from mimirheim.io.device_outputs import DEVICE_OUTPUTS

logger = logging.getLogger("mimirheim.ha_discovery")


# Jinja2 json_attributes_template for the Grid Forecast sensor.
# Produces a "forecast" attribute containing one entry per solver step with
# "import" and "export" keys (both in kW, rounded to 3 decimal places).
# The raw schedule payload fields are grid_import_kw and grid_export_kw; they
# are renamed here for compactness. The MQTT payload itself is unchanged.
_GRID_ATTR_TEMPLATE: str = (
    "{%- set ns = namespace(f=[]) -%}"
    "{%- for s in value_json.schedule -%}"
    '{%- set ns.f = ns.f + [{"import": s.grid_import_kw | round(3), "export": s.grid_export_kw | round(3), "ts": s.ts}] -%}'
    "{%- endfor -%}"
    '{{ {"forecast": ns.f} | tojson }}'
)


def _as_template_text(name: str) -> str:
    """Return a device name as a text in a Jinja2 template, with quotes around it.

    A user can choose any name. Without escaping, a double quote would end the
    text, and a backslash would change the character after it.
    """
    escaped = name.replace("\\", "\\\\").replace('"', '\\"')
    return f'"{escaped}"'


def publish_discovery(client: Any, config: MimirheimConfig) -> None:
    """Publish a single HA MQTT device JSON discovery payload for all mimirheim entities.

    This function is idempotent: calling it multiple times (e.g. on every
    reconnect) overwrites the same retained topic with the same payload,
    which is harmless and keeps HA in sync after a broker restart.

    The single retained payload is published to:

        {discovery_prefix}/device/{device_id}/config

    The ``components`` map inside the payload contains all mimirheim entities:
    grid power sensors, solve status, strategy selector, trigger button,
    per-device setpoints, input sensors where applicable, and output sensors
    for capabilities that are enabled.

    All availability tracking is at device level. No per-component
    ``availability`` key is included; HA applies device availability to every
    component automatically.

    This function is a no-op when ``config.homeassistant.enabled`` is False.

    Args:
        client: A paho-mqtt ``Client`` instance with an active connection.
            The function publishes one payload with ``qos=1, retain=True``.
        config: Static system configuration.
    """
    if not config.homeassistant.enabled:
        return

    ha = config.homeassistant
    disc_prefix = ha.discovery_prefix
    device_id = ha.device_id or config.mqtt.client_id
    mqtt_prefix = config.mqtt.topic_prefix

    # components accumulates every entity description keyed by its unique_id.
    # The _add() helper stamps platform and unique_id onto each entity dict
    # before inserting it, so callers do not need to set those fields.
    components: dict[str, dict[str, Any]] = {}

    def _add(unique_id: str, platform: str, entity: dict[str, Any]) -> None:
        # platform is required by the HA device JSON format to identify the
        # MQTT integration handler (sensor, binary_sensor, button, select,
        # text, etc.). unique_id links the component to its HA entity registry
        # entry, enabling renaming and customisation to survive re-discovery.
        entity["platform"] = platform
        entity["unique_id"] = unique_id
        components[unique_id] = entity

    # --- Grid sensor (sourced from the current-step summary topic) ---
    # Shows net grid power (import minus export) as state; carries the full
    # per-step import/export forecast as a JSON attribute.
    # No state_class: this is a schedule output (forecasted power at step t=0),
    # not a hardware measurement. state_class: "measurement" would cause HA to
    # accumulate long-term statistics for forecasted values, which is unwanted.

    _add(f"{device_id}_grid_forecast", "sensor", {
        "name": "Grid Forecast",
        "state_topic": config.outputs.current,
        "value_template": "{{ (value_json.grid_import_kw - value_json.grid_export_kw) | round(3) }}",
        "unit_of_measurement": "kW",
        "device_class": "power",
        "entity_category": "diagnostic",
        "json_attributes_topic": config.outputs.schedule,
        "json_attributes_template": _GRID_ATTR_TEMPLATE,
    })

    _add(f"{device_id}_solve_status", "sensor", {
        "name": "Solve Status",
        "state_topic": config.outputs.last_solve,
        "value_template": "{{ value_json.status }}",
        "json_attributes_topic": config.outputs.last_solve,
        "entity_category": "diagnostic",
    })

    # --- Trigger Run button ---
    # An MQTT button entity that publishes an empty payload to the trigger
    # topic when pressed in the HA UI. This starts a new solve cycle
    # immediately without waiting for the next scheduled trigger.

    _add(f"{device_id}_trigger_run", "button", {
        "name": "Trigger Run",
        "command_topic": f"{mqtt_prefix}/input/trigger",
        "payload_press": "",
        "retain": False,
    })

    # --- Strategy selector ---
    # An MQTT select entity that both displays the active strategy and allows
    # changing it from the HA UI.
    #
    # state_topic and command_topic are the same input topic.
    # HA publishes the selection JSON-encoded via command_template; mimirheim's
    # parse_strategy reads it from the same topic each solve cycle.
    #
    # retain: True is required so that the broker holds the last selection.
    # Without it, a broker restart wipes the message: mimirheim silently falls
    # back to "minimize_cost" and HA shows "unknown" after reloading MQTT
    # because there is no retained message to seed the state_topic.
    strategy_topic = f"{mqtt_prefix}/input/strategy"
    _add(f"{device_id}_strategy", "select", {
        "name": "Strategy",
        "state_topic": strategy_topic,
        "command_topic": strategy_topic,
        "value_template": "{{ value_json.strategy }}",
        "command_template": '{"strategy": "{{ value }}"}',
        "options": ["minimize_cost", "minimize_consumption", "balanced"],
        "optimistic": False,
        "retain": True,
    })

    # --- Per-device setpoint sensors ---
    # No state_class: solver output, not a hardware measurement (see the grid
    # sensor above). json_attributes_topic/template expose the full per-device
    # forecast array sourced from outputs.schedule, enabling apexcharts-card
    # dashboards without the reporter chart_topic.

    # In the order of the solver, and the other entities in that of DEVICE_OUTPUTS.
    # Another order would change the retained message without changing its meaning.
    for section in DEVICE_CLASSES:
        has_charge = DEVICE_OUTPUTS[section].has_charge
        for device_name in getattr(config, section):
            unique_id = f"{device_id}_{device_name}_setpoint_kw"
            key = _as_template_text(device_name)
            if has_charge:
                # The charge is null for a car that is not plugged in. Rounding
                # that is an error, which would cost the sensor all attributes.
                soc = f's.devices[{key}].soc_kwh'
                attr_template = (
                    "{%- set ns = namespace(f=[]) -%}"
                    "{%- for s in value_json.schedule -%}"
                    f'{{%- set ns.f = ns.f + [{{"kw": s.devices[{key}].kw | round(3), '
                    f'"soc_kwh": none if {soc} is none else {soc} | round(3), "ts": s.ts}}] -%}}'
                    "{%- endfor -%}"
                    '{{ {"forecast": ns.f} | tojson }}'
                )
            else:
                attr_template = (
                    "{%- set ns = namespace(f=[]) -%}"
                    "{%- for s in value_json.schedule -%}"
                    f'{{%- set ns.f = ns.f + [{{"kw": s.devices[{key}].kw | round(3), "ts": s.ts}}] -%}}'
                    "{%- endfor -%}"
                    '{{ {"forecast": ns.f} | tojson }}'
                )
            _add(unique_id, "sensor", {
                "name": f"{device_name} setpoint",
                "state_topic": f"{mqtt_prefix}/device/{device_name}/setpoint",
                "value_template": "{{ value_json.kw | round(2) }}",
                "unit_of_measurement": "kW",
                "device_class": "power",
                "json_attributes_topic": config.outputs.schedule,
                "json_attributes_template": attr_template,
            })

    # --- Other entities per device ---

    for section, outputs in DEVICE_OUTPUTS.items():
        for device_name, device in getattr(config, section).items():
            for entity in outputs.entities(device_name, device):
                _add(f"{device_id}_{device_name}_{entity.key}", entity.platform, entity.description)
            if outputs.modes:
                # A setpoint of an older version has no mode. Printing an
                # undefined value logs a warning in Home Assistant, so the
                # template gives "None", which it shows as "unknown". It logs a
                # warning for any other value outside the options.
                _add(f"{device_id}_{device_name}_mode", "sensor", {
                    "name": f"{device_name} mode",
                    "state_topic": f"{mqtt_prefix}/device/{device_name}/setpoint",
                    "value_template": "{{ value_json.mode | default(none) }}",
                    "device_class": "enum",
                    "options": list(outputs.modes),
                })

    payload: dict[str, Any] = {
        "device": {
            "identifiers": [device_id],
            "name": ha.device_name,
            "manufacturer": "Mimirheim",
        },
        "origin": {"name": "Mimirheim"},
        "availability": {
            "topic": config.outputs.availability,
            "payload_available": "online",
            "payload_not_available": "offline",
        },
        "components": components,
    }

    topic = f"{disc_prefix}/device/{device_id}/config"
    client.publish(topic, json.dumps(payload), qos=1, retain=True)
    logger.info(
        "Published HA device JSON discovery to %s with %d component(s).",
        topic,
        len(components),
    )
