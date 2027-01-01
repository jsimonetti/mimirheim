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

Every measured state lies within its configured range, unless ``outside=True``.
Then most devices start outside theirs, or have a higher heat demand than they
can meet, and the plan brings them back as fast as the device can. To look at
such a household, add the word ``outside`` to the command above.

``ask_too_much`` changes a household so that its plan may no longer be good
enough: more heat, a fuller car, a room that has to be warmer in colder
weather, or a tank that has to be warmer or cools faster. The plan still proves that a schedule exists, because such a limit may
be missed when nothing can keep it. Whether that is so is not known here; the
validator judges it. Add the words ``too much`` to the command to look at one.

``crowd`` adds one or two appliances that often do not fit on the connection. The
plan leaves them out, and still proves that a schedule exists. Add the word
``crowded`` to the command to look at one.

``overload`` lowers the limits on grid power until the loads or the panels are above
them. A schedule still exists, because the limit may then be exceeded, but the plan is
not one: its other devices know nothing of the lower limit. Add the word ``overloaded``
to the command to look at one.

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
    DeferrableLoadConfig,
    EvConfig,
    HeatingStage,
    MimirheimConfig,
    SolverConfig,
)
from mimirheim.core.bundle import (
    DeferrableWindow,
    DeviceSetpoint,
    ScheduleStep,
    SolveBundle,
    SolveResult,
)
from tests.validator.connection import cannot_be_limited
from tests.validator.engine import STEP_HOURS, Case
from tests.validator.storage import cell_power_range_kw, derated_limit_kw, max_power_kw
from tests.validator.thermal import KWH_PER_LITRE_K, staged_heat_kw

STRATEGIES = ("minimize_cost", "minimize_consumption")
# What a household draws from. The third was ``balanced``, which is removed. Its place
# is kept, so that a seed still gives the same household.
_DRAWN_STRATEGIES = (*STRATEGIES, "minimize_cost")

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
    # Whether measured states may lie outside their range.
    outside: bool = False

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

    def side(self) -> int:
        """Return where a device starts: -1 below its range, 1 above it, 0 inside."""
        return self.rng.choice((-1, -1, 0, 1, 1)) if self.outside else 0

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


def generate(seed: int, *, outside: bool = False) -> Household:
    """Return the household of a seed.

    Args:
        seed: Any number.
        outside: Whether most devices start outside their range. This gives a
            different household than the same seed without it.
    """
    rng = random.Random(f"outside {seed}" if outside else seed)
    draft = _Draft(rng, rng.randint(_MIN_STEPS, _MAX_STEPS), outside=outside)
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
    bundle = _bundle(draft, rng.choice(_DRAWN_STRATEGIES))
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
        deferrable_recommended_starts={
            name: _T0 + next(t for t, s in enumerate(draft.setpoints[name]) if s.kw) * _STEP
            for name in bundle.deferrable_windows
            if any(s.kw for s in draft.setpoints[name])
        },
    )
    return Household(seed, config, bundle, Case(config, bundle, plan, draft.internals))


def _with_time_for_a_proof(config: MimirheimConfig) -> MimirheimConfig:
    """Return the configuration with the default time limit of the solver.

    The validator asks for the smallest amount by which a demand can be missed. To
    prove that amount, the solver runs several times within one time limit, and one
    run can take some seconds. The short limit of `generate` leaves too little for it.
    """
    solver = config.solver.model_copy(
        update={"time_limit_seconds": SolverConfig().time_limit_seconds}
    )
    return config.model_copy(update={"solver": solver})


def ask_too_much(household: Household) -> Household:
    """Return the household with demands that its plan does not meet.

    The connection is usually no wider than the plan needs.
    So some demands are out of reach, and others only take a better plan.

    Args:
        household: A household whose devices start in their range.
    """
    rng = random.Random(f"too much {household.seed}")
    bundle, config, plan = household.bundle, household.config, household.plan.result

    cars = {}
    for name, car in bundle.ev_inputs.items():
        capacity = config.ev_chargers[name].capacity_kwh
        if car.window_latest is not None:
            missing = max(0.0, capacity - car.soc_kwh)
            target = car.soc_kwh + _floor(missing * rng.choice((0.1, 0.3, 1.0)))
            car = car.model_copy(update={"target_soc_kwh": max(target, car.target_soc_kwh or 0.0)})
        cars[name] = car

    rooms: dict[str, Any] = {}
    states: dict[str, Any] = {}
    for section, name_of_inputs in (
        ("space_heating_hps", "space_heating_inputs"),
        ("combi_heat_pumps", "combi_hp_inputs"),
    ):
        rooms[section], states[name_of_inputs] = {}, {}
        for name, heat_pump in getattr(config, section).items():
            state = getattr(bundle, name_of_inputs)[name]
            room = heat_pump.building_thermal
            if room is None:
                more = _ceil(state.heat_needed_kwh * rng.uniform(1.0, 3.0))
                state = state.model_copy(update={"heat_needed_kwh": more})
            else:
                start = state.current_indoor_temp_c
                lowest = _floor(rng.uniform(room.comfort_min_c, start), 2)
                room = room.model_copy(update={"comfort_min_c": lowest})
                # Now and then a heat wave instead. Then the combined heat pump
                # of the plan would heat a warm room, so it only gets frost.
                heat_wave = section == "space_heating_hps" and rng.random() < 0.3
                change = rng.uniform(15.0, 30.0) if heat_wave else -rng.uniform(0.0, 40.0)
                outdoor = [round(c + change, 3) for c in state.outdoor_temp_forecast_c]
                state = state.model_copy(update={"outdoor_temp_forecast_c": outdoor})
                heat_pump = heat_pump.model_copy(update={"building_thermal": room})
            rooms[section][name] = heat_pump
            states[name_of_inputs][name] = state

    _ask_too_much_of_tanks(household, rooms)

    # The start of an appliance can be read in two ways, which takes some room.
    if not config.deferrable_loads and rng.random() < 0.7:
        peak = _ceil(max(step.grid_import_kw for step in plan.schedule), 2)
        rooms["grid"] = config.grid.model_copy(update={"import_limit_kw": peak})
        if config.static_loads:
            plan, load = _use_up_the_connection(rng, plan, peak, min(config.static_loads))
            forecasts = bundle.static_load_forecasts | {min(config.static_loads): load}
            states["static_load_forecasts"] = forecasts
            states["base_load_forecast"] = [
                sum(kw) for kw in zip(*forecasts.values(), strict=True)
            ]
    config = _with_time_for_a_proof(config.model_copy(update=rooms))
    bundle = bundle.model_copy(update=states | {"ev_inputs": cars})
    return Household(
        household.seed, config, bundle, Case(config, bundle, plan, household.plan.internals)
    )


def _ask_too_much_of_tanks(household: Household, sections: dict[str, Any]) -> None:
    """Let about half of the tanks need more heat than the plan gives them.

    The water has to stay warmer, cools faster, or both. It still starts warm
    enough, and the plan never takes it above ``setpoint_c``: that stays the same.

    Args:
        household: The household before the change.
        sections: New values for sections of the configuration. The heat pumps in
            it are replaced, and the boilers are added.
    """
    # A generator of its own, so that the rest of the household does not change.
    rng = random.Random(f"too much hot water {household.seed}")
    config, bundle = household.config, household.bundle
    sections["thermal_boilers"] = dict(config.thermal_boilers)
    for section, inputs in (
        ("thermal_boilers", bundle.thermal_boiler_inputs),
        ("combi_heat_pumps", bundle.combi_hp_inputs),
    ):
        for name, tank in sections[section].items():
            change: dict[str, float] = {}
            if rng.random() < 0.5:
                start = inputs[name].current_temp_c
                lowest = max(tank.min_temp_c, _floor(rng.uniform(tank.min_temp_c, start), 2))
                # Always below the setpoint, which can be only just above the start.
                change["min_temp_c"] = min(lowest, tank.setpoint_c - 0.01)
                if rng.random() < 0.5:
                    faster = tank.cooling_rate_k_per_hour * rng.uniform(1.0, 5.0)
                    change["cooling_rate_k_per_hour"] = round(faster, 1)
            sections[section][name] = tank.model_copy(update=change)


def crowd(household: Household) -> Household:
    """Return the household with appliances that ask for much of its connection.

    Half of the households are asked for too much first. Each new appliance has a
    window with room for its run. Its power is up to a quarter above the import
    limit. So some fit in their window, some only later and some never.

    Args:
        household: A household whose devices start in their range.
    """
    rng = random.Random(f"crowded {household.seed}")
    if rng.random() < 0.5:
        household = ask_too_much(household)
    config, bundle, plan = household.config, household.bundle, household.plan.result
    steps = len(plan.schedule)
    limit = min(config.grid.import_limit_kw, config.constraints.max_import_kw or math.inf)
    loads = dict(config.deferrable_loads)
    windows = dict(bundle.deferrable_windows)
    schedule = plan.schedule
    for i in range(rng.randint(1, 2)):
        name = f"extra_{i}"
        # Above zero, also on a connection without import.
        powers = [max(0.1, round(limit * rng.uniform(0.2, 1.25), 2)) for _ in range(rng.randint(1, 4))]
        loads[name] = DeferrableLoadConfig(power_profile=powers)
        opens = rng.randint(0, steps - len(powers))
        ends = opens + len(powers) + rng.choice((0, 0, 1, 3))
        windows[name] = DeferrableWindow(
            earliest=_T0 + opens * _STEP, latest=_T0 + ends * _STEP
        )
        off = DeviceSetpoint(kw=0.0, type="deferrable_load")
        schedule = [
            step.model_copy(update={"devices": step.devices | {name: off}}) for step in schedule
        ]
    config = _with_time_for_a_proof(config.model_copy(update={"deferrable_loads": loads}))
    bundle = bundle.model_copy(update={"deferrable_windows": windows})
    plan = plan.model_copy(update={"schedule": schedule})
    return Household(
        household.seed, config, bundle, Case(config, bundle, plan, household.plan.internals)
    )


def overload(household: Household) -> Household:
    """Return the household with loads or panels that need more than a limit.

    Half of the households are asked for too much first.

    Args:
        household: A household whose devices start in their range.
    """
    rng = random.Random(f"overloaded {household.seed}")
    if rng.random() < 0.5:
        household = ask_too_much(household)
    config, bundle = household.config, household.bundle
    fixed = [name for name, panels in config.pv_arrays.items() if cannot_be_limited(panels)]
    fixed += config.static_loads
    # What the panels deliver when everything that has a choice is off, less the loads.
    power = [
        sum(step.devices[name].kw for name in fixed) for step in household.plan.result.schedule
    ]
    limits, caps = {}, {}
    for direction, peak in (("import", -min(power)), ("export", max(power))):
        lower = _floor(max(0.0, peak) * rng.uniform(0.3, 1.0), 2)
        kind = rng.choice(("connection", "cap", "both"))
        if kind != "cap":
            limits[f"{direction}_limit_kw"] = lower
        if kind != "connection":
            caps[f"max_{direction}_kw"] = _floor(lower * rng.uniform(0.5, 1.0), 2)
    config = _with_time_for_a_proof(
        config.model_copy(
            update={
                "grid": config.grid.model_copy(update=limits),
                "constraints": config.constraints.model_copy(update=caps),
            }
        )
    )
    plan = Case(config, bundle, household.plan.result, household.plan.internals)
    return Household(household.seed, config, bundle, plan)


def _use_up_the_connection(
    rng: random.Random, plan: SolveResult, limit_kw: float, load: str
) -> tuple[SolveResult, list[float]]:
    """Let a load take what the plan leaves of the connection, in about half of the steps.

    Returns:
        The plan with that load, and the power of the load in each step.
    """
    schedule = []
    for step in plan.schedule:
        spare = limit_kw - step.grid_import_kw if step.grid_export_kw == 0.0 else 0.0
        extra = _floor(spare) if rng.random() < 0.5 else 0.0
        setpoint = step.devices[load]
        more = setpoint.model_copy(update={"kw": setpoint.kw - extra})
        schedule.append(
            step.model_copy(
                update={
                    "grid_import_kw": step.grid_import_kw + extra,
                    "devices": step.devices | {load: more},
                }
            )
        )
    power = [-step.devices[load].kw for step in schedule]
    return plan.model_copy(update={"schedule": schedule}), power


# --- The household as a whole -------------------------------------------------


def _objectives(draft: _Draft) -> dict[str, Any]:
    objectives: dict[str, Any] = {}
    if draft.chance(0.5):
        # These were the weights of ``balanced``, which is removed. The numbers are
        # still drawn, so that a seed gives the same household.
        draft.between(0.1, 3.0)
        draft.between(0.1, 3.0)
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


def _start_charge(draft: _Draft, minimum: float, capacity: float, side: int = 0) -> float:
    """Return a measured charge, often at one of the ends, where faults hide."""
    if side > 0:
        return draft.between(capacity * 1.02, capacity * 1.3)
    if side < 0 and minimum > 0.0:
        return _floor(draft.between(0.0, minimum * 0.95), 2)
    kind = draft.rng.choice(("empty", "full", "almost full", "between", "between", "between"))
    if kind == "between":
        return draft.between(minimum, capacity)
    return {"empty": minimum, "full": capacity, "almost full": round(capacity - 0.1, 2)}[kind]


def _directions(draft: _Draft, side: int = 0) -> list[int]:
    """Return a direction per step: 1 to charge, -1 to discharge, 0 to rest.

    Batteries share one, and so do cars. When they start outside their range on
    one side, it is always the direction that brings them back.
    """
    if side:
        return [-side] * draft.steps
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


def _recovery_kw(
    config: BatteryConfig | EvConfig, soc: float, limit: float, *, charging: bool
) -> tuple[float, float]:
    """Return the power that brings storage back fastest, and that power at the cells."""
    direction = "charge" if charging else "discharge"
    segments = getattr(config, f"{direction}_segments")
    curve = getattr(config, f"{direction}_efficiency_curve", None)

    def cells(kw: float) -> float:
        return cell_power_range_kw(kw, segments, curve, charging=charging)[1]

    powers = [limit, *(point.power_kw for point in curve or [] if point.power_kw < limit)]
    fastest = max(powers, key=cells)
    if not charging and soc - cells(fastest) * STEP_HOURS < config.min_soc_kwh:
        # A small battery would become too empty. Less also brings it back, and
        # this is still above any minimum power.
        fastest = _floor(0.6 * limit, 4)
    return fastest, cells(fastest)


def _dispatch(
    draft: _Draft,
    config: BatteryConfig | EvConfig,
    start_kwh: float,
    directions: Sequence[int],
    floor_kwh: float,
) -> tuple[list[float], list[float]]:
    """Follow the directions as far as the device can, and at full power while outside its range.

    Returns:
        The power per step, positive when discharging, and the charge at the
        end of each step.
    """
    power, charge = [], []
    soc = start_kwh
    curves = [getattr(config, f"{d}_efficiency_curve", None) for d in ("charge", "discharge")]
    for direction in directions:
        kw = 0.0
        if direction > 0 and soc < config.min_soc_kwh:
            kw, cells = _recovery_kw(config, soc, _charge_limit_kw(config, soc), charging=True)
            soc += cells * STEP_HOURS
            kw = -kw
        elif direction < 0 and soc > config.capacity_kwh:
            kw, cells = _recovery_kw(config, soc, _discharge_limit_kw(config, soc), charging=False)
            soc -= cells * STEP_HOURS
        elif direction > 0:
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
    side = draft.side()
    directions = _directions(draft, side)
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
        start = _start_charge(draft, minimum, capacity, side)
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
    side = draft.side()
    directions = _directions(draft, side)
    for i in range(1 if draft.chance(0.6) else 2):
        _add_ev(draft, f"car_{i}", directions, side)


def _add_ev(draft: _Draft, name: str, directions: Sequence[int], side: int) -> None:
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
    start = _start_charge(draft, minimum, capacity, side)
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
        reached = min(charge[min(leaves, draft.steps) - 1], capacity)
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
    side = draft.side()
    start = _start_charge(draft, minimum, capacity, side)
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
    dc, charge = _dispatch(draft, battery, start, _directions(draft, side), minimum)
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


def _runs(draft: _Draft, minimum: int, side: int = 0) -> list[bool]:
    """Return when a heater is on, in runs that only the horizon cuts short.

    A heater whose tank or house starts too cold begins with a run, and one
    whose tank or house starts too warm begins with a pause.
    """
    on: list[bool] = []
    if side < 0:
        on = [True] * (max(1, minimum) + draft.rng.randint(0, 6))
    elif side > 0:
        on = [False] * draft.rng.randint(2, draft.steps)
    while len(on) < draft.steps:
        on += [False] * draft.rng.randint(0 if not on else 1, 6)
        on += [True] * (max(1, minimum) + draft.rng.randint(0, 3))
    return on[: draft.steps]


def _range_around(
    draft: _Draft, values: Sequence[float], widest: float, best_steps: int = 0, side: int = 0
) -> tuple[float, float]:
    """Return a range that holds all values, with little or no room to spare.

    With a ``side``, the first value lies outside the range if possible: up to
    ``best_steps`` of the next ones may be outside too. In those steps the
    device does its best to return.
    """

    def spare() -> float:
        return draft.rng.choice((0.0, 0.0, draft.rng.uniform(0.0, widest)))

    if side:
        # Every step after which all values lie on the inside of the start.
        returns = [
            t
            for t in range(1, min(best_steps, len(values) - 1) + 1)
            if all(side * (values[0] - value) > 0.05 for value in values[t:])
        ]
        if returns:
            inside = values[draft.rng.choice(returns) :]
            if side < 0:
                return _floor(min(inside), 2), _ceil(max(values) + spare() + 0.01, 2)
            return _floor(min(values) - spare() - 0.01, 2), _ceil(max(inside), 2)
    # The range may not be empty, also when the values are all the same.
    return _floor(min(values) - spare() - 0.01, 2), _ceil(max(values) + spare() + 0.01, 2)


def _best_steps(on: Sequence[bool], side: int) -> int:
    """Return in how many steps from the start a heater helps its tank or house to return."""
    return next((t for t, step in enumerate(on) if step != (side < 0)), len(on))


def _tank(
    draft: _Draft, heat_kw: Sequence[float], best_steps: int = 0, side: int = 0
) -> tuple[dict[str, float], float]:
    """Return the settings of a tank that can take this heat, and its temperature."""
    litres, cooling = draft.rng.choice((80.0, 150.0, 300.0)), draft.between(0.1, 3.0, 1)
    start = draft.between(42.0, 60.0, 1)
    temperatures = [start]
    for kw in heat_kw:
        rise = kw * STEP_HOURS / (litres * KWH_PER_LITRE_K)
        temperatures.append(temperatures[-1] - cooling * STEP_HOURS + rise)
    low, high = _range_around(draft, temperatures, 10.0, best_steps, side)
    settings = {
        "volume_liters": litres,
        "cooling_rate_k_per_hour": cooling,
        "min_temp_c": low,
        "setpoint_c": high,
    }
    return settings, start


def _building(
    draft: _Draft, heat_kw: Sequence[float], best_steps: int = 0, side: int = 0
) -> tuple[dict[str, float], dict[str, Any]]:
    """Return a building that is comfortable with this heat, and its temperatures."""
    capacity, loss = draft.between(3.0, 15.0, 1), draft.between(0.05, 0.6)
    outdoor = draft.series(-5.0, 15.0)
    start = draft.between(19.0, 22.0, 1)
    temperatures = [start]
    for kw, outside in zip(heat_kw, outdoor, strict=True):
        change = (kw - loss * (temperatures[-1] - outside)) * STEP_HOURS / capacity
        temperatures.append(temperatures[-1] + change)
    low, high = _range_around(draft, temperatures, 2.0, best_steps, side)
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
    side = draft.side()
    on = _runs(draft, minimum, side)
    tank, start = _tank(draft, [kw * cop * step for step in on], _best_steps(on, side), side)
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
    side = draft.side()
    on = [False] * draft.steps if idle else _runs(draft, minimum, side)
    # A demand that is out of reach takes the most heat in every step.
    too_much = not has_building and side < 0
    if too_much:
        on = [True] * draft.steps
    best_steps = _best_steps(on, side) if has_building else 0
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
        if side < 0:
            most = max(stages, key=lambda stage: stage.elec_kw * stage.cop).elec_kw
            drawn = [
                most if too_much or t < best_steps else kw for t, kw in enumerate(drawn)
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
    if too_much:
        inputs["heat_needed_kwh"] = _ceil(sum(heat_kw) * STEP_HOURS * draft.between(1.0, 2.0))
    if has_building:
        config["building_thermal"], temperatures = _building(draft, heat_kw, best_steps, side)
        inputs |= temperatures
    power = [-kw for kw in drawn]
    draft.add("space_heating_hps", "heat_pump", config, "space_heating_hp", power)
    draft.inputs["space_heating_inputs"] = {"heat_pump": inputs}


def _water_when_needed(
    draft: _Draft, config: dict[str, Any], start: float, side: int
) -> tuple[dict[str, float], list[bool]]:
    """Return a tank and the steps that heat it, which are the fewest and latest possible."""
    litres, cooling = draft.rng.choice((80.0, 150.0, 300.0)), draft.between(0.1, 3.0, 1)
    low = round(start - side * draft.between(1.0, 5.0, 1), 1)
    rise = config["elec_power_kw"] * config["cop_dhw"] * STEP_HOURS / (litres * KWH_PER_LITRE_K)
    temperatures, for_water = [start], []
    for _ in range(draft.steps):
        temperature = temperatures[-1] - cooling * STEP_HOURS
        for_water.append(temperature < low - 1e-6)
        temperatures.append(temperature + rise * for_water[-1])
    # Too warm is anywhere above the highest temperature after some cooling.
    returned = temperatures[1:] if side > 0 else temperatures
    settings = {
        "volume_liters": litres,
        "cooling_rate_k_per_hour": cooling,
        "min_temp_c": low,
        "setpoint_c": _ceil(max(*returned, low) + 0.01, 2),
    }
    return settings, for_water


def _combi_modes(water: Sequence[float], space: Sequence[float]) -> list[dict[str, Any]]:
    """Return the mode of each step, as extra fields of the setpoints."""
    return [
        {"mode": "dhw" if w else "sh" if s else "off"} for w, s in zip(water, space, strict=True)
    ]


def _add_combi_outside(draft: _Draft, config: dict[str, Any], side: int) -> None:
    """Add a unit that heats water only when it must, and otherwise the house or nothing.

    Too cold, it always runs, so its minimum run is met. Too warm, it heats no
    house, and a minimum run would be too much for the tank.
    """
    kw = config["elec_power_kw"]
    start = draft.between(42.0, 60.0, 1)
    tank, for_water = _water_when_needed(draft, config, start, side)
    if side > 0:
        config["min_run_steps"] = 0
    water = [kw * step for step in for_water]
    space = [kw * (side < 0 and not step) for step in for_water]
    space_heat = [used * config["cop_sh"] for used in space]
    inputs: dict[str, Any] = {"current_temp_c": start, "heat_needed_kwh": 0.0}
    if draft.chance(0.5):
        config["building_thermal"], temperatures = _building(draft, space_heat, draft.steps, side)
        inputs |= temperatures
    elif side < 0:
        most = sum(space_heat) * STEP_HOURS
        inputs["heat_needed_kwh"] = _ceil((most + 0.1) * draft.between(1.0, 2.0))
    draft.internals["combi", "hot_water_kw"] = water
    draft.internals["combi", "space_heating_kw"] = space
    power = [-w - s for w, s in zip(water, space, strict=True)]
    modes = _combi_modes(water, space)
    draft.add("combi_heat_pumps", "combi", config | tank, "combi_heat_pump", power, modes)
    draft.inputs["combi_hp_inputs"] = {"combi": inputs}


def _add_combi(draft: _Draft) -> None:
    kw = draft.between(0.8, 3.0, 1)
    config: dict[str, Any] = {
        "elec_power_kw": kw,
        "cop_dhw": draft.between(2.0, 3.0, 1),
        "cop_sh": draft.between(3.0, 5.0, 1),
        "min_run_steps": draft.rng.choice((0, 2, 4)),
    }
    side = draft.side()
    if side:
        _add_combi_outside(draft, config, side)
        return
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
    modes = _combi_modes(water, space)
    draft.add("combi_heat_pumps", "combi", config | tank, "combi_heat_pump", power, modes)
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
    chosen = generate(int(sys.argv[1]), outside="outside" in sys.argv)
    if "much" in sys.argv:
        chosen = ask_too_much(chosen)
    elif "crowded" in sys.argv:
        chosen = crowd(chosen)
    elif "overloaded" in sys.argv:
        chosen = overload(chosen)
    print("\n".join(describe(chosen)))
