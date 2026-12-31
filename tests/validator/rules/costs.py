"""The accounting rules: the three costs that a solve reports, and when they allow idling.

**ACC-01** checks the three costs of the plan, and **ACC-03** the cost of idling.

``recomputed_costs`` works them out again from the inputs and the schedule and
can be used on its own. The meaning of each value is taken from README.md
(``min_dispatch_gain_eur``) and from the field descriptions of ``SolveResult``.

**Optimised cost** is the grid cash flow of the solved schedule: import at the
import price minus export at the export price. Every device counts, through the
grid power that it causes. Wear, price confidence and stored energy do not.

**Naive cost** is the grid cash flow of the same horizon without optimisation. It
gives the same service as the plan, but nothing waits for a better price:

- The base load, minus what the panels can deliver. That is the forecast,
  clipped to the peak or the highest stage. Panels on a hybrid inverter are
  clipped to its PV limit and lose the inverter's conversion losses.
- Storage is idle: batteries, hybrid batteries, and EVs that can discharge.
- A plugged-in EV that can only charge takes the energy that the plan gives
  its battery, at full power, or at the derated limit when lower. It starts in
  the first step that begins at or after ``window_earliest``.
- A deferrable load that this solve placed starts at the first step that begins
  inside its window.
  One that is running or has a committed start runs as planned.
- A heat pump or boiler uses the electricity that the plan uses for it, from
  step 0 on, at the most that it can draw: its rated power or its top stage.
- Grid limits do not apply, and a surplus is exported also at a negative price.

**Stored-energy credit** is the value of the change in stored energy between
the start and the end of the horizon: the energy at the cells, times the
average discharge efficiency, times the average import price. The solver weighs
the value by the confidence of the prices, the credit does not. It covers
batteries, hybrid inverters and plugged-in EVs that can discharge. A tank or a
building that ends warmer gets no credit, because the baseline buys the same
electricity for heat.

Average discharge efficiency is weighted by power. An efficiency curve counts as
segments: each point has the power between the point before it and itself. For a
hybrid inverter it is battery times inverter efficiency.

**The gain** that ``min_dispatch_gain_eur`` is compared with is the grid cost of
the idle schedule minus optimised cost plus credit. **ACC-02** checks that an idle
schedule replaced a plan with a gain below the threshold. Under ``balanced`` that
plan also imports no less than the idle schedule. A kWh that it takes out of the
cells counts as a kWh of import, and a kWh that it adds as a kWh less, both without
losses. ``minimize_consumption`` is never idled. The other way round, a plan with a small gain that is carried out
needs a reason; ``tests/generated`` checks that.

**An idle schedule** keeps these three values of the solve that it replaces. They
say why the solve was not carried out, and are not the costs of the idle schedule.
They can only be checked with the solved result in ``Case.solved``.

**Idle cost** is the grid cash flow of the idle schedule, also when the plan is
carried out. In that schedule storage is at rest, a hybrid inverter delivers what
its panels give, and every other device does what the plan says. There is no idle
cost when idling was not an option. The rule knows two such reasons: no threshold,
and ``minimize_consumption``. ``tests/generated`` checks the others.

The maintainer decided on these definitions in tickets 07, 48 and 95. Whether heat in
a tank should get a credit is still a question, in ticket 16. Change this text
and the rule together with the answer.
"""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta

from mimirheim.config.schema import (
    EfficiencyBreakpoint,
    EfficiencySegment,
    EvConfig,
    MimirheimConfig,
)
from mimirheim.core.bundle import EvInputs, ScheduleStep, SolveBundle, SolveResult
from tests.validator.engine import STEP_HOURS, Case, Finding, rule
from tests.validator.storage import cell_power_range_kw, derated_limit_kw, max_power_kw

# Allowed deviation in EUR. Both sides are computed from the same unrounded
# schedule, so solver tolerances play no part and only float rounding remains.
COST_TOLERANCE_EUR = 1e-6

# Average difference in kW, over the horizon, below which two schedules import the
# same. The solver may miss the balance of a step by 0.0001 kW.
IMPORT_TOLERANCE_KW = 1e-4

_STEP = timedelta(hours=STEP_HOURS)


@dataclass(frozen=True)
class Costs:
    """The three costs of a solve in EUR, as described at the top of this module."""

    naive: float
    optimised: float
    credit: float


def recomputed_costs(case: Case) -> Costs:
    """Work out the costs of a solve from its inputs and its schedule.

    The reported costs are not read. For an idle schedule these are the costs
    of the solve that it replaced.

    Raises:
        LookupError: If the schedule is idle and ``case.solved`` is missing, or
            if a storage device has no state of charge in the last step.
    """
    result = case.result
    if result.dispatch_suppressed:
        if case.solved is None:
            raise LookupError(
                "An idle schedule reports the costs of the solve that it replaced. "
                "Pass that result in Case.solved."
            )
        result = case.solved
    if not result.schedule:
        return Costs(0.0, 0.0, 0.0)
    return Costs(
        naive=_naive_cost_eur(case.config, case.bundle, result),
        optimised=grid_cost_eur(case.bundle, result.schedule),
        credit=_stored_energy_credit_eur(case.config, case.bundle, result),
    )


def grid_cost_eur(bundle: SolveBundle, schedule: Sequence[ScheduleStep]) -> float:
    """Return what a schedule costs on the grid, in EUR. Works for any schedule, also an idle one."""
    return sum(
        _flow_cost_eur(bundle, step.t, step.grid_import_kw, step.grid_export_kw)
        for step in schedule
    )


def imported_kwh(schedule: Sequence[ScheduleStep]) -> float:
    """Return the energy that a schedule takes from the grid, in kWh."""
    return sum(step.grid_import_kw for step in schedule) * STEP_HOURS


def import_saved_kwh(plan: Sequence[ScheduleStep], idle: Sequence[ScheduleStep]) -> float:
    """Return how much less a plan imports than its idle schedule, in kWh.

    The charge at the end counts too: a kWh less in the cells is a kWh imported.
    """
    ends = [
        (setpoint.soc_kwh, idle[-1].devices[name].soc_kwh)
        for name, setpoint in plan[-1].devices.items()
    ]
    stored_kwh = sum(end - rest for end, rest in ends if end is not None and rest is not None)
    return imported_kwh(idle) - imported_kwh(plan) + stored_kwh


def imports_less(plan: Sequence[ScheduleStep], idle: Sequence[ScheduleStep]) -> bool:
    """Return whether a plan imports less than its idle schedule, stored energy included."""
    return import_saved_kwh(plan, idle) > IMPORT_TOLERANCE_KW * STEP_HOURS * len(plan)


@rule("ACC-01")
def costs_match(case: Case) -> Iterator[Finding]:
    """The reported costs equal the recomputed ones."""
    try:
        costs = recomputed_costs(case)
    except LookupError as error:
        yield Finding(f"the costs cannot be recomputed: {error.args[0]}")
        return
    for field, expected in (
        ("naive_cost_eur", costs.naive),
        ("optimised_cost_eur", costs.optimised),
        ("soc_credit_eur", costs.credit),
    ):
        reported = getattr(case.result, field)
        # Written so that a value that is not a number is reported as well.
        if not abs(reported - expected) <= COST_TOLERANCE_EUR:
            yield Finding(f"{field} is {reported:.6f} EUR, but should be {expected:.6f} EUR")


@rule("ACC-02")
def idle_only_below_the_threshold(case: Case) -> Iterator[Finding]:
    """An idle schedule replaces only a plan that gains less than the threshold over it.

    Under ``balanced`` that plan also imports no less, with the energy that it takes
    out of storage counted as import. ``minimize_consumption`` is never idled.

    Without a threshold nothing is checked: tests also idle such households.
    """
    threshold = case.config.objectives.min_dispatch_gain_eur
    if (
        not case.result.dispatch_suppressed
        or threshold <= 0.0
        or case.solved is None  # ACC-01 reports this.
    ):
        return
    if case.bundle.strategy == "minimize_consumption":
        yield Finding("a plan of minimize_consumption is never idled, but it was")
        return
    if case.bundle.strategy == "balanced" and imports_less(
        case.solved.schedule, case.result.schedule
    ):
        less_kwh = import_saved_kwh(case.solved.schedule, case.result.schedule)
        yield Finding(
            f"the plan imports {less_kwh:.6f} kWh less than idling, stored energy included, "
            "but it was idled"
        )
    costs = recomputed_costs(case)
    gain = grid_cost_eur(case.bundle, case.result.schedule) - costs.optimised + costs.credit
    if not gain < threshold + COST_TOLERANCE_EUR:
        yield Finding(
            f"the plan is {gain:.6f} EUR better than idling, and the threshold is "
            f"{threshold:.6f} EUR, but it was idled"
        )


@rule("ACC-03")
def idle_cost_matches(case: Case) -> Iterator[Finding]:
    """The reported cost of idling is that of the idle schedule, worked out from the inputs."""
    result = case.result
    threshold = case.config.objectives.min_dispatch_gain_eur
    may_idle = case.bundle.strategy != "minimize_consumption"
    reported = result.idle_cost_eur
    if reported is None:
        # Without a threshold, a test idled this household by hand.
        if result.dispatch_suppressed and threshold > 0.0 and may_idle:
            yield Finding("idle_cost_eur is missing, but the plan was idled")
        return
    if threshold <= 0.0 or not may_idle:
        yield Finding(
            f"idle_cost_eur is {reported:.6f} EUR, but no plan is idled with this strategy "
            "and threshold"
        )
        return
    expected = grid_cost_eur(case.bundle, idle_schedule(case))
    if not abs(reported - expected) <= COST_TOLERANCE_EUR:
        yield Finding(f"idle_cost_eur is {reported:.6f} EUR, but should be {expected:.6f} EUR")


def idle_schedule(case: Case) -> list[ScheduleStep]:
    """Return the schedule with storage at rest, for a plan or for an idle schedule.

    A hybrid inverter delivers what its panels give: the forecast, clipped to 0 and
    its peak, after the loss of the inverter.
    """
    config, bundle = case.config, case.bundle
    charge_kwh = {n: i.soc_kwh for n, i in bundle.battery_inputs.items()}
    charge_kwh |= {n: i.soc_kwh for n, i in bundle.hybrid_inverter_inputs.items()}
    charge_kwh |= {n: i.soc_kwh for n, i in bundle.ev_inputs.items() if i.available}
    storage = [*config.batteries, *config.ev_chargers, *config.hybrid_inverters]
    steps = []
    for step in case.result.schedule:
        devices = dict(step.devices)
        for name in storage:
            power_kw = 0.0
            if name in config.hybrid_inverters:
                hybrid = config.hybrid_inverters[name]
                sun_kw = bundle.hybrid_inverter_inputs[name].pv_forecast_kw[step.t]
                power_kw = min(max(0.0, sun_kw), hybrid.max_pv_kw) * hybrid.inverter_efficiency
            devices[name] = devices[name].model_copy(
                update={"kw": power_kw, "soc_kwh": charge_kwh.get(name)}
            )
        net_kw = sum(d.kw for d in devices.values())
        steps.append(
            step.model_copy(
                update={
                    "devices": devices,
                    "grid_import_kw": max(0.0, -net_kw),
                    "grid_export_kw": max(0.0, net_kw),
                }
            )
        )
    return steps


def _flow_cost_eur(bundle: SolveBundle, t: int, import_kw: float, export_kw: float) -> float:
    """Return the cost of one step of grid power."""
    paid = import_kw * bundle.horizon_prices[t] - export_kw * bundle.horizon_export_prices[t]
    return paid * STEP_HOURS


# --- Naive cost ---------------------------------------------------------------


def _naive_cost_eur(config: MimirheimConfig, bundle: SolveBundle, result: SolveResult) -> float:
    steps = range(len(result.schedule))
    # Consumption per step in kW; negative is a surplus.
    net_kw = [bundle.base_load_forecast[t] - _deliverable_pv_kw(config, bundle, t) for t in steps]
    for name, ev in config.ev_chargers.items():
        inputs = bundle.ev_inputs.get(name)
        if inputs is None or not inputs.available or ev.discharge_segments:
            continue
        wanted_kwh = _final_kwh(result, name) - inputs.soc_kwh
        opens = _first_step_from(bundle, inputs.window_earliest)
        for t, kw in enumerate(_immediate_charging_kw(ev, inputs, wanted_kwh, len(steps) - opens)):
            net_kw[opens + t] += kw
    for name, most_kw in _heating_power_kw(config).items():
        left_kwh = sum(max(0.0, -s.devices[name].kw) for s in result.schedule) * STEP_HOURS
        for t in steps:
            used_kwh = min(left_kwh, most_kw * STEP_HOURS)
            net_kw[t] += used_kwh / STEP_HOURS
            left_kwh -= used_kwh
    for name in config.deferrable_loads:
        for t, kw in enumerate(_naive_run_kw(config, bundle, result, name)):
            net_kw[t] += kw
    return sum(_flow_cost_eur(bundle, t, max(0.0, net_kw[t]), max(0.0, -net_kw[t])) for t in steps)


def _deliverable_pv_kw(config: MimirheimConfig, bundle: SolveBundle, t: int) -> float:
    """Return what all panels can feed into the house in step ``t``."""
    if not config.pv_arrays and not config.hybrid_inverters:
        # There is no limit to clip to, so the bundle is taken as it is.
        return bundle.pv_forecast[t]
    total = 0.0
    for name, pv in config.pv_arrays.items():
        # A bundle with a single array may give only the summed forecast.
        forecast = bundle.pv_forecasts.get(name, bundle.pv_forecast)
        ceiling = min([pv.max_power_kw, *(pv.production_stages or [])[-1:]])
        total += min(max(0.0, forecast[t]), ceiling)
    for name, hybrid in config.hybrid_inverters.items():
        inputs = bundle.hybrid_inverter_inputs[name]
        dc_kw = min(max(0.0, inputs.pv_forecast_kw[t]), hybrid.max_pv_kw)
        total += dc_kw * hybrid.inverter_efficiency
    return total


def _heating_power_kw(config: MimirheimConfig) -> dict[str, float]:
    """Return the most that each heat pump and boiler can draw, in kW."""
    most_kw = {name: boiler.elec_power_kw for name, boiler in config.thermal_boilers.items()}
    most_kw |= {name: combi.elec_power_kw for name, combi in config.combi_heat_pumps.items()}
    for name, pump in config.space_heating_hps.items():
        stages_kw = [stage.elec_kw for stage in pump.stages or []]
        most_kw[name] = max([pump.elec_power_kw or 0.0, *stages_kw])
    return most_kw


def _first_step_from(bundle: SolveBundle, moment: datetime | None) -> int:
    """Return the first step that begins at or after a moment, at least 0.

    A window that opens during a step allows a start from the next step on.
    """
    if moment is None:
        return 0
    # Floor division of the negated time rounds up.
    return max(0, -((bundle.solve_time_utc - moment) // _STEP))


def _immediate_charging_kw(
    ev: EvConfig, inputs: EvInputs, wanted_kwh: float, steps: int
) -> Iterator[float]:
    """Yield the power per step of a car that charges as fast as it can.

    It stops when its battery has taken ``wanted_kwh``, so the last step is
    partial. Below full power the most efficient segments are used first.
    """
    full_kw = max_power_kw(ev.charge_segments, None)
    soc_kwh = inputs.soc_kwh
    for _ in range(steps):
        kw = full_kw
        if ev.reduce_charge_above_soc_kwh is not None and ev.reduce_charge_min_kw is not None:
            kw = derated_limit_kw(
                soc_kwh,
                full_kw=full_kw,
                from_kwh=ev.reduce_charge_above_soc_kwh,
                reduced_kw=ev.reduce_charge_min_kw,
                at_kwh=ev.capacity_kwh,
            )
        _, cell_kw = cell_power_range_kw(kw, ev.charge_segments, None, charging=True)
        stored_kwh = cell_kw * STEP_HOURS
        if wanted_kwh <= 0.0 or stored_kwh <= 0.0:
            return
        share = min(1.0, wanted_kwh / stored_kwh)
        yield kw * share
        wanted_kwh -= stored_kwh * share
        soc_kwh += stored_kwh * share


def _naive_run_kw(
    config: MimirheimConfig, bundle: SolveBundle, result: SolveResult, name: str
) -> list[float]:
    """Return the power per step of a deferrable load that is not optimised."""
    planned = [max(0.0, -s.devices[name].kw) if name in s.devices else 0.0 for s in result.schedule]
    profile = config.deferrable_loads[name].power_profile
    window = bundle.deferrable_windows.get(name)
    start = bundle.deferrable_start_times.get(name)
    fixed = start is not None and start + _STEP * len(profile) > bundle.solve_time_utc
    if window is None or fixed or not any(planned):
        return planned
    first = _first_step_from(bundle, window.earliest)
    return ([0.0] * first + profile + [0.0] * len(planned))[: len(planned)]


# --- Stored-energy credit -----------------------------------------------------


def _stored_energy_credit_eur(
    config: MimirheimConfig, bundle: SolveBundle, result: SolveResult
) -> float:
    # Per device: the charge at the start, and what a stored kWh gives the house.
    storage: dict[str, tuple[float, float]] = {}
    for name, bat in config.batteries.items():
        storage[name] = (
            bundle.battery_inputs[name].soc_kwh,
            _mean_efficiency(bat.discharge_segments, bat.discharge_efficiency_curve),
        )
    for name, ev in config.ev_chargers.items():
        if bundle.ev_inputs[name].available and ev.discharge_segments:
            efficiency = _mean_efficiency(ev.discharge_segments, None)
            storage[name] = (bundle.ev_inputs[name].soc_kwh, efficiency)
    for name, hybrid in config.hybrid_inverters.items():
        efficiency = hybrid.battery_discharge_efficiency * hybrid.inverter_efficiency
        storage[name] = (bundle.hybrid_inverter_inputs[name].soc_kwh, efficiency)

    prices = bundle.horizon_prices[: len(result.schedule)]
    gained_kwh = sum(
        (_final_kwh(result, name) - start_kwh) * efficiency
        for name, (start_kwh, efficiency) in storage.items()
    )
    return gained_kwh * sum(prices) / len(prices)


def _mean_efficiency(
    segments: Sequence[EfficiencySegment] | None, curve: Sequence[EfficiencyBreakpoint] | None
) -> float:
    if segments:
        total_kw = sum(s.power_max_kw for s in segments)
        return sum(s.efficiency * s.power_max_kw for s in segments) / total_kw
    if curve:
        widths_kw = [b.power_kw - a.power_kw for a, b in zip(curve, curve[1:], strict=False)]
        weighted = sum(p.efficiency * kw for p, kw in zip(curve[1:], widths_kw, strict=True))
        return weighted / curve[-1].power_kw
    return 1.0


def _final_kwh(result: SolveResult, name: str) -> float:
    """Return the state of charge of a device at the end of the horizon."""
    setpoint = result.schedule[-1].devices.get(name)
    if setpoint is None or setpoint.soc_kwh is None:
        raise LookupError(f"{name} has no state of charge in the last step.")
    return setpoint.soc_kwh
