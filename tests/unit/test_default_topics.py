"""The topics that the config editor shows for empty fields are the ones the programs use.

Each Config Owner sends its editor a template per topic field
(``mimirheim_shared.default_topics``). These tests validate a configuration of
every owner in the normal way, with a prefix and names of their own, and compare
each topic in the result with the filled-in template. They also fail if a topic
field has no template, or if a template belongs to no topic in the configuration.

The page itself, which fills in the template, is not tested here.
"""

from __future__ import annotations

import importlib
import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
import yaml
from mimirheim_shared.default_topics import default_topic_templates
from pydantic import BaseModel

from mimirheim.config.schema import MimirheimConfig
from mimirheim.io import config_service

_PREFIX = "house/energy"
_EXAMPLES_DIR = Path(__file__).resolve().parents[2] / "mimirheim_helpers" / "examples"
_SEGMENTS = [{"power_max_kw": 5.0, "efficiency": 0.95}]
_STORAGE = {"capacity_kwh": 10.0, "charge_segments": _SEGMENTS, "discharge_segments": _SEGMENTS}
_TANK = {"volume_liters": 200.0, "setpoint_c": 60.0, "cooling_rate_k_per_hour": 0.1}
_BUILDING = {"thermal_capacity_kwh_per_k": 10.0, "heat_loss_coeff_kw_per_k": 0.1, "inputs": {}}

# Every device type, with every optional section that holds topics.
_CORE: dict[str, Any] = {
    "mqtt": {"host": "localhost", "topic_prefix": _PREFIX},
    "grid": {"import_limit_kw": 40.0, "export_limit_kw": 40.0},
    "batteries": {"cellar": _STORAGE | {"inputs": {"soc": {}}}},
    "pv_arrays": {"roof": {"max_power_kw": 5.0}},
    "ev_chargers": {"car": _STORAGE | {"inputs": {"soc": {}}}},
    "deferrable_loads": {"washer": {"power_profile": [1.0]}},
    "static_loads": {"rest": {}},
    "hybrid_inverters": {
        "hybrid": {
            "capacity_kwh": 10.0,
            "max_charge_kw": 5.0,
            "max_discharge_kw": 5.0,
            "max_pv_kw": 5.0,
            "inputs": {"soc": {}},
        }
    },
    "thermal_boilers": {"boiler": {"elec_power_kw": 2.0, "cop": 1.0, "inputs": {}, **_TANK}},
    "space_heating_hps": {
        "floor": {"elec_power_kw": 2.0, "cop": 4.0, "inputs": {}, "building_thermal": _BUILDING}
    },
    "combi_heat_pumps": {
        "combi": {
            "elec_power_kw": 2.0,
            "cop_dhw": 3.0,
            "cop_sh": 4.0,
            "inputs": {},
            "building_thermal": _BUILDING,
            **_TANK,
        }
    },
}

# (example file, module of the model, class) of every helper that derives topics.
_HELPERS = [
    ("nordpool.yaml", "nordpool.config", "NordpoolConfig"),
    ("zonneplan.yaml", "zonneplan_prices.config", "ZonneplanPricesConfig"),
    ("epexpredictor.yaml", "epexpredictor_prices.config", "EpexPredictorPricesConfig"),
    ("pv-fetcher.yaml", "pv_fetcher.config", "PvFetcherConfig"),
    ("pv-openmeteo.yaml", "pv_openmeteo.config", "PvOpenMeteoConfig"),
    ("pv-ml-learner.yaml", "pv_ml_learner.config", "PvLearnerConfig"),
    ("baseload-ha.yaml", "baseload_ha.config", "BaseloadConfig"),
    ("baseload-ha-db.yaml", "baseload_ha_db.config", "BaseloadConfig"),
    ("baseload-static.yaml", "baseload_static.config", "BaseloadConfig"),
    ("reporter.yaml", "reporter.config", "ReporterConfig"),
]


def _leaves(value: Any, path: tuple[str, ...] = ()) -> Iterator[tuple[tuple[str, ...], str]]:
    """Yield the path and text of every string. A list of strings is one value."""
    if isinstance(value, dict):
        for key, child in value.items():
            yield from _leaves(child, (*path, key))
    elif isinstance(value, list) and value and all(isinstance(item, str) for item in value):
        yield path, ", ".join(value)
    elif isinstance(value, str):
        yield path, value


def _fits(pattern: str, path: tuple[str, ...]) -> bool:
    parts = pattern.split(".")
    return len(parts) == len(path) and all(a in ("*", b) for a, b in zip(parts, path, strict=True))


def _fill_in(template: str, path: tuple[str, ...], settings: dict[tuple[str, ...], str]) -> str:
    """Do what the page does: replace each ``{path}`` by a value or an entry name."""

    def value(match: re.Match[str]) -> str:
        parts = match[1].split(".")
        source = tuple(own if part == "*" else part for part, own in zip(parts, path, strict=False))
        return source[-1] if parts[-1] == "*" else settings[(*source, *parts[len(source) :])]

    return re.sub(r"\{([^}]+)\}", value, template)


def _check(model: type[BaseModel], raw: dict[str, Any]) -> None:
    templates = default_topic_templates(model)
    settings = dict(_leaves(model.model_validate(raw).model_dump(mode="json")))
    derived = {path: text for path, text in settings.items() if text.startswith(_PREFIX + "/")}

    shown = {
        path: _fill_in(template, path, settings)
        for path in settings
        for pattern, template in templates.items()
        if _fits(pattern, path)
    }
    assert derived
    assert shown == derived
    assert {p for p in templates if not any(_fits(p, path) for path in derived)} == set()


def _without_topics(value: Any) -> Any:
    """Leave every topic field of an example empty, so that the program derives it."""
    if isinstance(value, dict):
        return {
            key: _without_topics(child)
            for key, child in value.items()
            if not (key.endswith("_topic") and isinstance(child, str))
        }
    return value


def test_mimirheim() -> None:
    _check(MimirheimConfig, _CORE)


@pytest.mark.parametrize(("filename", "module", "name"), _HELPERS, ids=[case[0] for case in _HELPERS])
def test_helper(filename: str, module: str, name: str) -> None:
    raw = _without_topics(yaml.safe_load((_EXAMPLES_DIR / filename).read_text()))
    _check(getattr(importlib.import_module(module), name), raw | {"mimir_topic_prefix": _PREFIX})


@pytest.mark.parametrize(
    ("module", "name"), [("scheduler.config", "SchedulerConfig"), ("config_editor.config", "ConfigEditorConfig")]
)
def test_helper_without_derived_topics(module: str, name: str) -> None:
    assert default_topic_templates(getattr(importlib.import_module(module), name)) == {}


def test_every_helper_that_derives_topics_is_listed() -> None:
    helpers = Path(__file__).resolve().parents[2] / "mimirheim_helpers"
    deriving = {
        f"{path.parent.name}.config"
        for path in helpers.rglob("config.py")
        if re.search(r"def _derive_\w*topics", path.read_text())
    }
    assert deriving == {module for _file, module, _name in _HELPERS}


def test_the_prefix_from_the_environment_wins(monkeypatch: pytest.MonkeyPatch) -> None:
    """MQTT_PREFIX replaces the prefix in the file, so the prefix on the page is not used."""
    monkeypatch.setenv("MQTT_PREFIX", "addon")
    templates = _sent_templates()
    assert templates["pv_arrays.*.topic_forecast"] == "addon/input/pv/{pv_arrays.*}/forecast"

    monkeypatch.delenv("MQTT_PREFIX")
    assert _sent_templates()["pv_arrays.*.topic_forecast"] == (
        "{mqtt.topic_prefix}/input/pv/{pv_arrays.*}/forecast"
    )


def _sent_templates() -> dict[str, str]:
    schema = yaml.safe_load(config_service.payload_bytes())["json_schema"]
    return schema["default_topics"]
