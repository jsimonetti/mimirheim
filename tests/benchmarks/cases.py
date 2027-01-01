"""The households that the benchmarks solve.

``CASES`` maps the name of each case to a function that builds its solve inputs and
configuration. The same name always gives the same household, also in a later version
of Python, because every random series is drawn from a generator seeded with the name.

The cases are a selection of realistic combinations, not every combination:

- **Homes** from one battery to a house with every type of device, each in two seasons
  over 48 hours.
- **Horizons** of 24 and 72 hours for the homes with many on/off choices per step.
- **Strategies** other than ``minimize_cost``. ``minimize_consumption`` solves twice.
- **Hard cases**: equal prices, where many schedules cost the same; limits that cannot
  be kept, which need a second model; and devices that start outside their range.

``reference_house`` has the devices of a real house. Its names, dates, load and weather
are made up. The five older cases are read from their directories, so that the
measurements in ADR 0001 stay comparable.

All times are UTC. A solve starts at 13:00, when the prices of the next day are known.
Later prices are a forecast, so their confidence drops, as the price helpers do it.

This module does not solve anything. ``run.py`` does.
"""

from __future__ import annotations

import copy
import json
import math
import random
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from functools import partial
from pathlib import Path
from typing import Any

import yaml

from mimirheim.config.schema import MimirheimConfig
from mimirheim.core.bundle import SolveBundle

type Household = tuple[SolveBundle, MimirheimConfig]
# The sections of a configuration, or the fields of a SolveBundle.
type Sections = dict[str, Any]

_STEPS_PER_HOUR = 4
_START_HOUR = 13

# Difference between the import and the export price in EUR/kWh: energy tax, VAT and the
# fee of the supplier.
_TAX = 0.11

# Day-ahead price in EUR/kWh for each hour of the day.
_SPOT = {
    "winter": [
        0.08, 0.075, 0.07, 0.07, 0.075, 0.085, 0.11, 0.15, 0.17, 0.155, 0.135, 0.125,
        0.12, 0.12, 0.125, 0.14, 0.17, 0.21, 0.22, 0.19, 0.155, 0.13, 0.11, 0.095,
    ],
    "spring": [
        0.085, 0.08, 0.075, 0.075, 0.08, 0.095, 0.12, 0.13, 0.11, 0.075, 0.045, 0.03,
        0.02, 0.02, 0.03, 0.05, 0.08, 0.12, 0.16, 0.175, 0.16, 0.13, 0.11, 0.095,
    ],
    # Solar power pushes the price below zero around noon.
    "summer": [
        0.08, 0.075, 0.07, 0.07, 0.07, 0.075, 0.085, 0.08, 0.055, 0.025, 0.0, -0.015,
        -0.03, -0.035, -0.02, 0.0, 0.03, 0.075, 0.12, 0.15, 0.155, 0.13, 0.105, 0.09,
    ],
}  # fmt: skip

# Share of the peak power of the panels at noon, and the hours of daylight.
_SUN = {"winter": (0.2, 8.0), "spring": (0.65, 13.0), "summer": (0.85, 16.0)}

# Mean outdoor temperature in C, and how far it goes up and down in a day.
_OUTDOOR = {"winter": (1.0, 3.0), "spring": (9.0, 5.0), "summer": (18.0, 6.0)}


class _Weather:
    """The prices, load, sun and temperature of one case."""

    def __init__(self, name: str, season: str, steps: int) -> None:
        self._rng = random.Random(name)
        self._season = season
        self.steps = steps
        month = {"winter": 1, "spring": 4, "summer": 7}[season]
        self.start = datetime(2026, month, 14, _START_HOUR, tzinfo=UTC)
        # One number for the clouds of each hour, shared by all panels of the house.
        self._clouds = [self._rng.uniform(0.4, 1.0) for _ in range(steps // 4 + 2)]

    def hour(self, t: int) -> float:
        """Return the hour of the day at the start of step ``t``."""
        return (_START_HOUR + t / _STEPS_PER_HOUR) % 24.0

    def at(self, hours: float) -> str:
        """Return the moment that is ``hours`` after the solve."""
        return (self.start + timedelta(hours=hours)).isoformat()

    def prices(self) -> Sections:
        """Return import and export prices per quarter of an hour, and their confidence."""
        days = [self._rng.uniform(0.8, 1.25) for _ in range(5)]
        spot = [
            _SPOT[self._season][int(self.hour(t))] * days[(t + _START_HOUR * 4) // 96]
            + self._rng.gauss(0.0, 0.006)
            for t in range(self.steps)
        ]
        # Prices are published until midnight of the next day, 35 hours ahead.
        confidence = [1.0 if t < 140 else 0.75 if t < 164 else 0.55 for t in range(self.steps)]
        return {
            "horizon_prices": [round(price + _TAX, 5) for price in spot],
            "horizon_export_prices": [round(price, 5) for price in spot],
            "horizon_confidence": confidence,
        }

    def load(self, scale: float = 1.0) -> list[float]:
        """Return the power in kW of everything that mimirheim does not control."""
        morning = [0.45 * math.exp(-(((self.hour(t) - 7.5) / 1.2) ** 2)) for t in range(self.steps)]
        evening = [0.8 * math.exp(-(((self.hour(t) - 19.0) / 2.2) ** 2)) for t in range(self.steps)]
        return [
            round(scale * (0.3 + a + b) * self._rng.uniform(0.85, 1.15), 3)
            for a, b in zip(morning, evening, strict=True)
        ]

    def sun(self, peak_kw: float, noon: float = 12.0) -> list[float]:
        """Return the forecast in kW of an array that gives most power at ``noon``."""
        share, daylight = _SUN[self._season]
        power = []
        for t in range(self.steps):
            angle = math.pi * (self.hour(t) - noon) / daylight
            clear = max(0.0, math.cos(angle)) if abs(angle) < math.pi / 2 else 0.0
            power.append(round(peak_kw * share * clear * self._clouds[t // 4], 3))
        return power

    def outdoor(self, colder: float = 0.0) -> list[float]:
        """Return the outdoor temperature in C, warmest at 15:00."""
        mean, swing = _OUTDOOR[self._season]
        return [
            round(mean - colder + swing * math.cos(math.pi * (self.hour(t) - 15.0) / 12.0), 2)
            for t in range(self.steps)
        ]


# Each of these returns the configuration and the inputs of one device. A case
# merges them into one household.
type Part = tuple[Sections, Sections]


def _power(kw: float, efficiency: float = 0.95) -> list[Sections]:
    return [{"power_max_kw": kw, "efficiency": efficiency}]


def _battery(w: _Weather, **changes: Any) -> Part:
    config = {
        "capacity_kwh": 10.0,
        "min_soc_kwh": 1.0,
        "charge_segments": _power(5.0),
        "discharge_segments": _power(5.0),
        "wear_cost_eur_per_kwh": 0.02,
    } | changes
    return {"batteries": {"battery": config}}, {"battery_inputs": {"battery": {"soc_kwh": 3.0}}}


def _curved_battery(w: _Weather) -> Part:
    """Return a battery that loses most at low and at high power, as most inverters do."""
    curve = [
        {"power_kw": kw, "efficiency": efficiency}
        for kw, efficiency in ((0.0, 0.80), (0.5, 0.90), (2.0, 0.96), (5.0, 0.93))
    ]
    return _battery(
        w,
        charge_segments=None,
        discharge_segments=None,
        charge_efficiency_curve=curve,
        discharge_efficiency_curve=curve,
    )


def _panels(w: _Weather, peak_kw: float = 6.0, **control: Any) -> Part:
    config = {"max_power_kw": peak_kw} | control
    return {"pv_arrays": {"roof": config}}, {"pv_forecasts": {"roof": w.sun(peak_kw)}}


def _car(w: _Weather, soc: float = 25.0, target: float = 50.0, hours: float = 18.0) -> Part:
    config = {
        "capacity_kwh": 64.0,
        "min_soc_kwh": 6.0,
        "charge_segments": _power(11.0, 0.92),
        # Cars do not charge below 6 A on each of three phases.
        "min_charge_kw": 4.1,
    }
    inputs = {
        "soc_kwh": soc,
        "available": True,
        "target_soc_kwh": target,
        "window_latest": w.at(hours),
    }
    return {"ev_chargers": {"car": config}}, {"ev_inputs": {"car": inputs}}


def _second_car(w: _Weather) -> Part:
    """Return a car that can also feed the house."""
    config = {
        "capacity_kwh": 50.0,
        "min_soc_kwh": 10.0,
        "charge_segments": _power(7.4, 0.92),
        "discharge_segments": _power(7.4, 0.92),
        "min_charge_kw": 1.4,
        "wear_cost_eur_per_kwh": 0.04,
    }
    inputs = {
        "soc_kwh": 30.0,
        "available": True,
        "target_soc_kwh": 35.0,
        "window_latest": w.at(42.0),
    }
    return {"ev_chargers": {"second_car": config}}, {"ev_inputs": {"second_car": inputs}}


def _boiler(w: _Weather, temperature: float = 52.0) -> Part:
    config = {
        "volume_liters": 200.0,
        "elec_power_kw": 2.0,
        "cop": 1.0,
        "setpoint_c": 65.0,
        "min_temp_c": 45.0,
        "cooling_rate_k_per_hour": 1.2,
        "min_run_steps": 2,
    }
    return (
        {"thermal_boilers": {"boiler": config}},
        {"thermal_boiler_inputs": {"boiler": {"current_temp_c": temperature}}},
    )


# A detached house: 1 degree colder outside takes 0.18 kW more heat.
_BUILDING = {
    "thermal_capacity_kwh_per_k": 8.0,
    "heat_loss_coeff_kw_per_k": 0.18,
    "comfort_min_c": 19.5,
    "comfort_max_c": 21.5,
}
_ON_OFF = {"elec_power_kw": 2.5, "cop": 3.8}
_STAGES = {
    "stages": [
        {"elec_kw": 0.0, "cop": 0.0},
        {"elec_kw": 0.8, "cop": 4.5},
        {"elec_kw": 1.6, "cop": 4.0},
        {"elec_kw": 2.6, "cop": 3.3},
    ]
}


def _heat_pump(w: _Weather, kind: Sections, colder: float = 0.0) -> Part:
    config = kind | {"min_run_steps": 4, "building_thermal": _BUILDING}
    inputs = {
        "heat_needed_kwh": 0.0,
        "current_indoor_temp_c": 20.2,
        "outdoor_temp_forecast_c": w.outdoor(colder),
    }
    return (
        {"space_heating_hps": {"heat_pump": config}},
        {"space_heating_inputs": {"heat_pump": inputs}},
    )


def _combi(w: _Weather, temperature: float = 50.0) -> Part:
    config = {
        "elec_power_kw": 2.5,
        "cop_dhw": 2.6,
        "cop_sh": 3.9,
        "volume_liters": 200.0,
        "setpoint_c": 55.0,
        "min_temp_c": 42.0,
        "cooling_rate_k_per_hour": 1.0,
        "min_run_steps": 4,
        "building_thermal": _BUILDING,
    }
    inputs = {
        "current_temp_c": temperature,
        "heat_needed_kwh": 0.0,
        "current_indoor_temp_c": 20.2,
        "outdoor_temp_forecast_c": w.outdoor(),
    }
    return {"combi_heat_pumps": {"combi": config}}, {"combi_hp_inputs": {"combi": inputs}}


def _hybrid(w: _Weather) -> Part:
    config = {
        "capacity_kwh": 10.0,
        "min_soc_kwh": 1.0,
        "max_charge_kw": 5.0,
        "max_discharge_kw": 5.0,
        "battery_charge_efficiency": 0.96,
        "battery_discharge_efficiency": 0.96,
        "inverter_efficiency": 0.97,
        "max_pv_kw": 7.0,
        "wear_cost_eur_per_kwh": 0.02,
    }
    inputs = {"soc_kwh": 4.0, "pv_forecast_kw": w.sun(7.0, noon=13.0)}
    return {"hybrid_inverters": {"hybrid": config}}, {"hybrid_inverter_inputs": {"hybrid": inputs}}


def _appliances(w: _Weather) -> Part:
    profiles = {
        "dishwasher": ([2.0, 2.0, 0.05, 0.5, 0.5, 1.0], 6.0, 18.0),
        "washing_machine": ([2.0, 1.5, 0.5, 0.4, 0.2, 0.3], 1.0, 27.0),
        "dryer": ([0.45, 0.46, 0.5, 0.5, 0.5, 0.5, 0.5, 0.5], 3.0, 30.0),
    }
    windows = {
        name: {"earliest": w.at(first), "latest": w.at(last)}
        for name, (_, first, last) in profiles.items()
    }
    loads = {name: {"power_profile": profile} for name, (profile, _, _) in profiles.items()}
    return {"deferrable_loads": loads}, {"deferrable_windows": windows}


def _full_charge_due(w: _Weather, hours: float) -> Part:
    """Return a battery that has to be charged completely within ``hours``."""
    config, inputs = _battery(w, soc_ratchet={"enabled": True})
    inputs["battery_inputs"]["battery"]["last_full_utc"] = w.at(hours - 7 * 24.0)
    return config, inputs


# The devices of each home.
_HOMES: dict[str, Callable[[_Weather], list[Part]]] = {
    "battery": lambda w: [_battery(w), _panels(w)],
    # A plug-in battery, panels that can only be switched off, and three appliances.
    "reference_house": lambda w: [
        _battery(
            w,
            capacity_kwh=5.12,
            min_soc_kwh=0.56,
            charge_segments=_power(2.5, 0.9),
            discharge_segments=_power(2.5, 0.9),
            soc_ratchet={"enabled": True},
            capabilities={"zero_exchange": True},
        ),
        ({}, {"battery_inputs": {"battery": {"soc_kwh": 0.87, "last_full_utc": w.at(-35.0)}}}),
        _panels(w, 4.5, capabilities={"on_off": True}),
        _appliances(w),
    ],
    "car": lambda w: [_battery(w), _panels(w), _car(w)],
    "boiler": lambda w: [_battery(w), _panels(w), _boiler(w), _appliances(w)],
    "heat_pump": lambda w: [_battery(w), _panels(w), _heat_pump(w, _ON_OFF)],
    "staged_heat_pump": lambda w: [_battery(w), _panels(w), _heat_pump(w, _STAGES)],
    "combi": lambda w: [_battery(w), _panels(w), _combi(w)],
    "hybrid": lambda w: [_hybrid(w), _appliances(w)],
    "everything": lambda w: [
        _curved_battery(w),
        _hybrid(w),
        _panels(w, capabilities={"power_limit": True}),
        _car(w),
        _second_car(w),
        _boiler(w),
        _heat_pump(w, _STAGES),
        _appliances(w),
    ],
}


def _merge(target: Sections, extra: Sections) -> None:
    """Add ``extra`` to ``target``, section by section."""
    for key, value in extra.items():
        if isinstance(value, dict) and isinstance(target.get(key), dict):
            _merge(target[key], value)
        else:
            target[key] = copy.deepcopy(value)


def _build(
    name: str,
    parts: Callable[[_Weather], list[Part]],
    season: str,
    hours: int,
    strategy: str = "minimize_cost",
    grid_kw: float = 17.0,
    load: float = 1.0,
    flat: bool = False,
) -> Household:
    """Return the inputs and the configuration of one case.

    Args:
        name: Name of the case, which also seeds its random series.
        parts: Returns the devices of the home.
        season: ``winter``, ``spring`` or ``summer``.
        hours: Length of the horizon.
        strategy: Strategy of the solve.
        grid_kw: Limit on import and on export.
        load: Factor for the base load.
        flat: Whether every step has the same price.
    """
    w = _Weather(name, season, hours * _STEPS_PER_HOUR)
    config: Sections = {
        "mqtt": {"host": "localhost", "client_id": "benchmark"},
        "grid": {"import_limit_kw": grid_kw, "export_limit_kw": grid_kw},
        "static_loads": {"house": {}},
    }
    inputs: Sections = {
        "strategy": strategy,
        "solve_time_utc": w.start.isoformat(),
        "base_load_forecast": w.load(load),
        "pv_forecast": [0.0] * w.steps,
    } | w.prices()
    if flat:
        inputs["horizon_prices"] = [0.25] * w.steps
        inputs["horizon_export_prices"] = [0.05] * w.steps
    for part_config, part_inputs in parts(w):
        _merge(config, part_config)
        _merge(inputs, part_inputs)
    if "pv_forecasts" in inputs:
        arrays = inputs["pv_forecasts"].values()
        inputs["pv_forecast"] = [round(sum(kw), 3) for kw in zip(*arrays, strict=True)]
    return SolveBundle.model_validate(inputs), MimirheimConfig.model_validate(config)


def _load(directory: Path) -> Household:
    """Read one of the older cases."""
    return (
        SolveBundle.model_validate(json.loads((directory / "input.json").read_text())),
        MimirheimConfig.model_validate(yaml.safe_load((directory / "config.yaml").read_text())),
    )


def _cases() -> dict[str, Callable[[], Household]]:
    """Return every case by name."""
    cases: dict[str, Callable[[], Household]] = {}

    def add(label: str, home: str | Callable[[_Weather], list[Part]], season: str, hours: int,
            **options: Any) -> None:
        name = f"{label}_{season}_{hours}h"
        assert name not in cases, name
        parts = _HOMES[home] if isinstance(home, str) else home
        cases[name] = partial(_build, name, parts, season, hours, **options)

    # Heating has nothing to do in summer.
    heated = {"heat_pump", "staged_heat_pump", "combi"}
    for home in _HOMES:
        add(home, home, "winter", 48)
        add(home, home, "spring" if home in heated else "summer", 48)

    # 53 hours is the horizon of the real solve that the reference house comes from.
    add("reference_house", "reference_house", "winter", 53)
    for home in ("staged_heat_pump", "combi", "everything"):
        add(home, home, "winter", 24)
        add(home, home, "winter", 72)
    add("everything", "everything", "spring", 72)
    add("car", "car", "winter", 72)

    for home in ("battery", "car", "staged_heat_pump", "combi"):
        add(f"{home}_least_import", home, "winter", 48, strategy="minimize_consumption")
    for home in ("battery", "combi"):
        add(f"{home}_balanced", home, "winter", 48, strategy="balanced")

    for home in ("battery", "car", "staged_heat_pump", "combi"):
        add(f"{home}_flat_price", home, "winter", 48, flat=True)

    stages = [0.0, 0.5, 1.5, 3.0, 4.5, 6.0]
    hard: dict[str, tuple[Callable[[_Weather], list[Part]], str, Sections]] = {
        "curved_battery": (lambda w: [_curved_battery(w), _panels(w)], "winter", {}),
        "staged_panels": (
            lambda w: [_battery(w), _panels(w, production_stages=stages)], "summer", {},
        ),
        "full_charge_due": (lambda w: [_full_charge_due(w, 20.0), _panels(w)], "winter", {}),
        # No room can stay warm: it loses more than the heat pump can give.
        "severe_frost": (
            lambda w: [_battery(w), _heat_pump(w, _STAGES, colder=35.0)], "winter", {},
        ),
        "car_leaves_too_soon": (
            lambda w: [_battery(w), _car(w, soc=15.0, target=60.0, hours=3.0)], "winter", {},
        ),
        "cold_tank": (lambda w: [_battery(w), _boiler(w, temperature=30.0)], "winter", {}),
        "cold_combi_tank": (lambda w: [_battery(w), _combi(w, temperature=30.0)], "winter", {}),
        # The base load alone is at times above the limit of the connection.
        "small_connection": (
            lambda w: [_battery(w), _car(w), _boiler(w)], "winter", {"grid_kw": 4.0, "load": 4.0},
        ),
    }  # fmt: skip
    for label, (parts, season, options) in hard.items():
        add(label, parts, season, 48, **options)

    older = ("minimal_home_24h", "prosumer_ev_48h")
    for name in (*older, *(f"worst_case_{hours}h" for hours in (24, 48, 72))):
        cases[name] = partial(_load, Path(__file__).parent / name)
    return cases


CASES = _cases()
