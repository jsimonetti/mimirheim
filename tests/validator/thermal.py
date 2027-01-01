"""Physics that rules for boilers and heat pumps can use.

Restated from ADR 0007 of mimirheim, "The tank" and "The building", and from
the docstrings of the configuration models, without reference to the device
classes. Holds no rules.
"""

import math
from collections.abc import Iterator, Sequence
from dataclasses import dataclass

from mimirheim.config.schema import (
    BuildingThermalConfig,
    CombiHeatPumpConfig,
    HeatingStage,
    ThermalBoilerConfig,
)
from tests.validator.engine import STEP_HOURS, TOLERANCE, Case, Finding
from tests.validator.ranges import outside_range, spare_kw

# Heating a litre of water by one degree takes 4.186 kJ, and a kWh is 3600 kJ.
KWH_PER_LITRE_K = 4.186 / 3600

# Allowed deviation in degrees. Temperatures are followed from the measured
# value by adding up every step, so small deviations of the solver add up too.
# A thermometer in a tank or a room shows no more than 0.1 degree.
_TEMPERATURE_TOLERANCE = 1e-3

# Keeps float error from making a tank that is exactly warm enough too cold.
_ROUNDING_K = 1e-6

# Room temperatures that differ by less are followed as one in ``least_room_shortfall``.
_SAME_ROOM_K = 1e-4

# Power in kW above the limit of the connection, and above the cap of ``constraints``.
type Excess = tuple[float, float]


def possible_power(case: Case, power_kw: Sequence[float], most_kw: float) -> list[float]:
    """Return the highest power that a device could draw in each step.

    That is ``most_kw``, or what it draws in the schedule if the connection
    cannot carry more.
    """
    return [
        most_kw if most_kw - kw <= spare_kw(case, t, "import") + TOLERANCE else kw
        for t, kw in enumerate(power_kw)
    ]


def without_short_runs(power_kw: Sequence[float], minimum_steps: int) -> list[float]:
    """Return the power with each run shorter than the minimum left out.

    A run that lasts until the end of the horizon stays, because it can
    continue after it. The result is a plan that a heat pump can carry out.
    """
    kept = list(power_kw)
    start = 0
    for t, kw in enumerate(power_kw):
        if kw > TOLERANCE:
            continue
        if t - start < minimum_steps:
            kept[start:t] = [0.0] * (t - start)
        start = t + 1
    return kept


def _outside(value: float, low: float, high: float) -> bool:
    return not low - _TEMPERATURE_TOLERANCE <= value <= high + _TEMPERATURE_TOLERANCE


def steps_that_water_needs(config: CombiHeatPumpConfig, start_c: float, steps: int) -> int:
    """Return in how many steps a combined heat pump must heat its tank."""
    return sum(water_as_late_as_allowed(config, start_c, steps))


def water_as_late_as_allowed(config: CombiHeatPumpConfig, start_c: float, steps: int) -> list[bool]:
    """Return in which steps a combined heat pump heats its tank when it waits as long as it may.

    That needs the fewest steps: only when the tank would otherwise end a step
    below ``lowest_safe_temperatures``, and the heat fits below ``setpoint_c``.
    """
    return _water_to_stay_above(config, start_c, lowest_safe_temperatures(config, start_c, steps))


def lowest_safe_temperatures(
    config: CombiHeatPumpConfig, start_c: float, steps: int
) -> list[float]:
    """Return for the end of each step the lowest temperature from which the tank can stay warm.

    That is ``min_temp_c``, unless the tank cools faster than it is heated. Then it
    also has to hold what it loses in the steps that follow, with heat in all of them.
    When nothing keeps the tank warm, no temperature is safe, and the result is
    ``min_temp_c`` too.
    """
    lost_when_heated = max(0.0, config.cooling_rate_k_per_hour * STEP_HOURS - _rise_k(config))
    lowest = [config.min_temp_c + lost_when_heated * later for later in reversed(range(steps))]
    heat_kw = config.elec_power_kw * config.cop_dhw
    plan = [heat_kw * step for step in _water_to_stay_above(config, start_c, lowest)]
    return lowest if tank_can_stay_warm(config, start_c, plan) else [config.min_temp_c] * steps


def _rise_k(config: CombiHeatPumpConfig) -> float:
    """Return by how many degrees a step of heat warms the tank."""
    return config.elec_power_kw * config.cop_dhw * STEP_HOURS / (config.volume_liters * KWH_PER_LITRE_K)


def _water_to_stay_above(
    config: CombiHeatPumpConfig, start_c: float, lowest_c: Sequence[float]
) -> list[bool]:
    """Return in which steps the tank is heated to end no step below its value in ``lowest_c``."""
    needed, temperature = [], start_c
    for lowest in lowest_c:
        temperature -= config.cooling_rate_k_per_hour * STEP_HOURS
        # A step of heat that would pass the setpoint does not help the tank.
        fits = temperature + _rise_k(config) <= config.setpoint_c + _ROUNDING_K
        needed.append(temperature < lowest - _ROUNDING_K and fits)
        if needed[-1]:
            temperature += _rise_k(config)
    return needed


def tank_findings(
    config: ThermalBoilerConfig | CombiHeatPumpConfig,
    device: str,
    start_c: float,
    heat_kw: Sequence[float],
    possible_heat_kw: Sequence[float],
    least_cold_k: float,
) -> Iterator[Finding]:
    """Yield a finding for each step in which the tank leaves its range.

    A tank that starts outside its range must return to it with all the heat
    that is possible, or without any heat.

    When another plan that the house can carry out leaves a tank too cold as well
    that did not start so, the tank may be too cold, but added up over all steps no
    colder than in that plan. A schedule may do better but never worse. A plan that
    nobody looked at can still be better, which tests find by trying every schedule.

    Args:
        config: The device that heats the tank.
        device: Name of the device.
        start_c: Measured temperature at the start of the horizon.
        heat_kw: Heat that goes into the tank in each step.
        possible_heat_kw: The most heat that could go into it in each step.
        least_cold_k: How much too cold the tank is in that other plan, see ``too_cold_k``.
    """
    if start_c >= config.min_temp_c and least_cold_k > _TEMPERATURE_TOLERANCE:
        yield from _lost_tank_findings(config, device, start_c, heat_kw, least_cold_k)
        return
    before = start_c
    for t, kw in enumerate(heat_kw):
        at_rest = before - config.cooling_rate_k_per_hour * STEP_HOURS
        kelvin_per_kw = STEP_HOURS / (config.volume_liters * KWH_PER_LITRE_K)
        after = at_rest + kw * kelvin_per_kw
        problem = outside_range(
            before,
            after,
            config.min_temp_c,
            config.setpoint_c,
            fastest_up=at_rest + possible_heat_kw[t] * kelvin_per_kw,
            fastest_down=at_rest,
            started_outside=_outside(start_c, config.min_temp_c, config.setpoint_c),
            tolerance=_TEMPERATURE_TOLERANCE,
        )
        if problem:
            yield Finding(f"tank temperature of {problem} C", t, device)
        before = after


def _tank_temperatures(
    config: ThermalBoilerConfig | CombiHeatPumpConfig, start_c: float, heat_kw: Sequence[float]
) -> list[float]:
    """Return the temperature of the tank after each step."""
    temperatures = []
    for kw in heat_kw:
        start_c -= config.cooling_rate_k_per_hour * STEP_HOURS
        start_c += kw * STEP_HOURS / (config.volume_liters * KWH_PER_LITRE_K)
        temperatures.append(start_c)
    return temperatures


def _too_cold(
    config: ThermalBoilerConfig | CombiHeatPumpConfig, start_c: float, heat_kw: Sequence[float]
) -> list[float]:
    """Return for each step how many degrees the tank is below ``min_temp_c``."""
    return [max(0.0, config.min_temp_c - c) for c in _tank_temperatures(config, start_c, heat_kw)]


def too_cold_k(
    config: ThermalBoilerConfig | CombiHeatPumpConfig, start_c: float, heat_kw: Sequence[float]
) -> float:
    """Return the degrees below ``min_temp_c``, added up over all steps."""
    return sum(_too_cold(config, start_c, heat_kw))


def least_too_cold_k(
    config: ThermalBoilerConfig,
    start_c: float,
    excess: Sequence[tuple[Excess | None, Excess | None]],
    most: Excess,
) -> float:
    """Return ``too_cold_k`` of the plan that keeps the tank the warmest.

    Every plan counts that the boiler can carry out without more power above the
    limits than ``most``. The temperature follows from the number of steps with heat so
    far, so plans with the same number are compared, and not every plan apart.

    Args:
        config: The boiler.
        start_c: Measured temperature at the start of the horizon, not below
            ``min_temp_c``.
        excess: For each step the power above each limit without heat and with heat.
            None if the house may not do that.
        most: The highest sum over the steps, for each limit.
    """
    rise = config.elec_power_kw * config.cop * STEP_HOURS / (config.volume_liters * KWH_PER_LITRE_K)
    # By the steps with heat so far and the length of the run that goes on, each sum of
    # the power above the limits with the degrees below the minimum.
    plans: dict[tuple[int, int], set[tuple[float, float, float]]] = {(0, 0): {(0.0, 0.0, 0.0)}}
    for t, choices in enumerate(excess):
        longer: dict[tuple[int, int], set[tuple[float, float, float]]] = {}
        for (heated, run), sums in plans.items():
            at_rest = start_c - config.cooling_rate_k_per_hour * STEP_HOURS * (t + 1) + rise * heated
            full = at_rest + rise > config.setpoint_c + _ROUNDING_K
            for on, above in enumerate(choices):
                stops_too_soon = not on and 0 < run < config.min_run_steps and not full
                if above is None or (on and full) or stops_too_soon:
                    continue
                cold = max(0.0, config.min_temp_c - at_rest - rise * on)
                longer.setdefault((heated + on, (run + 1) * on), set()).update(
                    (connection + above[0], cap + above[1], degrees + cold)
                    for connection, cap, degrees in sums
                    if connection + above[0] <= most[0] + TOLERANCE
                    and cap + above[1] <= most[1] + TOLERANCE
                )
        plans = {key: _without_worse(sums) for key, sums in longer.items()}
    return min((degrees for sums in plans.values() for _, _, degrees in sums), default=math.inf)


def _without_worse(sums: set[tuple[float, float, float]]) -> set[tuple[float, float, float]]:
    """Leave out each plan when another one is at least as good in all three numbers."""
    kept: list[tuple[float, float, float]] = []
    for plan in sorted(sums):
        if not any(all(a <= b + _ROUNDING_K for a, b in zip(k, plan, strict=True)) for k in kept):
            kept.append(plan)
    return set(kept)


def _lost_tank_findings(
    config: ThermalBoilerConfig | CombiHeatPumpConfig,
    device: str,
    start_c: float,
    heat_kw: Sequence[float],
    allowed_k: float,
) -> Iterator[Finding]:
    """Yield what is wrong with the plan for a tank that cannot stay warm.

    Args:
        config: The device that heats the tank.
        device: Name of the device.
        start_c: Measured temperature at the start of the horizon.
        heat_kw: Heat that goes into the tank in each step.
        allowed_k: Degrees below ``min_temp_c`` that are possible, added up over all steps.
    """
    missed = sum(_too_cold(config, start_c, heat_kw))
    if missed > allowed_k + _TEMPERATURE_TOLERANCE * len(heat_kw):
        yield Finding(
            f"the tank is too cold by {missed:.4f} K over all steps, and {allowed_k:.4f} K is possible",
            device=device,
        )
    for t, after in enumerate(_tank_temperatures(config, start_c, heat_kw)):
        if heat_kw[t] > TOLERANCE and after > config.setpoint_c + _TEMPERATURE_TOLERANCE:
            yield Finding(f"heats the tank to {after:.4f} C, above its setpoint", t, device)


def tank_is_warm(
    config: ThermalBoilerConfig | CombiHeatPumpConfig, start_c: float, heat_kw: Sequence[float]
) -> list[bool]:
    """Return per step whether the tank ends it at ``min_temp_c`` or above."""
    return [cold <= _TEMPERATURE_TOLERANCE for cold in _too_cold(config, start_c, heat_kw)]


def tank_can_stay_warm(
    config: ThermalBoilerConfig | CombiHeatPumpConfig, start_c: float, simple_plan_kw: Sequence[float]
) -> bool:
    """Return whether a simple plan never leaves the tank below ``min_temp_c``."""
    return all(tank_is_warm(config, start_c, simple_plan_kw))


def water_as_soon_as_it_fits(
    config: ThermalBoilerConfig | CombiHeatPumpConfig,
    start_c: float,
    can_heat: Sequence[bool],
    heat_kw: float,
    minimum_steps: int,
) -> list[float]:
    """Return the heat of a simple plan that keeps a tank warm without looking ahead.

    It starts to heat as soon as a step of heat fits below ``setpoint_c`` and
    the device can complete its run. A run ends when the tank is full.

    Args:
        config: The device that heats the tank.
        start_c: Measured temperature at the start of the horizon.
        can_heat: Whether the device can heat the tank in each step.
        heat_kw: Heat that it gives when it runs.
        minimum_steps: The minimum run.
    """
    rise = heat_kw * STEP_HOURS / (config.volume_liters * KWH_PER_LITRE_K)
    cooling = config.cooling_rate_k_per_hour * STEP_HOURS
    plan: list[float] = []
    temperature = start_c
    while len(plan) < len(can_heat):
        length, end, after = 0, len(plan), temperature
        while end < len(can_heat) and after - cooling + rise <= config.setpoint_c + _ROUNDING_K:
            if not can_heat[end]:
                break
            after += rise - cooling
            length, end = length + 1, end + 1
        full = end == len(can_heat) or after - cooling + rise > config.setpoint_c + _ROUNDING_K
        if length and (full or length >= minimum_steps):
            plan += [heat_kw] * length
            temperature = after
        else:
            plan.append(0.0)
            temperature -= cooling
    return plan


def starts_outside(building: BuildingThermalConfig, start_c: float) -> bool:
    """Return whether a room is outside its comfort band at the start of the horizon."""
    return _outside(start_c, building.comfort_min_c, building.comfort_max_c)


def room_findings(
    building: BuildingThermalConfig,
    device: str,
    start_c: float | None,
    outdoor_c: Sequence[float] | None,
    heat_kw: Sequence[float],
    possible_heat_kw: Sequence[float],
) -> Iterator[Finding]:
    """Yield a finding for each step in which the room leaves its comfort band.

    The house loses heat in proportion to the temperature difference with
    outside at the start of the step. As for a tank, a room that starts outside
    its band must return to it as fast as possible.

    Args:
        building: The thermal model of the building.
        device: Name of the device that heats it.
        start_c: Measured indoor temperature at the start of the horizon.
        outdoor_c: Forecast of the outdoor temperature per step.
        heat_kw: Heat that goes into the building in each step.
        possible_heat_kw: The most heat that could go into it in each step.
    """
    if start_c is None or outdoor_c is None or len(outdoor_c) < len(heat_kw):
        yield Finding("the building model lacks a temperature, but there is a schedule", device=device)
        return
    before = start_c
    for t, kw in enumerate(heat_kw):
        lost_kw = building.heat_loss_coeff_kw_per_k * (before - outdoor_c[t])
        at_rest = before - lost_kw * STEP_HOURS / building.thermal_capacity_kwh_per_k
        after = at_rest + kw * STEP_HOURS / building.thermal_capacity_kwh_per_k
        problem = outside_range(
            before,
            after,
            building.comfort_min_c,
            building.comfort_max_c,
            fastest_up=at_rest
            + possible_heat_kw[t] * STEP_HOURS / building.thermal_capacity_kwh_per_k,
            fastest_down=at_rest,
            started_outside=starts_outside(building, start_c),
            tolerance=_TEMPERATURE_TOLERANCE,
        )
        if problem:
            yield Finding(f"room temperature of {problem} C", t, device)
        before = after


def room_shortfall(
    building: BuildingThermalConfig,
    start_c: float,
    outdoor_c: Sequence[float],
    heat_kw: Sequence[float],
) -> float:
    """Return how far a room lies outside its comfort band, added up over all steps, in K."""
    total, indoor = 0.0, start_c
    for kw, outside in zip(heat_kw, outdoor_c, strict=False):
        indoor = _room_after(building, indoor, outside, kw)
        total += max(0.0, building.comfort_min_c - indoor, indoor - building.comfort_max_c)
    return total


def room_is_too_warm(
    building: BuildingThermalConfig,
    start_c: float,
    outdoor_c: Sequence[float],
    heat_kw: Sequence[float],
) -> list[bool]:
    """Return per step whether the room ends it above ``comfort_max_c``."""
    too_warm, indoor = [], start_c
    for kw, outside in zip(heat_kw, outdoor_c, strict=False):
        indoor = _room_after(building, indoor, outside, kw)
        too_warm.append(indoor > building.comfort_max_c + _TEMPERATURE_TOLERANCE)
    return too_warm


def _room_after(
    building: BuildingThermalConfig, before_c: float, outdoor_c: float, heat_kw: float
) -> float:
    lost_kw = building.heat_loss_coeff_kw_per_k * (before_c - outdoor_c)
    return before_c + (heat_kw - lost_kw) * STEP_HOURS / building.thermal_capacity_kwh_per_k


def heat_as_soon_as_it_fits(
    building: BuildingThermalConfig,
    start_c: float,
    outdoor_c: Sequence[float],
    possible_heat_kw: Sequence[float],
    lowest_heat_kw: float | None,
) -> list[float]:
    """Return a simple plan that keeps a room as warm as it may be, without looking ahead.

    Args:
        building: The thermal model of the building.
        start_c: Measured indoor temperature at the start of the horizon.
        outdoor_c: Forecast of the outdoor temperature per step.
        possible_heat_kw: The most heat that the heat pump could give in each step.
        lowest_heat_kw: The least heat that it gives when it runs, if it can run
            at any power above that. None if it is on or off.
    """
    plan, indoor = [], start_c
    for most_kw, outside in zip(possible_heat_kw, outdoor_c, strict=False):
        at_rest = _room_after(building, indoor, outside, 0.0)
        room_kw = (building.comfort_max_c - at_rest) * building.thermal_capacity_kwh_per_k / STEP_HOURS
        kw = most_kw if most_kw <= room_kw else 0.0
        if lowest_heat_kw is not None and lowest_heat_kw <= room_kw < most_kw:
            kw = room_kw
        plan.append(kw)
        indoor = _room_after(building, indoor, outside, kw)
    return plan


@dataclass(frozen=True)
class HeatChoice:
    """What a heat pump can do in one step.

    Attributes:
        heat_kw: Heat for the room.
        runs: Whether the compressor runs, for the room or for hot water.
        above: Power above each limit, see ``Excess``.
    """

    heat_kw: float
    runs: bool
    above: Excess


def least_room_shortfall(
    building: BuildingThermalConfig,
    start_c: float,
    outdoor_c: Sequence[float],
    choices: Sequence[Sequence[HeatChoice]],
    most: Excess,
    minimum_steps: int,
) -> float:
    """Return ``room_shortfall`` of the best plan found, or infinity when there is none.

    The house can carry out every plan that counts: no run is too short, no heat makes
    the room too warm, and the power above the limits is not more than ``most``. Of plans
    that lead to almost the same temperature, only some are followed further. So a better
    plan can exist, but a room is never blamed for a plan that the house cannot carry out.

    Args:
        building: The thermal model of the building.
        start_c: Measured indoor temperature at the start of the horizon.
        outdoor_c: Forecast of the outdoor temperature per step.
        choices: What the heat pump can do in each step.
        most: The highest sum over the steps, for each limit.
        minimum_steps: The minimum run.
    """
    # By the length of the run that goes on and the rounded temperature: the real
    # temperature, and each sum of the power above the limits with the shortfall.
    plans: dict[tuple[int, int], tuple[float, set[tuple[float, float, float]]]]
    plans = {(0, 0): (start_c, {(0.0, 0.0, 0.0)})}
    for outside, options in zip(outdoor_c, choices, strict=False):
        longer: dict[tuple[int, int], tuple[float, set[tuple[float, float, float]]]] = {}
        for (run, _), (before, sums) in plans.items():
            for option in options:
                after = _room_after(building, before, outside, option.heat_kw)
                too_warm = option.heat_kw > 0.0 and after > building.comfort_max_c + _ROUNDING_K
                if too_warm or (not option.runs and 0 < run < minimum_steps):
                    continue
                missed = max(0.0, building.comfort_min_c - after, after - building.comfort_max_c)
                key = (
                    min(run + 1, max(1, minimum_steps)) if option.runs else 0,
                    round(after / _SAME_ROOM_K),
                )
                added = {
                    (connection + option.above[0], cap + option.above[1], total + missed)
                    for connection, cap, total in sums
                    if connection + option.above[0] <= most[0] + TOLERANCE
                    and cap + option.above[1] <= most[1] + TOLERANCE
                }
                if not added:
                    continue
                # The first temperature stands for the others. To mix their sums would
                # describe plans that nobody can carry out.
                kept_c, kept = longer.setdefault(key, (after, set()))
                if abs(kept_c - after) <= _ROUNDING_K:
                    kept.update(added)
        plans = {key: (c, _without_worse(sums)) for key, (c, sums) in longer.items()}
    return min((total for _, sums in plans.values() for _, _, total in sums), default=math.inf)


def tank_is_full(
    config: ThermalBoilerConfig | CombiHeatPumpConfig,
    start_c: float,
    heat_kw: Sequence[float],
    rated_heat_kw: float,
) -> list[bool]:
    """Return per step whether heating the tank in it would pass ``setpoint_c``.

    Args:
        config: The device that heats the tank.
        start_c: Measured temperature at the start of the horizon.
        heat_kw: Heat that goes into the tank in each step.
        rated_heat_kw: Heat that the device gives when it heats the tank.
    """
    kwh_per_k = config.volume_liters * KWH_PER_LITRE_K
    full = []
    before = start_c
    for kw in heat_kw:
        at_rest = before - config.cooling_rate_k_per_hour * STEP_HOURS
        heated = at_rest + rated_heat_kw * STEP_HOURS / kwh_per_k
        full.append(heated > config.setpoint_c - _TEMPERATURE_TOLERANCE)
        before = at_rest + kw * STEP_HOURS / kwh_per_k
    return full


def room_is_warm(
    building: BuildingThermalConfig,
    start_c: float,
    outdoor_c: Sequence[float],
    heat_kw: Sequence[float],
    rated_heat_kw: float,
) -> list[bool]:
    """Return per step whether heating the room in it would pass ``comfort_max_c``.

    Args:
        building: The thermal model of the building.
        start_c: Measured indoor temperature at the start of the horizon.
        outdoor_c: Forecast of the outdoor temperature per step.
        heat_kw: Heat that goes into the building in each step.
        rated_heat_kw: Heat that the device gives when it heats the house.
    """
    warm = []
    before = start_c
    for t, kw in enumerate(heat_kw):
        lost_kw = building.heat_loss_coeff_kw_per_k * (before - outdoor_c[t])
        at_rest = before - lost_kw * STEP_HOURS / building.thermal_capacity_kwh_per_k
        heated = at_rest + rated_heat_kw * STEP_HOURS / building.thermal_capacity_kwh_per_k
        warm.append(heated > building.comfort_max_c - _TEMPERATURE_TOLERANCE)
        before = at_rest + kw * STEP_HOURS / building.thermal_capacity_kwh_per_k
    return warm


def staged_heat_kw(stages: Sequence[HeatingStage], power_kw: float) -> float:
    """Return the heat that a staged heat pump gives at an electrical power.

    Between two stages it runs part of the time at each, so heat is linear in
    power there. The COP is not. Power above the top stage, which SH-02
    reports, is given the COP of the top stage.
    """
    for low, high in zip(stages, stages[1:], strict=False):
        if power_kw <= high.elec_kw:
            share = (power_kw - low.elec_kw) / (high.elec_kw - low.elec_kw)
            low_heat = low.elec_kw * low.cop
            return low_heat + share * (high.elec_kw * high.cop - low_heat)
    return power_kw * stages[-1].cop


def short_runs(
    device: str,
    power_kw: Sequence[float],
    minimum_steps: int,
    no_room_for_heat: Sequence[bool] | None = None,
) -> Iterator[Finding]:
    """Yield a finding for each run that is shorter than the minimum.

    A run in step 0 counts from step 0: there is no input that says a device
    was already running. A run that lasts until the end of the horizon may be
    short, because it can continue after it.

    Args:
        device: Name of the device.
        power_kw: Power that the device draws in each step.
        minimum_steps: The minimum run length.
        no_room_for_heat: Per step, whether the device has nothing left that it
            may heat. A run may end early at such a step. Without this, only
            the end of the horizon may cut a run short.
    """
    start: int | None = None
    for t, kw in enumerate(power_kw):
        if kw > TOLERANCE:
            start = t if start is None else start
        elif start is not None:
            may_stop = no_room_for_heat is not None and no_room_for_heat[t]
            if t - start < minimum_steps and not may_stop:
                yield Finding(
                    f"runs for {t - start} steps, and the minimum is {minimum_steps}", start, device
                )
            start = None


def off_or_rated(device: str, power_kw: Sequence[float], rated_kw: float) -> Iterator[Finding]:
    """Yield a finding for each step at a power other than zero or the rated power."""
    for t, kw in enumerate(power_kw):
        if min(abs(kw), abs(kw - rated_kw)) > TOLERANCE:
            yield Finding(f"power of {kw:.4f} kW is neither zero nor {rated_kw} kW", t, device)
