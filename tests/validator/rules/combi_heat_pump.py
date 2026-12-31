"""Rules for combined heat pumps: CHP-01 to CHP-04.

The schedule publishes the total power and the mode. The part of it that heats water
and the part that heats the house are the unpublished values ``hot_water_kw``
and ``space_heating_kw``, both electrical power per step. CHP-01 ties them to
the published power, so the other rules cannot pass on values that have nothing
to do with the schedule. CHP-04 ties the published mode to them.

The indoor temperature is checked by BTM-01 and BTM-02.
"""

from collections.abc import Iterator

from mimirheim.config.schema import CombiHeatPumpConfig
from mimirheim.core.bundle import CombiHeatPumpInputs
from tests.validator.engine import STEP_HOURS, TOLERANCE, Case, Finding, rule
from tests.validator.thermal import (
    off_or_rated,
    possible_power,
    room_is_warm,
    short_runs,
    steps_that_water_needs,
    tank_findings,
    tank_is_full,
    without_short_runs,
)


def _heat_pumps(case: Case) -> Iterator[tuple[str, CombiHeatPumpConfig, CombiHeatPumpInputs]]:
    for name, config in case.config.combi_heat_pumps.items():
        if name in case.bundle.combi_hp_inputs:
            yield name, config, case.bundle.combi_hp_inputs[name]


def _total_kw(case: Case, name: str) -> list[float]:
    """Return the power for both uses together in each step."""
    water, space = case.internal(name, "hot_water_kw"), case.internal(name, "space_heating_kw")
    return [w + s for w, s in zip(water, space, strict=True)]


@rule("CHP-01")
def one_use_at_a_time(case: Case) -> Iterator[Finding]:
    """In each step the unit is off, or runs at rated power for one of its uses."""
    for name, config, _ in _heat_pumps(case):
        water = case.internal(name, "hot_water_kw")
        space = case.internal(name, "space_heating_kw")
        for t, setpoint in case.setpoints(name):
            if water[t] > TOLERANCE and space[t] > TOLERANCE:
                yield Finding(
                    f"uses {water[t]:.4f} kW for hot water and {space[t]:.4f} kW for space "
                    "heating at once",
                    t,
                    name,
                )
            elif abs(water[t] + space[t] + setpoint.kw) > TOLERANCE:
                yield Finding(
                    f"publishes {-setpoint.kw:.4f} kW, but uses {water[t] + space[t]:.4f} kW", t, name
                )
        yield from off_or_rated(name, water, config.elec_power_kw)
        yield from off_or_rated(name, space, config.elec_power_kw)


@rule("CHP-02")
def tank_and_heat_demand_are_met(case: Case) -> Iterator[Finding]:
    """The tank stays in its range, and the house gets its ``heat_needed_kwh``.

    A demand of zero means that no space heating is needed
    (``CombiHeatPumpInputs``), so then there is none. With a building model the
    demand is ignored.

    A demand can be more than the unit can give within the horizon, or than fits
    on the connection beside the other devices. Hot water comes first, and all
    other steps in which the unit can run then heat the house.
    """
    for name, config, inputs in _heat_pumps(case):
        water = case.internal(name, "hot_water_kw")
        possible = possible_power(case, _total_kw(case, name), config.elec_power_kw)
        yield from tank_findings(
            config,
            name,
            inputs.current_temp_c,
            [kw * config.cop_dhw for kw in water],
            [kw * config.cop_dhw for kw in possible],
        )
        if config.building_thermal is not None:
            continue
        space = case.internal(name, "space_heating_kw")
        if inputs.heat_needed_kwh == 0:
            for t, kw in enumerate(space):
                if kw > TOLERANCE:
                    yield Finding(f"heats the house at {kw:.4f} kW without heat demand", t, name)
            continue
        heat = sum(space) * config.cop_sh * STEP_HOURS
        steps = len(space)
        free_steps = steps - steps_that_water_needs(config, inputs.current_temp_c, steps)
        required = inputs.heat_needed_kwh
        # Without room on the connection, or in a run that would be too short, the
        # unit cannot run, so the heat of those steps is not asked for either.
        runs = without_short_runs(
            [kw * (kw >= config.elec_power_kw - TOLERANCE) for kw in possible], config.min_run_steps
        )
        blocked = sum(kw <= TOLERANCE for kw in runs)
        fits = (free_steps - blocked) * config.elec_power_kw * config.cop_sh * STEP_HOURS
        required = min(required, max(0.0, fits))
        if heat < required - TOLERANCE:
            yield Finding(
                f"gives {heat:.4f} kWh of heat, but needs {required:.4f} kWh", device=name
            )


def _house_is_served(
    config: CombiHeatPumpConfig, inputs: CombiHeatPumpInputs, space_kw: list[float]
) -> list[bool]:
    """Return per step whether the house has no use for heat in it.

    With a building model that is when the heat would make the room too warm.
    Otherwise it is when the steps before it gave all of ``heat_needed_kwh``.
    """
    heat = [kw * config.cop_sh for kw in space_kw]
    if config.building_thermal is not None:
        assert inputs.current_indoor_temp_c is not None
        assert inputs.outdoor_temp_forecast_c is not None
        return room_is_warm(
            config.building_thermal,
            inputs.current_indoor_temp_c,
            inputs.outdoor_temp_forecast_c,
            heat,
            config.elec_power_kw * config.cop_sh,
        )
    return [
        sum(heat[:t]) * STEP_HOURS >= inputs.heat_needed_kwh - TOLERANCE for t in range(len(heat))
    ]


@rule("CHP-03")
def combi_runs_for_its_minimum(case: Case) -> Iterator[Finding]:
    """A unit that starts keeps running for ``min_run_steps``, or until nothing needs its heat.

    The minimum protects the compressor, so a change of use does not end a run
    (``mimirheim/docs/adr/0007-thermal-device-models.md``). A run may end early
    only when the tank is full and the house has no use for heat either.
    """
    for name, config, inputs in _heat_pumps(case):
        power = [-setpoint.kw for _, setpoint in case.setpoints(name)]
        water = [kw * config.cop_dhw for kw in case.internal(name, "hot_water_kw")]
        full = tank_is_full(
            config, inputs.current_temp_c, water, config.elec_power_kw * config.cop_dhw
        )
        served = _house_is_served(config, inputs, list(case.internal(name, "space_heating_kw")))
        no_room = [f and s for f, s in zip(full, served, strict=True)]
        yield from short_runs(name, power, config.min_run_steps, no_room)


@rule("CHP-04")
def mode_says_what_the_unit_does(case: Case) -> Iterator[Finding]:
    """``mode`` is ``dhw``, ``sh`` or ``off``, as the unit is used. Other devices have none.

    A step with both uses at once has no right mode. CHP-01 reports it.
    """
    names = {name for name, _, _ in _heat_pumps(case)}
    for name in sorted(names):
        water = case.internal(name, "hot_water_kw")
        space = case.internal(name, "space_heating_kw")
        for t, setpoint in case.setpoints(name):
            uses = {"dhw": water[t] > TOLERANCE, "sh": space[t] > TOLERANCE}
            expected = [mode for mode, used in uses.items() if used] or ["off"]
            if setpoint.mode not in expected:
                yield Finding(
                    f"publishes mode {setpoint.mode}, but the plan is {expected[0]}", t, name
                )
    for t, step in enumerate(case.result.schedule):
        for name, setpoint in step.devices.items():
            if name not in names and setpoint.mode is not None:
                yield Finding(f"publishes mode {setpoint.mode}, but has no modes", t, name)
