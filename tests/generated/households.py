"""Generates random small households that are valid by construction.

``generate(seed)`` returns a household together with a plan that it can carry
out. The same seed always gives the same household. To look at one::

    uv run python -m tests.generated.households 17

**What valid means.** A household is valid when at least one schedule obeys
every rule in ``tests/validator``. The generator does not ask the solver for
that schedule, it writes one itself, before it knows the limits:

1. Each device gets a random configuration and does something random within its
   own limits: a battery charges when there is room, a boiler runs for at least
   its minimum run.
2. Everything the household demands is read off that plan. The tank range is
   drawn around the temperatures that occur, the departure target is at most the
   charge that the car has when it leaves, and the grid limits are at least the
   power that flows. They are often no wider than that.

So the plan is the proof that the household is valid, and the validator checks
it. A household for which the solver finds nothing is a fault, never a reason
to leave it out. The plan is not a good one, and says nothing about cost.

Every measured state lies within its configured range. Ticket 12 adds others.

This module uses no solver or device code (``scripts/import_boundaries.py``).
"""

from __future__ import annotations

import math
import random
import sys
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from mimirheim.config.schema import (
    BatteryConfig,
    EvConfig,
    HeatingStage,
    MimirheimConfig,
)
from mimirheim.core.bundle import DeviceSetpoint, ScheduleStep, SolveBundle, SolveResult
from tests.validator.engine import STEP_HOURS, Case
from tests.validator.storage import cell_power_range_kw, derated_limit_kw, max_power_kw
from tests.validator.thermal import KWH_PER_LITRE_K, staged_heat_kw

STRATEGIES = ("minimize_cost", "minimize_consumption", "balanced")

_T0 = datetime(2026, 6, 1, 12, 0, tzinfo=UTC)
_STEP = timedelta(hours=STEP_HOURS)

# Two to four hours. A minimum run is at most four steps, so several runs fit.
_MIN_STEPS, _MAX_STEPS = 8, 16


@dataclass(frozen=True)
class Household:
    """A household, its inputs and a plan that proves it valid.

    Attributes:
        seed: The seed that gives this household.
        config: Its configuration.
        bundle: The inputs of the solve.
        plan: The schedule that the household was built around, ready for the
            validator. It reports no costs and no full-charge status.
    """

    seed: int
    config: MimirheimConfig
    bundle: SolveBundle
    plan: Case


@dataclass
class _Draft:
    """A household under construction. Lists have one entry per step."""

    rng: random.Random
    steps: int
    sections: dict[str, dict[str, Any]] = field(default_factory=dict)
    inputs: dict[str, dict[str, Any]] = field(default_factory=dict)
    # What the plan does. Positive power is production, as in a schedule.
    setpoints: dict[str, list[DeviceSetpoint]] = field(default_factory=dict)
    internals: dict[tuple[str, str], list[float]] = field(default_factory=dict)
    # Power that the plan may draw in another step than the solver, which the
    # grid must have room for.
    spare_import_kw: float = 0.0

    def add(
        self, section: str, name: str, config: dict[str, Any], kind: str, power: Sequence[float],
        extras: Sequence[dict[str, Any]] | None = None,
    ) -> None:
        """Add a device with what the plan does with it."""
        self.sections.setdefault(section, {})[name] = config
        self.setpoints[name] = [
            DeviceSetpoint(kw=kw, type=kind, **(extras[t] if extras else {}))
            for t, kw in enumerate(power)
        ]

    def chance(self, probability: float) -> bool:
        return self.rng.random() < probability

    def between(self, low: float, high: float, digits: int = 2) -> float:
        return round(self.rng.uniform(low, high), digits)

    def series(self, low: float, high: float) -> list[float]:
        """Return random values that change every one to four steps, like hourly data."""
        values: list[float] = []
        while len(values) < self.steps:
            values += [self.between(low, high, 3)] * self.rng.randint(1, 4)
        return values[: self.steps]


def _floor(value: float, digits: int = 3) -> float:
    return math.floor(value * 10**digits) / 10**digits


def _ceil(value: float, digits: int = 3) -> float:
    return math.ceil(value * 10**digits) / 10**digits


def generate(seed: int) -> Household:
    """Return the household of a seed."""
    rng = random.Random(seed)
    draft = _Draft(rng, rng.randint(_MIN_STEPS, _MAX_STEPS))
    # A static load is optional, but most homes have one.
    if draft.chance(0.9):
        _add_static_loads(draft)
    for add_device in rng.sample(_DEVICES, rng.randint(1, 4)):
        add_device(draft)

    power = [sum(s[t].kw for s in draft.setpoints.values()) for t in range(draft.steps)]
    config = MimirheimConfig.model_validate(
        {
            "mqtt": {"host": "localhost", "client_id": "test"},
            # One thread, so that a seed also gives the same schedule. A solve
            # normally takes far less than a second. For the rare one that does
            # not, the best schedule so far will do: it must be valid too.
            "solver": {"threads": 1, "time_limit_seconds": 10.0},
            "objectives": _objectives(draft),
        }
        | _grid_limits(draft, power)
        | draft.sections
    )
    bundle = _bundle(draft, rng.choice(STRATEGIES))
    plan = SolveResult(
        strategy=bundle.strategy,
        solve_time_utc=_T0,
        objective_value=0.0,
        solve_status="feasible",
        schedule=[
            ScheduleStep(
                t=t,
                grid_import_kw=max(0.0, -kw),
                grid_export_kw=max(0.0, kw),
                devices={name: s[t] for name, s in draft.setpoints.items()},
            )
            for t, kw in enumerate(power)
        ],
    )
    return Household(seed, config, bundle, Case(config, bundle, plan, draft.internals))


# --- The household as a whole -------------------------------------------------


def _objectives(draft: _Draft) -> dict[str, Any]:
    objectives: dict[str, Any] = {}
    if draft.chance(0.5):
        objectives["balanced_weights"] = {
            "cost_weight": draft.between(0.1, 3.0),
            "self_sufficiency_weight": draft.between(0.1, 3.0),
        }
    if draft.chance(0.3):
        objectives["exchange_shaping_weight"] = 1e-4
    return objectives


def _grid_limits(draft: _Draft, power: Sequence[float]) -> dict[str, Any]:
    """Return a connection and caps that leave room for the plan, often only just."""
    limits: dict[str, float] = {}
    caps: dict[str, float] = {}
    peak_import = max(0.0, *(-kw for kw in power)) + draft.spare_import_kw
    peak_export = max(0.0, *power)
    for direction, peak in (("import", peak_import), ("export", peak_export)):
        tight = _ceil(peak, 2)
        roomy = _ceil(peak + draft.rng.uniform(1.0, 15.0), 1)
        kind = draft.rng.choice(("roomy", "connection", "cap"))
        limits[f"{direction}_limit_kw"] = tight if kind == "connection" else roomy
        if kind == "cap":
            caps[f"max_{direction}_kw"] = tight
    return {"grid": limits, "constraints": caps}


def _bundle(draft: _Draft, strategy: str) -> SolveBundle:
    prices = draft.series(-0.1, 0.5) if draft.chance(0.4) else draft.series(0.05, 0.45)
    if draft.chance(0.2):
        export_prices = [draft.between(-0.05, 0.1)] * draft.steps
    else:
        fee = draft.between(0.0, 0.15)
        export_prices = [round(price - fee, 4) for price in prices]
    inputs = dict(draft.inputs)
    for summed, per_device in (
        ("pv_forecast", "pv_forecasts"),
        ("base_load_forecast", "static_load_forecasts"),
    ):
        series = inputs.setdefault(per_device, {}).values()
        inputs[summed] = {"": [sum(kw) for kw in zip(*series, strict=True)] or [0.0] * draft.steps}
    return SolveBundle.model_validate(
        inputs
        | {name: inputs[name][""] for name in ("pv_forecast", "base_load_forecast")}
        | {
            "strategy": strategy,
            "solve_time_utc": _T0,
            "horizon_prices": prices,
            "horizon_export_prices": export_prices,
            "horizon_confidence": (
                [1.0] * draft.steps if draft.chance(0.5) else draft.series(0.0, 1.0)
            ),
        }
    )


# --- Loads and panels ---------------------------------------------------------


def _add_static_loads(draft: _Draft) -> None:
    for i in range(1 if draft.chance(0.75) else 2):
        load = draft.series(0.0, 3.0)
        draft.add("static_loads", f"load_{i}", {}, "static_load", [-kw for kw in load])
        draft.inputs.setdefault("static_load_forecasts", {})[f"load_{i}"] = load


def _sun(draft: _Draft, peak_kw: float) -> list[float]:
    """Return a forecast that is now and then above the peak, or below zero as noise."""
    return draft.series(-0.05, 1.2 * peak_kw) if draft.chance(0.3) else draft.series(0.0, peak_kw)


def _add_pv(draft: _Draft) -> None:
    for i in range(1 if draft.chance(0.6) else 2):
        peak = draft.between(1.0, 8.0, 1)
        forecast = _sun(draft, peak)
        available = [min(peak, max(0.0, kw)) for kw in forecast]
        mode = draft.rng.choice(("fixed", "power_limit", "on_off", "staged"))
        config: dict[str, Any] = {
            "max_power_kw": peak,
            "capabilities": {"zero_export": draft.chance(0.3)},
        }
        output: list[float] = []
        extras: list[dict[str, Any]] = []
        if mode == "staged":
            config["production_stages"] = [0.0, _floor(peak / 3, 1), _floor(peak * 0.7, 1), peak]
        elif mode != "fixed":
            config["capabilities"][mode] = True
        for kw in available:
            if mode == "power_limit":
                output.append(kw if draft.chance(0.5) else _floor(kw * draft.rng.random()))
                extras.append({"power_limit_kw": output[-1]})
            elif mode == "on_off":
                on = draft.chance(0.7)
                output.append(kw if on else 0.0)
                extras.append({"on_off_active": on})
            elif mode == "staged":
                stage = draft.rng.choice(config["production_stages"])
                output.append(min(kw, stage))
                extras.append({"power_limit_kw": stage})
            else:
                output.append(kw)
                extras.append({})
        draft.add("pv_arrays", f"pv_{i}", config, "pv", output, extras)
        draft.inputs.setdefault("pv_forecasts", {})[f"pv_{i}"] = forecast


def _add_deferrable_loads(draft: _Draft) -> None:
    for i in range(1 if draft.chance(0.7) else 2):
        name = f"appliance_{i}"
        profile = [draft.between(0.1, 2.5, 1) for _ in range(draft.rng.randint(1, 5))]
        length = len(profile)
        kind = draft.rng.choices(("window", "started", "planned", "none"), (6, 1, 1, 1))[0]
        first: int | None = None
        if kind == "window":
            first = draft.rng.randint(0, draft.steps - length)
            # Times that do not fall on a step boundary round into the window.
            earliest = first - draft.rng.choice((0, 0.5, 1, 2.5, 4))
            latest = first + length + draft.rng.choice((0, 0.5, 1, 2.5, 4))
            draft.inputs.setdefault("deferrable_windows", {})[name] = {
                "earliest": _T0 + earliest * _STEP,
                "latest": _T0 + latest * _STEP,
            }
        elif kind != "none":
            # The automation has published the start. Within a step, that may be
            # planned from either end of the step, so the grid needs some room.
            within = draft.rng.choice((0, 0.5))
            if kind == "started":
                first = -draft.rng.randint(0, length - 1)
                start = first - within
            else:
                first = draft.rng.randint(1, draft.steps - 1)
                start = first + within
            draft.spare_import_kw += max(profile) if within else 0.0
            draft.inputs.setdefault("deferrable_start_times", {})[name] = _T0 + start * _STEP
        power = [
            -profile[t - first] if first is not None and 0 <= t - first < length else 0.0
            for t in range(draft.steps)
        ]
        draft.add("deferrable_loads", name, {"power_profile": profile}, "deferrable_load", power)


# --- Storage ------------------------------------------------------------------


def _segments(draft: _Draft, max_kw: float) -> list[dict[str, float]]:
    """Return one segment, or two that together carry ``max_kw``."""
    if draft.chance(0.6):
        return [{"power_max_kw": max_kw, "efficiency": draft.between(0.85, 1.0)}]
    split = round(max_kw * 0.4, 2)
    return [
        {"power_max_kw": kw, "efficiency": draft.between(0.85, 1.0)}
        for kw in (split, round(max_kw - split, 2))
    ]


def _curve(draft: _Draft, max_kw: float) -> list[dict[str, float]]:
    return [
        {"power_kw": kw, "efficiency": draft.between(0.8, 0.98)}
        for kw in (0.0, round(max_kw * 0.3, 2), max_kw)
    ]


def _derating(draft: _Draft, minimum: float, capacity: float, max_kw: float, *, charging: bool) -> dict[str, float]:
    """Return the settings that reduce power near full or near empty."""
    room = capacity - minimum
    if charging:
        return {
            "reduce_charge_above_soc_kwh": round(minimum + room * draft.rng.uniform(0.6, 0.9), 2),
            "reduce_charge_min_kw": round(max_kw * draft.rng.uniform(0.2, 0.8), 2),
        }
    return {
        "reduce_discharge_below_soc_kwh": round(minimum + room * draft.rng.uniform(0.1, 0.4), 2),
        "reduce_discharge_min_kw": round(max_kw * draft.rng.uniform(0.2, 0.8), 2),
    }


def _start_charge(draft: _Draft, minimum: float, capacity: float) -> float:
    """Return a measured charge, often at one of the ends, where faults hide."""
    kind = draft.rng.choice(("empty", "full", "almost full", "between", "between", "between"))
    if kind == "between":
        return draft.between(minimum, capacity)
    return {"empty": minimum, "full": capacity, "almost full": round(capacity - 0.1, 2)}[kind]


def _directions(draft: _Draft) -> list[int]:
    """Return a direction per step: 1 to charge, -1 to discharge, 0 to rest.

    Batteries share one, and so do cars.
    """
    directions: list[int] = []
    while len(directions) < draft.steps:
        directions += [draft.rng.choice((-1, 0, 1))] * draft.rng.randint(1, 4)
    return directions[: draft.steps]


def _some_power(draft: _Draft, limit: float, minimum: float | None) -> float:
    """Return zero, or a power from ``minimum`` to ``limit``."""
    limit = _floor(limit, 4)
    lowest = minimum or 0.0
    if limit <= 0.0 or limit < lowest or draft.chance(0.2):
        return 0.0
    return limit if draft.chance(0.5) else _floor(draft.rng.uniform(lowest, limit), 4) or limit


def _charge_limit_kw(config: BatteryConfig | EvConfig, soc: float) -> float:
    full = max_power_kw(config.charge_segments, getattr(config, "charge_efficiency_curve", None))
    if config.reduce_charge_above_soc_kwh is None or config.reduce_charge_min_kw is None:
        return full
    return derated_limit_kw(
        soc,
        full_kw=full,
        from_kwh=config.reduce_charge_above_soc_kwh,
        reduced_kw=config.reduce_charge_min_kw,
        at_kwh=config.capacity_kwh,
    )


def _discharge_limit_kw(config: BatteryConfig | EvConfig, soc: float) -> float:
    curve = getattr(config, "discharge_efficiency_curve", None)
    full = max_power_kw(config.discharge_segments, curve)
    below = getattr(config, "reduce_discharge_below_soc_kwh", None)
    if below is None:
        return full
    return derated_limit_kw(
        soc,
        full_kw=full,
        from_kwh=below,
        reduced_kw=getattr(config, "reduce_discharge_min_kw", 0.0),
        at_kwh=config.min_soc_kwh,
    )


def _dispatch(
    draft: _Draft,
    config: BatteryConfig | EvConfig,
    start_kwh: float,
    directions: Sequence[int],
    floor_kwh: float,
) -> tuple[list[float], list[float]]:
    """Follow the directions as far as the device can.

    Returns:
        The power per step, positive when discharging, and the charge at the
        end of each step.
    """
    power, charge = [], []
    soc = start_kwh
    curves = [getattr(config, f"{d}_efficiency_curve", None) for d in ("charge", "discharge")]
    for direction in directions:
        kw = 0.0
        if direction > 0:
            # At most all of the power is stored, so this never overfills.
            room_kw = (config.capacity_kwh - soc) / STEP_HOURS
            kw = -_some_power(draft, min(_charge_limit_kw(config, soc), room_kw), config.min_charge_kw)
            _, cells = cell_power_range_kw(-kw, config.charge_segments, curves[0], charging=True)
            soc += cells * STEP_HOURS
        elif direction < 0:
            # No efficiency is below 0.8, so this never goes below the floor.
            room_kw = (soc - floor_kwh) / STEP_HOURS * 0.8
            kw = _some_power(draft, min(_discharge_limit_kw(config, soc), room_kw), config.min_discharge_kw)
            cells, _ = cell_power_range_kw(kw, config.discharge_segments, curves[1], charging=False)
            soc -= cells * STEP_HOURS
        power.append(kw)
        charge.append(soc)
    return power, charge


def _add_batteries(draft: _Draft) -> None:
    directions = _directions(draft)
    for i in range(1 if draft.chance(0.6) else 2):
        name = f"battery_{i}"
        capacity = draft.between(2.0, 15.0, 1)
        minimum = round(capacity * draft.rng.choice((0.0, 0.1, 0.2)), 2)
        charge_kw, discharge_kw = draft.between(1.0, 6.0, 1), draft.between(1.0, 6.0, 1)
        settings: dict[str, Any] = {
            "capacity_kwh": capacity,
            "min_soc_kwh": minimum,
            "wear_cost_eur_per_kwh": draft.rng.choice((0.0, 0.02, 0.1)),
            "capabilities": {"zero_exchange": draft.chance(0.4)},
        }
        if draft.chance(0.25):
            settings["charge_efficiency_curve"] = _curve(draft, charge_kw)
            settings["discharge_efficiency_curve"] = _curve(draft, discharge_kw)
        else:
            settings["charge_segments"] = _segments(draft, charge_kw)
            settings["discharge_segments"] = _segments(draft, discharge_kw)
        if draft.chance(0.3):
            settings |= _derating(draft, minimum, capacity, charge_kw, charging=True)
        if draft.chance(0.3):
            settings |= _derating(draft, minimum, capacity, discharge_kw, charging=False)
        if draft.chance(0.3):
            settings["min_charge_kw"] = round(charge_kw * draft.rng.uniform(0.1, 0.6), 2)
        if draft.chance(0.3):
            settings["min_discharge_kw"] = round(discharge_kw * draft.rng.uniform(0.1, 0.6), 2)
        if draft.chance(0.3):
            settings["optimal_lower_soc_kwh"] = round((minimum + capacity) / 2, 2)
            settings["soc_low_penalty_eur_per_kwh_h"] = draft.between(0.0, 0.1, 3)
        start = _start_charge(draft, minimum, capacity)
        inputs: dict[str, Any] = {"soc_kwh": start}
        floor = minimum
        if draft.chance(0.2):
            # A periodic full charge, due between two missed intervals ago and
            # just beyond the horizon. The plan ignores it: mimirheim lowers
            # a target that is out of reach, so it never makes a household
            # invalid. Only the raised floor is hard, and that is never above
            # the measured charge.
            settings["soc_ratchet"] = {
                "enabled": True,
                "target_interval_days": 7.0,
                "hold_hours": draft.rng.choice((0.0, 0.5, 1.0)),
            }
            due = draft.rng.choice((-7 * 96, -4, 0, 0.5, 3, draft.steps - 1, draft.steps + 2))
            inputs["last_full_utc"] = _T0 - timedelta(days=7) + due * _STEP
            floor = start
        config = BatteryConfig.model_validate(settings)
        power, charge = _dispatch(draft, config, start, directions, floor)
        draft.add("batteries", name, settings, "battery", power, [{"soc_kwh": c} for c in charge])
        draft.inputs.setdefault("battery_inputs", {})[name] = inputs


def _add_evs(draft: _Draft) -> None:
    directions = _directions(draft)
    for i in range(1 if draft.chance(0.6) else 2):
        _add_ev(draft, f"car_{i}", directions)


def _add_ev(draft: _Draft, name: str, directions: Sequence[int]) -> None:
    capacity = draft.between(20.0, 80.0, 0)
    minimum = round(capacity * draft.rng.choice((0.0, 0.1)), 1)
    charge_kw, discharge_kw = draft.rng.choice((3.7, 7.4, 11.0)), draft.rng.choice((3.7, 7.4))
    v2h = draft.chance(0.5)
    settings: dict[str, Any] = {
        "capacity_kwh": capacity,
        "min_soc_kwh": minimum,
        "charge_segments": _segments(draft, charge_kw),
        "discharge_segments": _segments(draft, discharge_kw) if v2h else [],
        "wear_cost_eur_per_kwh": draft.rng.choice((0.0, 0.05)) if v2h else 0.0,
        "capabilities": {
            "v2h": v2h,
            "zero_exchange": v2h and draft.chance(0.4),
            "loadbalance": draft.chance(0.3),
        },
    }
    if draft.chance(0.3):
        settings |= _derating(draft, minimum, capacity, charge_kw, charging=True)
    if draft.chance(0.5):
        settings["min_charge_kw"] = 1.4 if charge_kw < 11.0 else 4.14
    if v2h and draft.chance(0.3):
        settings["min_discharge_kw"] = 1.0
    config = EvConfig.model_validate(settings)
    start = _start_charge(draft, minimum, capacity)
    if draft.chance(0.15):
        # No car. The charge is the last one that was seen, and stays unused.
        draft.inputs.setdefault("ev_inputs", {})[name] = {"soc_kwh": start, "available": False}
        draft.add("ev_chargers", name, settings, "ev_charger", [0.0] * draft.steps)
        return

    inputs: dict[str, Any] = {"soc_kwh": start, "available": True}
    opens, leaves = 0, draft.steps
    if draft.chance(0.6):
        leaves = draft.rng.randint(1, draft.steps + 2)
        within = draft.rng.choice((0, 0.5))
        inputs["window_latest"] = _T0 + (leaves + within) * _STEP
    if draft.chance(0.3):
        opens = draft.rng.randint(0, min(leaves, draft.steps) - 1)
        inputs["window_earliest"] = _T0 + opens * _STEP
    possible = [
        0 if t >= leaves or (d > 0 and t < opens) or (d < 0 and not v2h) else d
        for t, d in enumerate(directions)
    ]
    power, charge = _dispatch(draft, config, start, possible, minimum)
    if "window_latest" in inputs and draft.chance(0.8):
        reached = charge[min(leaves, draft.steps) - 1]
        inputs["target_soc_kwh"] = _floor(reached if draft.chance(0.6) else reached * 0.95)
        moments = [t for t in range(opens, min(leaves, draft.steps)) if directions[t] > 0]
        if start == round(capacity - 0.1, 2) and moments and draft.chance(0.5):
            # The end of a charging session: the user asks for a full car. One
            # step can store more than is missing. A charger whose minimum power
            # is too high for that cannot charge at all, and mimirheim lowers
            # the target to that before the solve.
            step_kw = _top_up_kw(config, start, capacity)
            full = start if step_kw == 0.0 else capacity
            inputs["target_soc_kwh"] = full
            power = [-step_kw if t == moments[0] else 0.0 for t in range(draft.steps)]
            charge = [start if t < moments[0] else full for t in range(draft.steps)]
    draft.add("ev_chargers", name, settings, "ev_charger", power, [{"soc_kwh": c} for c in charge])
    draft.inputs.setdefault("ev_inputs", {})[name] = inputs


def _top_up_kw(config: EvConfig, start_kwh: float, target_kwh: float) -> float:
    """Return the power that fills a car in one step, or 0 if that is below its minimum."""
    low, high = 0.0, _charge_limit_kw(config, start_kwh)
    for _ in range(60):
        middle = (low + high) / 2
        _, cells = cell_power_range_kw(middle, config.charge_segments, None, charging=True)
        low, high = (low, middle) if start_kwh + cells * STEP_HOURS >= target_kwh else (middle, high)
    minimum = config.min_charge_kw or 0.0
    return high if high >= min(minimum, _charge_limit_kw(config, start_kwh)) else 0.0


def _add_hybrid(draft: _Draft) -> None:
    name = "hybrid"
    capacity = draft.between(3.0, 15.0, 1)
    minimum = round(capacity * draft.rng.choice((0.0, 0.1)), 2)
    charge_kw, discharge_kw = draft.between(1.0, 6.0, 1), draft.between(1.0, 6.0, 1)
    peak = draft.between(1.0, 8.0, 1)
    config: dict[str, Any] = {
        "capacity_kwh": capacity,
        "min_soc_kwh": minimum,
        "max_charge_kw": charge_kw,
        "max_discharge_kw": discharge_kw,
        "battery_charge_efficiency": draft.between(0.85, 1.0),
        "battery_discharge_efficiency": draft.between(0.85, 1.0),
        "inverter_efficiency": draft.between(0.9, 1.0),
        "max_pv_kw": peak,
        "wear_cost_eur_per_kwh": draft.rng.choice((0.0, 0.02)),
        "capabilities": {"zero_exchange": draft.chance(0.4)},
    }
    if draft.chance(0.3):
        config |= _derating(draft, minimum, capacity, charge_kw, charging=True)
    if draft.chance(0.3):
        config |= _derating(draft, minimum, capacity, discharge_kw, charging=False)
    if draft.chance(0.3):
        config["min_charge_kw"] = round(charge_kw * 0.2, 2)
    if draft.chance(0.3):
        config["min_discharge_kw"] = round(discharge_kw * 0.2, 2)
    start = _start_charge(draft, minimum, capacity)
    forecast = _sun(draft, peak)

    # The battery, seen from the DC bus, is a battery with one segment.
    battery = BatteryConfig.model_validate(
        {
            key: value
            for key, value in config.items()
            if key in ("capacity_kwh", "min_soc_kwh") or key.startswith(("reduce_", "min_"))
        }
        | {
            f"{direction}_segments": [
                {"power_max_kw": kw, "efficiency": config[f"battery_{direction}_efficiency"]}
            ]
            for direction, kw in (("charge", charge_kw), ("discharge", discharge_kw))
        }
    )
    dc, charge = _dispatch(draft, battery, start, _directions(draft), minimum)
    panels = [min(peak, max(0.0, kw)) * (1.0 if draft.chance(0.8) else 0.5) for kw in forecast]
    efficiency = config["inverter_efficiency"]
    surplus = [pv + kw for pv, kw in zip(panels, dc, strict=True)]
    power = [kw * efficiency if kw > 0 else kw / efficiency for kw in surplus]
    draft.internals[name, "pv_kw"] = panels
    draft.internals[name, "charge_kw"] = [max(0.0, -kw) for kw in dc]
    draft.internals[name, "discharge_kw"] = [max(0.0, kw) for kw in dc]
    soc = [{"soc_kwh": c} for c in charge]
    draft.add("hybrid_inverters", name, config, "hybrid_inverter", power, soc)
    draft.inputs["hybrid_inverter_inputs"] = {name: {"soc_kwh": start, "pv_forecast_kw": forecast}}


# --- Heat ---------------------------------------------------------------------


def _runs(draft: _Draft, minimum: int) -> list[bool]:
    """Return when a heater is on, in runs that only the horizon cuts short."""
    on: list[bool] = []
    while len(on) < draft.steps:
        on += [False] * draft.rng.randint(0 if not on else 1, 6)
        on += [True] * (max(1, minimum) + draft.rng.randint(0, 3))
    return on[: draft.steps]


def _range_around(draft: _Draft, values: Sequence[float], widest: float) -> tuple[float, float]:
    """Return a range that holds all values, with little or no room to spare."""

    def spare() -> float:
        return draft.rng.choice((0.0, 0.0, draft.rng.uniform(0.0, widest)))

    # The range may not be empty, also when the values are all the same.
    return _floor(min(values) - spare() - 0.01, 2), _ceil(max(values) + spare() + 0.01, 2)


def _tank(draft: _Draft, heat_kw: Sequence[float]) -> tuple[dict[str, float], float]:
    """Return the settings of a tank that can take this heat, and its temperature."""
    litres, cooling = draft.rng.choice((80.0, 150.0, 300.0)), draft.between(0.1, 3.0, 1)
    start = draft.between(42.0, 60.0, 1)
    temperatures = [start]
    for kw in heat_kw:
        rise = kw * STEP_HOURS / (litres * KWH_PER_LITRE_K)
        temperatures.append(temperatures[-1] - cooling * STEP_HOURS + rise)
    low, high = _range_around(draft, temperatures, 10.0)
    settings = {
        "volume_liters": litres,
        "cooling_rate_k_per_hour": cooling,
        "min_temp_c": low,
        "setpoint_c": high,
    }
    return settings, start


def _building(draft: _Draft, heat_kw: Sequence[float]) -> tuple[dict[str, float], dict[str, Any]]:
    """Return a building that is comfortable with this heat, and its temperatures."""
    capacity, loss = draft.between(3.0, 15.0, 1), draft.between(0.05, 0.6)
    outdoor = draft.series(-5.0, 15.0)
    start = draft.between(19.0, 22.0, 1)
    temperatures = [start]
    for kw, outside in zip(heat_kw, outdoor, strict=True):
        change = (kw - loss * (temperatures[-1] - outside)) * STEP_HOURS / capacity
        temperatures.append(temperatures[-1] + change)
    low, high = _range_around(draft, temperatures, 2.0)
    settings = {
        "thermal_capacity_kwh_per_k": capacity,
        "heat_loss_coeff_kw_per_k": loss,
        "comfort_min_c": low,
        "comfort_max_c": high,
    }
    return settings, {"current_indoor_temp_c": start, "outdoor_temp_forecast_c": outdoor}


def _demand_kwh(draft: _Draft, heat_kw: Sequence[float]) -> float:
    """Return a demand that this heat meets, sometimes exactly."""
    return _floor(sum(heat_kw) * STEP_HOURS * draft.rng.choice((1.0, 0.9, 0.5)))


def _add_boiler(draft: _Draft) -> None:
    kw, cop = draft.between(0.5, 3.0, 1), draft.rng.choice((1.0, 2.5, 3.5))
    minimum = draft.rng.choice((0, 2, 4))
    on = _runs(draft, minimum)
    tank, start = _tank(draft, [kw * cop * step for step in on])
    config = tank | {
        "elec_power_kw": kw,
        "cop": cop,
        "min_run_steps": minimum,
        "wear_cost_eur_per_kwh": draft.rng.choice((0.0, 0.02)),
    }
    power = [-kw * step for step in on]
    draft.add("thermal_boilers", "boiler", config, "thermal_boiler", power)
    draft.inputs["thermal_boiler_inputs"] = {"boiler": {"current_temp_c": start}}


def _add_space_heating(draft: _Draft) -> None:
    minimum = draft.rng.choice((0, 2, 4))
    config: dict[str, Any] = {"min_run_steps": minimum}
    # Without a building model, no demand means that the heat pump stays off.
    has_building = draft.chance(0.4)
    idle = not has_building and draft.chance(0.25)
    on = [False] * draft.steps if idle else _runs(draft, minimum)
    heat: Callable[[float], float]
    if draft.chance(0.5):
        top = draft.between(1.5, 5.0, 1)
        config["stages"] = [
            {"elec_kw": 0.0, "cop": 0.0},
            {"elec_kw": round(top * 0.4, 2), "cop": draft.between(3.5, 5.0, 1)},
            {"elec_kw": top, "cop": draft.between(2.0, 3.5, 1)},
        ]
        stages = [HeatingStage.model_validate(stage) for stage in config["stages"]]
        lowest = stages[1].elec_kw
        drawn = [
            step * draft.rng.choice((lowest, top, draft.between(lowest, top, 3))) for step in on
        ]

        def heat(kw: float) -> float:
            return staged_heat_kw(stages, kw)
    else:
        config |= {"elec_power_kw": draft.between(0.8, 4.0, 1), "cop": draft.between(2.0, 5.0, 1)}
        drawn = [config["elec_power_kw"] * step for step in on]

        def heat(kw: float) -> float:
            return kw * config["cop"]

    heat_kw = [heat(kw) for kw in drawn]
    inputs: dict[str, Any] = {"heat_needed_kwh": _demand_kwh(draft, heat_kw)}
    if has_building:
        config["building_thermal"], temperatures = _building(draft, heat_kw)
        inputs |= temperatures
    power = [-kw for kw in drawn]
    draft.add("space_heating_hps", "heat_pump", config, "space_heating_hp", power)
    draft.inputs["space_heating_inputs"] = {"heat_pump": inputs}


def _add_combi(draft: _Draft) -> None:
    kw = draft.between(0.8, 3.0, 1)
    config: dict[str, Any] = {
        "elec_power_kw": kw,
        "cop_dhw": draft.between(2.0, 3.0, 1),
        "cop_sh": draft.between(3.0, 5.0, 1),
        "min_run_steps": draft.rng.choice((0, 2, 4)),
    }
    has_building = draft.chance(0.4)
    only_water = not has_building and draft.chance(0.25)
    on = _runs(draft, config["min_run_steps"])
    for_water = [step and (only_water or draft.chance(0.4)) for step in on]
    water = [kw * step for step in for_water]
    space = [kw * (step and not w) for step, w in zip(on, for_water, strict=True)]
    tank, start = _tank(draft, [used * config["cop_dhw"] for used in water])
    space_heat = [used * config["cop_sh"] for used in space]
    inputs: dict[str, Any] = {
        "current_temp_c": start,
        "heat_needed_kwh": _demand_kwh(draft, space_heat),
    }
    if has_building:
        config["building_thermal"], temperatures = _building(draft, space_heat)
        inputs |= temperatures
    draft.internals["combi", "hot_water_kw"] = water
    draft.internals["combi", "space_heating_kw"] = space
    power = [-kw * step for step in on]
    draft.add("combi_heat_pumps", "combi", config | tank, "combi_heat_pump", power)
    draft.inputs["combi_hp_inputs"] = {"combi": inputs}


_DEVICES: tuple[Callable[[_Draft], None], ...] = (
    _add_pv,
    _add_deferrable_loads,
    _add_batteries,
    _add_evs,
    _add_hybrid,
    _add_boiler,
    _add_space_heating,
    _add_combi,
)


def describe(household: Household) -> Iterator[str]:
    """Yield the configuration, the inputs and the plan of a household as JSON."""
    yield household.config.model_dump_json(indent=2, exclude_defaults=True)
    yield household.bundle.model_dump_json(indent=2, exclude_defaults=True)
    yield household.plan.result.model_dump_json(indent=2, exclude_defaults=True)


if __name__ == "__main__":
    print("\n".join(describe(generate(int(sys.argv[1])))))
