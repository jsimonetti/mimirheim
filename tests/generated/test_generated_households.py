"""Solves generated households and checks the schedules.

``households.py`` explains what makes a household valid, ``known_faults.py``
lists the faults that are not fixed yet, and the rules are in
``tests/validator``. The relation checks compare two solves with each other.

A failure names the seed. To repeat it, or to run many more households than the
fixed set, for instance after a change to the solver model::

    uv run pytest tests/generated --seeds 17
    uv run pytest tests/generated --seeds 1000:3000

The second takes several minutes, because now and then a household needs up to
half a minute. Each seed gives five households: a normal one, one whose
devices start outside their range, one that is asked for too much, one with
appliances that often do not fit, and one with loads or panels above a limit. Split the range over several terminals to use more cores. On a
busy machine BAT-08 can fail because the solver ran out of time; the log then
says "did not prove its limit within the budget".
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import replace

import pytest

from mimirheim.core.bundle import SolveBundle, SolveResult
from mimirheim.core.post_process import apply_gain_threshold
from tests.generated.households import (
    STRATEGIES,
    Household,
    ask_too_much,
    crowd,
    generate,
    overload,
)
from tests.generated.known_faults import (
    KNOWN_FAULTS,
    KnownFault,
    excused_rules,
)
from tests.generated.variants import (
    NAME,
    Variant,
    plain,
    with_battery,
    with_separate_and_with_hybrid,
)
from tests.validator import Case, Violation, validate
from tests.validator.rules.balance import DEVICE_SECTIONS
from tests.validator.rules.costs import (
    grid_cost_eur,
    idle_schedule,
    imports_less,
    recomputed_costs,
)
from tests.validator.engine import STEP_HOURS
from tests.validator.thermal import steps_that_water_needs
from tests.validator_support import arbitrated, idle_version, solve

# The full tier has little time left, so the fixed set is small and leaves out
# the households that took the solver more than 0.2 s. Their schedules are valid
# too; ``--seeds`` includes them.
_SLOW = {3, 4, 5, 7, 12, 13, 31, 38, 43, 44, 48, 52, 58}
# Seed 216 has a hybrid inverter with a forecast below zero, which few households have.
SEEDS = [seed for seed in range(60) if seed not in _SLOW] + [216]
# With the default settings of HiGHS, the plans of these households were too expensive,
# not the fastest recovery, or missing (ADR 0001, "Wrong answers with the defaults").
# They are for the relations, a state outside its range, and too much load or sun.
WRONG_PLAN_SEEDS = [2419]
WRONG_RECOVERY_SEEDS = [2461, 3779]
NO_PLAN_SEEDS = [2366, 3268]
RELATION_SEEDS = SEEDS[:8] + WRONG_PLAN_SEEDS
# An older solver first stopped at a plan that is 1 percent too expensive for this
# household, with a battery and panels.
GAP_SEEDS = [1994]
# With a battery and panels, this household had no schedule under minimize_consumption:
# an older solver broke a bound by the whole margin on the lowest import.
MARGIN_SEEDS = [90165]
# An older solver called a plan optimal that was 1.7 percent too expensive for this
# household with a hybrid inverter.
WRONG_PROOF_SEEDS = [201846]
# Plans that gain less than 0.10 EUR over their idle schedule, but not over the naive
# baseline: the first gains clearly less than nothing, the others only move heat.
# The last three are balanced and gain nothing. The plan of 1250 only empties a battery,
# so it is idled. Those of 1242, which stores sun, and 1719, which uses more sun than
# idling and also empties a battery, are carried out.
GAIN_SEEDS = [154, 474, 523, 1250, 1242, 1719]
# Households that are asked for more than they can give. Together they miss every kind
# of limit that may be missed, and every one of them is solved quickly.
DEMANDING_SEEDS = [8, 13, 16, 31, 33, 49, 52, 62, 96, 97, 118, 119, 120, 171, 178, 218, 245, 290]
DEMANDING_SEEDS += [26, 302, 310, 570]
# A car that cannot have its charge leaves 0.11 Wh short of what the validator finds
# possible. The solver may miss the limit of a room by 1e-5 degrees more than it has to,
# and this room holds 12.7 kWh per degree.
ROUNDING_SEEDS = [400449]
# The solver gave 4e-8 for a start of an appliance that it left out (DL-09).
NO_START_SEEDS = [76327]
DEMANDING_SEEDS += ROUNDING_SEEDS
# The full charge of these households was not planned, or left them without a schedule,
# because of a difference in the last digits (ADR 0011, "The margin for rounding").
FULL_CHARGE_SEEDS = [700273]
DEMANDING_SEEDS += FULL_CHARGE_SEEDS
# The tank of these combined heat pumps cools faster than it is heated. It needs every step,
# and the log once promised the house 2.6 kWh.
FAST_COOLING_SEEDS = [3845, 5405]
DEMANDING_SEEDS += FAST_COOLING_SEEDS
# Households with appliances that ask for much of the connection.
CROWDED_SEEDS = [0, 1, 2, 6, 11, 15, 16, 17, 21, 22, 24, 25, 26, 27, 29, 34]
CROWDED_SEEDS += ROUNDING_SEEDS + FULL_CHARGE_SEEDS + [620986]
# Panels that cannot be limited, above the export limit. These once had no schedule.
PANEL_SEEDS = [1341, 700153]
DEMANDING_SEEDS += PANEL_SEEDS
# Households whose loads or panels are above a limit.
OVERLOADED_SEEDS = list(range(16)) + NO_PLAN_SEEDS + NO_START_SEEDS
# HiGHS claimed a proof that this household, which may not import, has no schedule. A row
# for its cold tank left no room for rounding (ADR 0001, "Rows without room").
OVERLOADED_SEEDS += [20541]
# A warmer tank would cost these households something that goes first: power above a limit,
# the window of an appliance or, in 10711, the heat of a room. Rule TB-02 once refused that.
OVERLOADED_SEEDS += [7201, 10615, 10711, 40133]
# Households whose devices start outside their range. Together they have every kind
# of state outside its range, and every one of them is solved quickly.
OUTSIDE_SEEDS = [1, 4, 5, 6, 9, 11, 19, 20, 29, 30, 61, 62, 64, 66, 72]
# Several divisions of the power above a limit have the same total, and not each of them
# keeps the tank warm (ADR 0013, "Power that cannot change above a limit").
OVERLOADED_SEEDS += [7450, 21438, 63129, 73057, 100954]
OUTSIDE_SEEDS += WRONG_RECOVERY_SEEDS

# The solver stops within 0.5 percent of the best objective (``mip_rel_gap``).
_GAP = 0.005
# For objectives near zero, in EUR/h and kW. The solver keeps to its constraints
# to about 1e-6 each.
_ROUNDING = 1e-3


def pytest_generate_tests(metafunc: pytest.Metafunc) -> None:
    """Run the fixed seeds, or those of ``--seeds``."""
    for name, fixed in (
        ("seed", SEEDS),
        ("relation_seed", RELATION_SEEDS),
        ("outside_seed", OUTSIDE_SEEDS),
        ("demanding_seed", DEMANDING_SEEDS),
        ("crowded_seed", CROWDED_SEEDS),
        ("overloaded_seed", OVERLOADED_SEEDS),
    ):
        if name in metafunc.fixturenames:
            chosen = metafunc.config.getoption("seeds")
            seeds = list(fixed if chosen is None else chosen)
            if metafunc.function is test_a_battery_with_panels_equals_a_hybrid_inverter:
                extra = GAP_SEEDS + MARGIN_SEEDS + WRONG_PROOF_SEEDS
                seeds += [seed for seed in extra if seed not in seeds]
            if metafunc.function is test_a_plan_with_a_small_gain_is_carried_out_only_for_a_reason:
                seeds += [seed for seed in GAIN_SEEDS if seed not in seeds]
            metafunc.parametrize(name, seeds, ids=lambda seed: f"seed-{seed}")


def _report(seed: int, problems: list[str], kind: str = "") -> str:
    """Return a failure message that says how to reproduce it."""
    return "\n".join(
        [
            f"household {seed}: {len(problems)} problems. "
            f"Repeat with: uv run pytest tests/generated --seeds {seed}",
            f"Show it with: uv run python -m tests.generated.households {seed}{kind}",
            *problems[:10],
        ]
    )


def _outside(household: Household) -> Iterator[str]:
    """Yield what starts outside its range, or needs more heat than there can be."""
    config, bundle = household.config, household.bundle

    def side(kind: str, value: float | None, low: float, high: float) -> Iterator[str]:
        if value is not None and not low <= value <= high:
            yield f"{kind} {'low' if value < low else 'high'}"

    hours = len(bundle.horizon_prices) * STEP_HOURS
    for name, battery in config.batteries.items():
        soc = bundle.battery_inputs[name].soc_kwh
        yield from side("battery", soc, battery.min_soc_kwh, battery.capacity_kwh)
    for name, hybrid in config.hybrid_inverters.items():
        soc = bundle.hybrid_inverter_inputs[name].soc_kwh
        yield from side("hybrid", soc, hybrid.min_soc_kwh, hybrid.capacity_kwh)
    for name, car in config.ev_chargers.items():
        ev = bundle.ev_inputs[name]
        if ev.available:
            yield from side("car", ev.soc_kwh, car.min_soc_kwh, car.capacity_kwh)
    for name, boiler in config.thermal_boilers.items():
        tank_c = bundle.thermal_boiler_inputs[name].current_temp_c
        yield from side("boiler", tank_c, boiler.min_temp_c, boiler.setpoint_c)
    for name, combi in config.combi_heat_pumps.items():
        combi_state = bundle.combi_hp_inputs[name]
        yield from side("combi", combi_state.current_temp_c, combi.min_temp_c, combi.setpoint_c)
        if room := combi.building_thermal:
            room_c = combi_state.current_indoor_temp_c
            yield from side("combi room", room_c, room.comfort_min_c, room.comfort_max_c)
        else:
            steps = len(bundle.horizon_prices)
            free = steps - steps_that_water_needs(combi, combi_state.current_temp_c, steps)
            if combi_state.heat_needed_kwh > free * STEP_HOURS * combi.elec_power_kw * combi.cop_sh:
                yield "combi demand"
    for name, heat_pump in config.space_heating_hps.items():
        state = bundle.space_heating_inputs[name]
        if room := heat_pump.building_thermal:
            room_c = state.current_indoor_temp_c
            yield from side("room", room_c, room.comfort_min_c, room.comfort_max_c)
        else:
            heat_kw = [s.elec_kw * s.cop for s in heat_pump.stages or []]
            heat_kw += [(heat_pump.elec_power_kw or 0.0) * (heat_pump.cop or 0.0)]
            if state.heat_needed_kwh > max(heat_kw) * hours + 1e-9:
                yield "demand"


def test_a_household_that_is_asked_too_much_gets_a_valid_schedule(demanding_seed: int) -> None:
    household = ask_too_much(generate(demanding_seed))
    excused = excused_rules(household)
    problems = [v for v in _violations(household) if v.rule not in excused]
    assert not problems, _report(demanding_seed, list(map(str, problems)), " too much")


def test_a_household_with_too_many_appliances_gets_a_valid_schedule(crowded_seed: int) -> None:
    problems = _violations(crowd(generate(crowded_seed)))
    assert not problems, _report(crowded_seed, list(map(str, problems)), " crowded")


def test_a_household_with_too_much_load_or_sun_gets_a_valid_schedule(overloaded_seed: int) -> None:
    problems = _violations(overload(generate(overloaded_seed)))
    assert not problems, _report(overloaded_seed, list(map(str, problems)), " overloaded")


def test_a_limit_that_can_be_kept_beside_a_lost_one_is_kept_exactly(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The room of household 469 cannot be kept, but its car can have its charge.

    Within the usual gap of the solver, the car would leave 0.01 kWh short.
    """
    household = ask_too_much(generate(469))
    solve(household.config, household.bundle)
    [warning] = [r.getMessage() for r in caplog.records if "cannot be kept" in r.getMessage()]
    assert warning.startswith("combi: a room temperature")


def test_every_limit_that_may_be_missed_is_missed(caplog: pytest.LogCaptureFixture) -> None:
    for seed in DEMANDING_SEEDS:
        household = ask_too_much(generate(seed))
        solve(household.config, household.bundle)
    warnings = [r.getMessage() for r in caplog.records if "cannot be kept" in r.getMessage()]
    for device, limit in (
        ("car", "a charge of"),
        ("heat_pump", "the heat demand"),
        ("heat_pump", "a room temperature of at least"),
        ("heat_pump", "a room temperature of at most"),
        ("combi", "the heat demand"),
        ("combi", "a room temperature of at least"),
        ("combi", "a tank temperature of at least"),
        ("boiler", "a tank temperature of at least"),
    ):
        assert any(w.startswith(device) and limit in w for w in warnings), (device, limit)


def test_appliances_start_late_and_are_left_out(caplog: pytest.LogCaptureFixture) -> None:
    for seed in CROWDED_SEEDS:
        household = crowd(generate(seed))
        solve(household.config, household.bundle)
    warnings = [r.getMessage() for r in caplog.records if "extra_" in r.getMessage()]
    for outcome in ("minutes later than the window allows", "leaves it out"):
        assert sum(outcome in w for w in warnings) >= 2, outcome


def _violations(household: Household) -> list[Violation]:
    """Solve a household and return what its schedule and its idle schedule break."""
    solved = solve(household.config, household.bundle)
    if not solved.result.schedule:
        # The rules that read unpublished values cannot run without a schedule.
        return [Violation("BAL-02", None, None, "the solver finds no schedule")]
    return validate(arbitrated(solved)) + validate(arbitrated(idle_version(solved)))


def test_the_same_seed_gives_the_same_household() -> None:
    for seed in SEEDS:
        assert generate(seed) == generate(seed)
    assert generate(1) != generate(2)


def test_every_device_type_and_strategy_occurs() -> None:
    households = [generate(seed) for seed in SEEDS]
    sections = {s for s in DEVICE_SECTIONS for h in households if getattr(h.config, s)}
    assert sections == set(DEVICE_SECTIONS)
    assert {h.bundle.strategy for h in households} == set(STRATEGIES)


def test_the_plan_proves_that_the_household_is_valid() -> None:
    """The plan of the generator obeys the rules, without any solver.

    It reports no costs, and does not carry out a periodic full charge.
    """
    for seed in range(300):
        household = generate(seed)
        excused = {"BAT-08"} | excused_rules(household)
        problems = [v for v in validate(household.plan, skip=("ACC",)) if v.rule not in excused]
        assert not problems, _report(seed, list(map(str, problems)))


def test_the_plan_brings_every_device_back_into_its_range() -> None:
    for seed in range(300):
        household = generate(seed, outside=True)
        problems = [str(v) for v in validate(household.plan, skip=("ACC",)) if v.rule != "BAT-08"]
        assert not problems, _report(seed, problems, " outside")


def test_every_kind_of_state_outside_its_range_occurs() -> None:
    found = {kind for seed in OUTSIDE_SEEDS for kind in _outside(generate(seed, outside=True))}
    kinds = {
        f"{device} {side}"
        for device in ("battery", "hybrid", "car", "boiler", "combi", "combi room", "room")
        for side in ("low", "high")
    }
    assert found == kinds | {"demand", "combi demand"}
    assert not any(kind for seed in range(300) for kind in _outside(generate(seed)))


def test_a_household_outside_its_ranges_gets_a_valid_schedule(outside_seed: int) -> None:
    problems = _violations(generate(outside_seed, outside=True))
    assert not problems, _report(outside_seed, list(map(str, problems)), " outside")


def test_a_valid_household_gets_a_valid_schedule(seed: int) -> None:
    household = generate(seed)
    excused = excused_rules(household)
    problems = [v for v in _violations(household) if v.rule not in excused]
    assert not problems, _report(seed, list(map(str, problems)))


# In EUR. The plans of these households last a few hours, so many gain less.
_GAIN_THRESHOLD = 0.10


def _has_scheduled_work(household: Household) -> bool:
    """Return whether a car has a departure ahead or a deferrable load a window or a run.

    README says that the threshold never applies then.
    """
    bundle = household.bundle
    return bool(bundle.deferrable_windows or bundle.deferrable_start_times) or any(
        car.available
        and car.target_soc_kwh is not None
        and car.window_latest is not None
        and car.window_latest > bundle.solve_time_utc
        for car in bundle.ev_inputs.values()
    )


def test_a_plan_with_a_small_gain_is_carried_out_only_for_a_reason(seed: int) -> None:
    """It is work with a deadline, or its idle schedule would break a rule.

    Under ``balanced`` it is also reason enough that the plan imports less, with the
    energy that it takes out of storage counted as import.
    ACC-02 checks the opposite: that an idled plan had a small gain. The cost of
    idling is reported exactly when there is no such reason, and ACC-03 checks its value.
    """
    household = generate(seed)
    if household.bundle.strategy == "minimize_consumption" or _has_scheduled_work(household):
        pytest.skip("another strategy, or work with a deadline")
    objectives = household.config.objectives.model_copy(
        update={"min_dispatch_gain_eur": _GAIN_THRESHOLD}
    )
    config = household.config.model_copy(update={"objectives": objectives})
    solved = solve(config, household.bundle)
    published = replace(
        solved,
        result=apply_gain_threshold(solved.result, household.bundle, config),
        solved=solved.result,
    )
    excused = excused_rules(household)
    problems = [str(v) for v in validate(published) if v.rule not in excused]
    assert not problems, _report(seed, problems)

    idle = _with_storage_at_rest(solved)
    # A full charge that is due is never idled, also when the battery is full.
    full_charge = any(care.enforced_target_kwh for care in solved.result.battery_care.values())
    may_idle = not full_charge and not validate(idle, skip=("ACC",))
    has_cost = published.result.idle_cost_eur is not None
    assert has_cost == may_idle, _report(
        seed, [f"idling is {'' if may_idle else 'not '}an option, but idle_cost_eur says otherwise"]
    )
    if published.result.dispatch_suppressed or not may_idle:
        return

    costs = recomputed_costs(solved)
    gain = grid_cost_eur(household.bundle, idle.result.schedule) - costs.optimised + costs.credit
    moves = any(
        abs(step.devices[name].kw - at_rest.devices[name].kw) > 1e-4
        for step, at_rest in zip(solved.result.schedule, idle.result.schedule, strict=True)
        for name in step.devices
    )
    wanted = household.bundle.strategy == "balanced" and imports_less(
        solved.result.schedule, idle.result.schedule
    )
    assert gain >= _GAIN_THRESHOLD - 1e-6 or not moves or wanted, _report(
        seed, [f"the plan gains {gain:.4f} EUR over idling and is carried out"]
    )


def _with_storage_at_rest(solved: Case) -> Case:
    """Return the idle schedule of a plan, also when the product code would not idle it."""
    result = solved.result.model_copy(
        update={"schedule": idle_schedule(solved), "dispatch_suppressed": True}
    )
    return replace(solved, result=result, solved=solved.result)


@pytest.mark.parametrize("strategy", STRATEGIES)
def test_an_empty_battery_without_import_has_a_schedule(strategy: str) -> None:
    """An older solver once claimed to prove that this household has none."""
    household = generate(4262)
    bundle = household.bundle.model_copy(update={"strategy": strategy})
    excused = excused_rules(household)
    problems = [
        v for v in _violations(replace(household, bundle=bundle)) if v.rule not in excused
    ]
    assert not problems, _report(4262, list(map(str, problems)))


def test_a_failure_names_the_seed(monkeypatch: pytest.MonkeyPatch) -> None:
    broken = Violation("BAL-01", 0, None, "supply is 1 kW and demand is 2 kW")
    monkeypatch.setitem(globals(), "_violations", lambda household: [broken])
    with pytest.raises(AssertionError, match="--seeds 17\n"):
        test_a_valid_household_gets_a_valid_schedule(17)


@pytest.mark.parametrize("fault", KNOWN_FAULTS, ids=lambda f: f"ticket-{f.ticket}-seed-{f.seed}")
def test_known_fault_is_still_there(fault: KnownFault) -> None:
    """Fails once a fault is gone, so that its entry does not stay behind."""
    household = generate(fault.seed)
    broken = {v.rule for v in _violations(household)}
    assert fault.applies(household) and broken & fault.rules, (
        f"Seed {fault.seed} no longer shows this fault: {fault.what}. If ticket {fault.ticket} "
        "is done, remove the entry from KNOWN_FAULTS. Otherwise see tests/generated/known_faults.py."
    )


# --- Relations between two solves ---------------------------------------------


def _solve(variant: Variant) -> SolveResult:
    return solve(variant.config, variant.bundle).result


def _score(result: SolveResult, bundle: SolveBundle) -> float:
    """Return what the strategy minimises first. Lower is better."""
    if bundle.strategy == "minimize_consumption":
        return sum(step.grid_import_kw for step in result.schedule)
    return result.objective_value


def _proven(*results: SolveResult) -> bool:
    """Return whether the solver proved every optimum, instead of running out of time."""
    return all(r.solve_status == "optimal" and not r.strategy_degraded for r in results)


def _allowed(*scores: float) -> float:
    """Return how far two solves with the same optimum can lie apart."""
    return _GAP * max(map(abs, scores)) + _ROUNDING


def test_a_battery_that_may_stay_idle_never_makes_it_worse(relation_seed: int) -> None:
    household = generate(relation_seed)
    base, (more, charge_kwh) = plain(household), with_battery(household)
    before, after = _solve(base), _solve(more)
    if not before.schedule:
        pytest.skip("no schedule to compare with")
    assert after.schedule, _report(relation_seed, ["no schedule after a battery was added"])
    if not _proven(before, after):
        pytest.skip("the solver ran out of time")

    unused = _score(before, base.bundle)
    if base.bundle.strategy != "minimize_consumption":
        # The objective is in EUR/h and counts the charge that is left at the
        # average import price, after the loss of discharging it, also that of
        # a battery that did nothing. The added battery has one segment.
        prices = base.bundle.horizon_prices
        [segment] = more.config.batteries[NAME].discharge_segments or []
        unused -= charge_kwh * segment.efficiency * sum(prices) / len(prices) * 4
    used = _score(after, more.bundle)
    assert used <= unused + _allowed(used, unused), _report(
        relation_seed, [f"scores {used:.4f} with the battery and {unused:.4f} when it stays idle"]
    )


def test_a_battery_with_panels_equals_a_hybrid_inverter(relation_seed: int) -> None:
    separate, hybrid = with_separate_and_with_hybrid(generate(relation_seed))
    first, second = _solve(separate), _solve(hybrid)
    assert bool(first.schedule) == bool(second.schedule), _report(
        relation_seed, ["only one of the two has a schedule"]
    )
    if not _proven(first, second):
        pytest.skip("no schedule, or the solver ran out of time")
    a, b = _score(first, separate.bundle), _score(second, hybrid.bundle)
    assert abs(a - b) <= _allowed(a, b), _report(
        relation_seed, [f"scores {a:.4f} with a battery and panels, {b:.4f} with a hybrid inverter"]
    )
