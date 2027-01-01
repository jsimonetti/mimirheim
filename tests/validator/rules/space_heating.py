"""Rules for space heating heat pumps, SH, and for the building model, BTM.

The rules and their IDs are those of ``mimirheim/docs/specs/space-heating.md``.
Some rules there are not about a schedule, and have only a test.

The BTM rules cover combined heat pumps too, because the building does not
depend on what heats it.
"""

from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass
from functools import partial
from itertools import pairwise

from mimirheim.config.schema import BuildingThermalConfig, CombiHeatPumpConfig, SpaceHeatingConfig
from mimirheim.core.bundle import CombiHeatPumpInputs, SpaceHeatingInputs
from tests.validator.connection import excess_with
from tests.validator.engine import STEP_HOURS, TOLERANCE, Case, Finding, rule
from tests.validator.thermal import (
    KWH_PER_LITRE_K,
    Excess,
    HeatChoice,
    heat_as_soon_as_it_fits,
    least_room_shortfall,
    lowest_safe_temperatures,
    off_or_rated,
    possible_power,
    room_findings,
    room_is_too_warm,
    room_shortfall,
    short_runs,
    staged_heat_kw,
    starts_outside,
    water_as_late_as_allowed,
    without_short_runs,
)

# Allowed deviation of the shortfall of a room, in K for each step. The solver
# minimises the total, which it proves to about a thousandth.
_SHORTFALL_TOLERANCE_K = 1e-3
# Shortfalls that differ by less are the same. The solver keeps the power of each step to
# about 1e-4 kW, which moves a room by less than this.
_SAME_SHORTFALL_K = 1e-4


def _heat_pumps(
    case: Case,
) -> Iterator[tuple[str, SpaceHeatingConfig, SpaceHeatingInputs, list[float]]]:
    """Yield name, configuration, inputs and drawn power per step of each heat pump."""
    for name, config in case.config.space_heating_hps.items():
        if name in case.bundle.space_heating_inputs:
            power = [-setpoint.kw for _, setpoint in case.setpoints(name)]
            yield name, config, case.bundle.space_heating_inputs[name], power


def _heat_kw(config: SpaceHeatingConfig, power: list[float]) -> list[float]:
    """Return the heat that a heat pump gives in each step."""
    if config.stages is not None:
        return [staged_heat_kw(config.stages, kw) for kw in power]
    assert config.cop is not None
    return [kw * config.cop for kw in power]


def _possible_heat_kw(case: Case, config: SpaceHeatingConfig, power: list[float]) -> list[float]:
    """Return the most heat that a heat pump could give in each step.

    That is not always at the top stage, because a higher stage is less efficient.
    """
    if config.stages is not None:
        most_kw = max(config.stages, key=lambda stage: stage.elec_kw * stage.cop).elec_kw
    else:
        assert config.elec_power_kw is not None
        most_kw = config.elec_power_kw
    return _heat_kw(config, possible_power(case, power, most_kw))


def _possible_space_heat_kw(
    case: Case, name: str, config: CombiHeatPumpConfig, inputs: CombiHeatPumpInputs
) -> list[float]:
    """Return the most heat that a combined heat pump could give the house in each step.

    Hot water comes first: in a step in which the tank would get too cold
    without heat, in that step or a later one, the house gets none.
    """
    water = case.internal(name, "hot_water_kw")
    space = case.internal(name, "space_heating_kw")
    total = [w + s for w, s in zip(water, space, strict=True)]
    possible = []
    temperature = inputs.current_temp_c
    lowest = lowest_safe_temperatures(config, temperature, len(total))
    for t, kw in enumerate(possible_power(case, total, config.elec_power_kw)):
        temperature -= config.cooling_rate_k_per_hour * STEP_HOURS
        water_is_needed = temperature < lowest[t]
        possible.append(0.0 if water_is_needed else kw * config.cop_sh)
        kwh_per_k = config.volume_liters * KWH_PER_LITRE_K
        temperature += water[t] * config.cop_dhw * STEP_HOURS / kwh_per_k
    return possible


def _degree_days(
    case: Case,
) -> Iterator[tuple[str, SpaceHeatingConfig, SpaceHeatingInputs, list[float]]]:
    """Yield the heat pumps without a building model. With one, the demand is ignored."""
    return (found for found in _heat_pumps(case) if found[1].building_thermal is None)


def _out_of_reach(needed_kwh: float, at_best_kw: list[float]) -> bool:
    """Return whether the heat pump cannot meet a demand, even at its best in every step."""
    return needed_kwh > len(at_best_kw) * max(at_best_kw) * STEP_HOURS


@rule("SH-01")
def heat_demand_is_met(case: Case) -> Iterator[Finding]:
    """The heat over the horizon is at least ``heat_needed_kwh``."""
    for name, config, inputs, power in _degree_days(case):
        heat = sum(_heat_kw(config, power)) * STEP_HOURS
        needed = inputs.heat_needed_kwh
        if _out_of_reach(needed, _possible_heat_kw(case, config, power)):
            continue  # SH-05
        if _heat_that_fits(case, config, power) < needed - TOLERANCE:
            continue  # SH-13
        if heat < needed - TOLERANCE:
            yield Finding(f"gives {heat:.4f} kWh of heat, but needs {needed:.4f} kWh", device=name)


def _heat_that_fits(case: Case, config: SpaceHeatingConfig, power: list[float]) -> float:
    """Return heat in kWh that the heat pump can give while the other devices keep their plan.

    That is its best in every step in which the connection has room, without
    the runs that would be too short. A better plan may exist, never a worse one.
    """
    heat = _possible_heat_kw(case, config, power)
    return sum(without_short_runs(heat, config.min_run_steps)) * STEP_HOURS


@rule("SH-13")
def demand_that_does_not_fit_gets_what_fits(case: Case) -> Iterator[Finding]:
    """When the rest of the house is in the way of a demand, the heat is what fits."""
    for name, config, inputs, power in _degree_days(case):
        heat = sum(_heat_kw(config, power)) * STEP_HOURS
        if _out_of_reach(inputs.heat_needed_kwh, _possible_heat_kw(case, config, power)):
            continue  # SH-05
        fits = _heat_that_fits(case, config, power)
        if heat < fits - TOLERANCE and fits < inputs.heat_needed_kwh - TOLERANCE:
            yield Finding(f"gives {heat:.4f} kWh of heat, but {fits:.4f} kWh fits", device=name)


@rule("SH-04")
def heat_pump_is_off_without_demand(case: Case) -> Iterator[Finding]:
    """A demand of zero means that the heat pump stays off (``SpaceHeatingInputs``)."""
    for name, _, inputs, power in _degree_days(case):
        for t, kw in enumerate(power):
            if inputs.heat_needed_kwh == 0 and kw > TOLERANCE:
                yield Finding(f"runs at {kw:.4f} kW without heat demand", t, name)


@rule("SH-05")
def demand_out_of_reach_gets_all_heat(case: Case) -> Iterator[Finding]:
    """When the demand is more than the heat pump can give, it gives all that it can."""
    for name, config, inputs, power in _degree_days(case):
        heat = sum(_heat_kw(config, power)) * STEP_HOURS
        at_best = _possible_heat_kw(case, config, power)
        possible = _heat_that_fits(case, config, power)
        if _out_of_reach(inputs.heat_needed_kwh, at_best) and heat < possible - TOLERANCE:
            yield Finding(f"gives {heat:.4f} kWh of heat, but can give {possible:.4f} kWh", device=name)


@rule("SH-02")
def heat_pump_has_the_power(case: Case) -> Iterator[Finding]:
    """An on/off heat pump is off or at rated power, a staged one off or within its stages.

    The lowest stage above zero is the minimum of the compressor, so between off
    and that stage there is nothing. ``HeatingStage`` lists the stages as "off,
    minimum, half, or full power".
    """
    for name, config, _, power in _heat_pumps(case):
        if config.stages is None:
            assert config.elec_power_kw is not None
            yield from off_or_rated(name, power, config.elec_power_kw)
            continue
        lowest, top = config.stages[1].elec_kw, config.stages[-1].elec_kw
        for t, kw in enumerate(power):
            if abs(kw) > TOLERANCE and not lowest - TOLERANCE <= kw <= top + TOLERANCE:
                yield Finding(
                    f"power of {kw:.4f} kW is neither zero nor from {lowest} to {top} kW", t, name
                )


@rule("SH-03")
def heat_pump_runs_for_its_minimum(case: Case) -> Iterator[Finding]:
    """A heat pump that starts keeps running for ``min_run_steps``."""
    for name, config, _, power in _heat_pumps(case):
        yield from short_runs(name, power, config.min_run_steps)


@dataclass(frozen=True)
class _Room:
    """A room with a building model, whatever heats it. Lists have one value per step.

    Attributes:
        name: Name of the heat pump.
        building: The thermal model.
        start_c: Measured temperature at the start of the horizon.
        outdoor_c: Forecast of the outdoor temperature.
        heat_kw: Heat that the schedule gives the room.
        possible_kw: The most heat that it could get in each step, after water
            that is needed in that step.
        plans: Other ways to divide the steps of the heat pump: the most heat for
            the room in each step, and whether the step is used for water.
        stages: Power and heat of each stage, from off to the top. A heat pump that is
            on or off has two.
        any_power: Whether it can also run between its stages.
        water_kw: The power when it heats water.
        drawn_kw: The power that it draws in the schedule, for water too.
        above: The power above each limit when the heat pump draws more in a step, or
            less. See ``excess_with``.
        minimum_steps: The minimum run.
    """

    name: str
    building: BuildingThermalConfig
    start_c: float | None
    outdoor_c: list[float] | None
    heat_kw: list[float]
    possible_kw: list[float]
    plans: list[tuple[list[float], list[bool]]]
    stages: list[tuple[float, float]]
    any_power: bool
    water_kw: float
    drawn_kw: list[float]
    above: Callable[[int, float], Excess | None]
    minimum_steps: int

    def starts_outside(self) -> bool:
        return self.start_c is not None and starts_outside(self.building, self.start_c)

    def findings(self) -> Iterator[Finding]:
        return room_findings(
            self.building, self.name, self.start_c, self.outdoor_c, self.heat_kw, self.possible_kw
        )

    def shortfalls(self) -> tuple[float, float]:
        """Return how far the room lies outside its band, in K over all steps, and what is possible.

        What is possible comes from a simple plan: heat as soon as that fits,
        while every other device keeps to the schedule. The house can carry that
        plan out, so a schedule may do better but never worse. When the simple
        plan stays in the band, the band can be kept. It can also be possible
        when the simple plan fails, which tests find by trying every schedule.

        Power above a limit goes before the room (ADR 0013 of mimirheim). So when the
        simple plan needs more of it than the schedule, another plan is searched that
        does not.
        """
        if self.start_c is None or self.outdoor_c is None or self.starts_outside():
            return 0.0, 0.0
        missed = room_shortfall(self.building, self.start_c, self.outdoor_c, self.heat_kw)
        possible = missed
        lowest_kw = self.stages[1][1] if self.any_power else None
        for most_kw, water in self.plans:
            simple = heat_as_soon_as_it_fits(
                self.building, self.start_c, self.outdoor_c, most_kw, lowest_kw
            )
            if not any(water):
                simple = without_short_runs(simple, self.minimum_steps)
            both = [max(kw, float(w)) for kw, w in zip(simple, water, strict=True)]
            if without_short_runs(both, self.minimum_steps) == both:
                shortfall = room_shortfall(self.building, self.start_c, self.outdoor_c, simple)
                if shortfall < possible and not self._is_affordable(simple, water):
                    shortfall = least_room_shortfall(
                        self.building,
                        self.start_c,
                        self.outdoor_c,
                        self._choices(water),
                        self._above_now(),
                        self.minimum_steps,
                    )
                possible = min(possible, shortfall)
        return missed, possible

    def _above_with(self, t: int, power_kw: float) -> Excess | None:
        """Return the power above the limits when the heat pump draws ``power_kw`` in a step."""
        more_kw = power_kw - self.drawn_kw[t]
        return self.above(t, more_kw if abs(more_kw) > TOLERANCE else 0.0)

    def _above_now(self) -> Excess:
        """Return the power above each limit in the schedule, added up over all steps."""
        return _sum_of([self.above(t, 0.0) or (0.0, 0.0) for t in range(len(self.drawn_kw))])

    def _is_affordable(self, heat_kw: list[float], water: list[bool]) -> bool:
        """Return whether a plan needs no more power above the limits than the schedule."""
        above = []
        for t, (kw, for_water) in enumerate(zip(heat_kw, water, strict=True)):
            needed = self._above_with(t, self.water_kw if for_water else self._power_kw(kw))
            if needed is None:
                return False
            above.append(needed)
        return all(
            new <= now + TOLERANCE
            for new, now in zip(_sum_of(above), self._above_now(), strict=True)
        )

    def _power_kw(self, heat_kw: float) -> float:
        """Return the least power that gives this heat. Between two stages it is in proportion."""
        for (low_kw, low_heat), (high_kw, high_heat) in pairwise(self.stages):
            if heat_kw <= high_heat + TOLERANCE:
                share = (heat_kw - low_heat) / (high_heat - low_heat) if high_heat > low_heat else 1.0
                return low_kw + min(1.0, max(0.0, share)) * (high_kw - low_kw)
        return self.stages[-1][0]

    def _choices(self, water: list[bool]) -> list[list[HeatChoice]]:
        """Return what the heat pump can do in each step: each stage, and what it does now."""
        choices = []
        for t, for_water in enumerate(water):
            if for_water:
                options = [(self.water_kw, 0.0)]
            else:
                options = [*self.stages]
                if self.any_power and self.heat_kw[t] > TOLERANCE:
                    options.append((self.drawn_kw[t], self.heat_kw[t]))
            choices.append(
                [
                    HeatChoice(heat, power > TOLERANCE, above)
                    for power, heat in options
                    if (above := self._above_with(t, power)) is not None
                ]
            )
        return choices


def _sum_of(above: Sequence[Excess]) -> Excess:
    """Add up the power above each limit over all steps."""
    return sum(a for a, _ in above), sum(b for _, b in above)


def _rooms(case: Case) -> Iterator[_Room]:
    for name, config, inputs, power in _heat_pumps(case):
        if config.building_thermal is not None:
            if config.stages is not None:
                stages = [(stage.elec_kw, stage.elec_kw * stage.cop) for stage in config.stages]
            else:
                assert config.elec_power_kw is not None and config.cop is not None
                stages = [(0.0, 0.0), (config.elec_power_kw, config.elec_power_kw * config.cop)]
            possible = _possible_heat_kw(case, config, power)
            yield _Room(
                name,
                config.building_thermal,
                inputs.current_indoor_temp_c,
                inputs.outdoor_temp_forecast_c,
                _heat_kw(config, power),
                possible,
                [(possible, [False] * len(power))],
                stages,
                config.stages is not None,
                0.0,
                power,
                partial(excess_with, case),
                config.min_run_steps,
            )
    for name, combi in case.config.combi_heat_pumps.items():
        if combi.building_thermal is not None and name in case.bundle.combi_hp_inputs:
            state = case.bundle.combi_hp_inputs[name]
            water = case.internal(name, "hot_water_kw")
            space = case.internal(name, "space_heating_kw")
            total = [w + s for w, s in zip(water, space, strict=True)]
            most = possible_power(case, total, combi.elec_power_kw)
            # Water when the schedule heats it, or as late as allowed if the
            # connection has room for that.
            late = water_as_late_as_allowed(combi, state.current_temp_c, len(total))
            divisions = [[kw > TOLERANCE for kw in water]]
            if all(kw > TOLERANCE for kw, w in zip(most, late, strict=True) if w):
                divisions.append(late)
            yield _Room(
                name,
                combi.building_thermal,
                state.current_indoor_temp_c,
                state.outdoor_temp_forecast_c,
                [kw * combi.cop_sh for kw in space],
                _possible_space_heat_kw(case, name, combi, state),
                [
                    ([kw * combi.cop_sh * (not w) for kw, w in zip(most, used, strict=True)], used)
                    for used in divisions
                ],
                [(0.0, 0.0), (combi.elec_power_kw, combi.elec_power_kw * combi.cop_sh)],
                False,
                combi.elec_power_kw,
                total,
                partial(excess_with, case),
                combi.min_run_steps,
            )


@rule("BTM-01")
def room_stays_comfortable(case: Case) -> Iterator[Finding]:
    """A room that starts between ``comfort_min_c`` and ``comfort_max_c`` stays there.

    When that is impossible, BTM-08 applies. A room at the edge of the tolerance passes
    if it is as good as the plan that it is compared with.
    """
    for room in _rooms(case):
        missed, possible = room.shortfalls()
        if room.starts_outside() or possible > _SHORTFALL_TOLERANCE_K:
            continue  # BTM-02, or BTM-08
        if room.start_c is None or not 0.0 < missed - possible <= _SAME_SHORTFALL_K:
            yield from room.findings()


@rule("BTM-08")
def room_misses_its_band_by_as_little_as_possible(case: Case) -> Iterator[Finding]:
    """A band that cannot be kept is missed by as little as possible, and not by heating."""
    for room in _rooms(case):
        missed, possible = room.shortfalls()
        if possible <= _SHORTFALL_TOLERANCE_K:
            continue  # BTM-01, or BTM-02
        if missed > possible + _SHORTFALL_TOLERANCE_K * len(room.heat_kw):
            yield Finding(
                f"the room is outside its band by {missed:.4f} K over all steps, and "
                f"{possible:.4f} K is possible",
                device=room.name,
            )
        assert room.start_c is not None and room.outdoor_c is not None
        # Whether the heat of the step itself made or kept the room too warm.
        too_warm = room_is_too_warm(room.building, room.start_c, room.outdoor_c, room.heat_kw)
        for t, kw in enumerate(room.heat_kw):
            if kw > TOLERANCE and too_warm[t]:
                yield Finding(f"heats a room that is too warm with {kw:.4f} kW", t, room.name)


@rule("BTM-02")
def room_returns_to_comfort(case: Case) -> Iterator[Finding]:
    """A room that starts outside its comfort band returns as fast as it can, and stays there."""
    for room in _rooms(case):
        if room.starts_outside():
            yield from room.findings()
