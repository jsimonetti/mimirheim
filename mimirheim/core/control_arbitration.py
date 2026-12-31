"""Arbitration engine for closed-loop enforcer selection.

This module decides, for each time step in a solved schedule, which single
device (if any) should act as the closed-loop zero-exchange enforcer. Exactly
one active enforcer per step is the rule: multiple devices running closed-loop
firmware simultaneously on the same AC bus leads to controller oscillation.

What this module does:

- Iterates over all steps in a SolveResult.
- For near-zero-exchange steps, scores all eligible candidates and selects one.
- Asks each device whether it may enforce in a step, and how much headroom it
  has. The rules differ per device and are in the device classes, see
  ``mimirheim.core.enforcement``. This module names no type of device.
- For non-zero-exchange steps, clears all closed-loop flags (no enforcer needed).
- Sets ``DeviceSetpoint.zero_exchange_active`` and
  ``DeviceSetpoint.loadbalance_active`` as appropriate.
- Applies hysteresis (switch_delta) and minimum dwell to prevent rapid switching.
- Warns at startup when export is forbidden and no device can be the enforcer.

What this module does not do:

- It does not run the MILP solver or call build_and_solve.
- It does not publish to MQTT or perform any I/O.
- It does not import from mimirheim.io.
- It does not retain state across solve cycles. Hysteresis and dwell operate
  within a single call only. Each call to assign_control_authority is
  independent and starts with no retained enforcer.
"""

import logging
from dataclasses import dataclass

from mimirheim.config.schema import MimirheimConfig
from mimirheim.core.bundle import DeviceSetpoint, ScheduleStep, SolveBundle, SolveResult
from mimirheim.core.enforcement import ROUNDING_TOLERANCE, Enforcer, LoadBalancer
from mimirheim.core.model_builder import create_devices

logger = logging.getLogger("mimirheim.control_arbitration")


@dataclass
class _Candidate:
    """Scoring bundle for one device on one step.

    Attributes:
        name: Device name key in the config maps and schedule devices dict.
            Also the final deterministic tiebreak. max() on strings is
            lexicographically largest; we accept whichever end of the alphabet
            wins, because the test only requires determinism.
        efficiency_score: Efficiency at the expected compensation power.
            For PV this is always 0.0.
        headroom_margin: Absorption headroom minus expected compensation.
            Larger means more slack for real-time disturbance tracking.
        wear_penalty: Negated wear cost, so that lower wear cost produces
            a higher value in a descending comparison.
        type_priority: ``Enforcer.enforcer_priority`` of the device.
    """

    name: str
    efficiency_score: float
    headroom_margin: float
    wear_penalty: float
    type_priority: int

    def levels(self) -> tuple[tuple[float, float], ...]:
        """Return the score and its tolerance per ranking level. Higher scores win.

        The first two levels follow from the plan and carry solver rounding. The
        others come from the configuration and are compared exactly. The last
        level, ``name``, is not a number; ``_best_candidate`` applies it.
        """
        return (
            (self.efficiency_score, ROUNDING_TOLERANCE),  # 1: at expected compensation
            (self.headroom_margin, ROUNDING_TOLERANCE),   # 2: headroom - compensation
            (self.wear_penalty, 0.0),                      # 3: lower wear cost wins
            (self.type_priority, 0.0),                     # 4a: battery > ev > pv
        )


def _best_candidate(candidates: list[_Candidate]) -> _Candidate:
    """Return the candidate that wins the ranking.

    Each level keeps the candidates that are equal to the best one, and the next
    level decides between them. Going down from the best score, a candidate is
    equal when it is within the tolerance of the one before it. Two
    scores that differ only by rounding are therefore always kept or dropped
    together, whatever the scores of the other devices are, and the order of
    ``candidates`` has no influence. See ADR 0008, "How equal devices are
    compared".

    Args:
        candidates: Eligible devices. Must not be empty.

    Returns:
        The winning candidate.
    """
    remaining = candidates
    for level in range(len(candidates[0].levels())):
        ranked = sorted((c.levels()[level] + (c,) for c in remaining), key=lambda r: r[0], reverse=True)
        lowest_score, _, best = ranked[0]
        remaining = [best]
        for score, tolerance, candidate in ranked[1:]:
            if lowest_score - score > tolerance:
                break
            remaining.append(candidate)
            lowest_score = score
    return max(remaining, key=lambda c: c.name)


def _is_near_zero_exchange(
    step: ScheduleStep, epsilon: float
) -> bool:
    """Return True if neither grid import nor export exceeds the exchange epsilon.

    The two quantities are mutually exclusive in the solver's power balance
    (exactly one is nonzero per step, or both are zero at the deadband
    boundary). Using both guards against floating-point representation where
    one is slightly above zero due to solver tolerance. An exchange that equals
    the epsilon, give or take solver rounding, counts as near zero.

    Args:
        step: The schedule step to test.
        epsilon: Exchange threshold in kW from ControlConfig.exchange_epsilon_kw.

    Returns:
        True if the step is near-zero-exchange.
    """
    limit = epsilon + ROUNDING_TOLERANCE
    return step.grid_import_kw <= limit and step.grid_export_kw <= limit


def _build_candidates(
    index: int,
    expected_compensation_kw: float,
    enforcers: dict[str, Enforcer],
    headrooms: dict[str, list[float | None]],
    margin_kw: float,
) -> list[_Candidate]:
    """Build a list of eligible candidates for enforcer selection on one step.

    A device is eligible when it reports a headroom in this step, and that
    headroom is at least ``margin_kw``, give or take solver rounding. Each device
    decides itself what rules it out, see ``Enforcer.enforcer_headroom_kw``.

    Args:
        index: Position of the step in the schedule.
        expected_compensation_kw: Power (kW) the enforcer is expected to absorb
            or supply. Used for efficiency scoring.
        enforcers: The devices with a closed-loop register, by name.
        headrooms: For each of them, its headroom per step.
        margin_kw: Minimum headroom to be eligible (kW).

    Returns:
        The eligible candidates, in no particular order. ``_best_candidate``
        ranks them.
    """
    candidates: list[_Candidate] = []
    for name, device in enforcers.items():
        headroom = headrooms[name][index]
        if headroom is None or headroom < margin_kw - ROUNDING_TOLERANCE:
            continue
        candidates.append(
            _Candidate(
                name=name,
                efficiency_score=device.enforcer_efficiency(expected_compensation_kw),
                headroom_margin=headroom - expected_compensation_kw,
                # Lower cost is better. Negate so higher value wins in max().
                wear_penalty=-device.enforcer_wear_eur_per_kwh,
                type_priority=device.enforcer_priority,
            )
        )
    return candidates


def warn_if_zero_export_cannot_be_enforced(config: MimirheimConfig) -> None:
    """Log a warning when export is forbidden but no device can hold it at zero.

    With ``constraints.max_export_kw`` at 0 the plan never exports. The real
    consumption differs from the forecast within a step, so some export still
    happens unless a device regulates the exchange by itself.

    It is a warning and not an error, because the user may solve this outside
    mimirheim. Nothing is logged for a household without a battery, car charger,
    PV array or hybrid inverter, where there is no setting to change.

    Args:
        config: Static system configuration.
    """
    if config.constraints.max_export_kw != 0:
        return
    possible = [d for d in create_devices(config) if isinstance(d, Enforcer)]
    if possible and not any(d.can_enforce for d in possible):
        logger.warning(
            "constraints.max_export_kw is 0, but no device can hold the grid export at zero "
            "between two solves, so some export can still happen. If the hardware supports it, "
            "enable capabilities.zero_exchange (battery, EV charger, hybrid inverter) or "
            "capabilities.zero_export (PV array) for one of: %s.",
            ", ".join(d.name for d in possible),
        )


def assign_control_authority(
    result: SolveResult,
    bundle: SolveBundle,
    config: MimirheimConfig,
) -> SolveResult:
    """Assign closed-loop enforcer authority to at most one device per step.

    Implements the four-level scoring cascade, hysteresis, minimum dwell, and
    loadbalance-suppression rules ARB-01 to ARB-17 of
    ``mimirheim/docs/specs/closed-loop-enforcer.md``. ADR 0008 has the reasons.

    This function is a pure transformation: it creates new objects and does
    not mutate the input SolveResult, ScheduleStep, or DeviceSetpoint instances.

    Args:
        result: Output of ``apply_gain_threshold`` (or ``build_and_solve``
            directly). Not mutated.
        bundle: Runtime inputs for this solve cycle, including EV availability.
        config: Static system configuration.

    Returns:
        A new SolveResult with updated DeviceSetpoint.zero_exchange_active and
        DeviceSetpoint.loadbalance_active fields, or ``result`` unchanged if
        the schedule is empty (infeasible).
    """
    if not result.schedule:
        return result

    ctrl = config.control
    devices = create_devices(config)
    enforcers: dict[str, Enforcer] = {
        d.name: d for d in devices if isinstance(d, Enforcer) and d.can_enforce
    }
    headrooms = {
        name: device.enforcer_headroom_kw(result, bundle, ctrl.headroom_margin_kw)
        for name, device in enforcers.items()
    }
    # Whether each load-balancing charger has a car to charge.
    connected = {
        d.name: d.is_connected(bundle)
        for d in devices
        if isinstance(d, LoadBalancer) and d.can_balance_load
    }

    # Dwell tracking (per-call, not persisted across solves).
    # current_enforcer: name of the device holding the enforcer role, or None.
    # dwell_remaining: how many more steps the current enforcer is locked in.
    current_enforcer: str | None = None
    dwell_remaining: int = 0

    new_schedule: list[ScheduleStep] = []

    for index, step in enumerate(result.schedule):
        expected_kw = max(step.grid_import_kw, step.grid_export_kw)
        is_near_zero = _is_near_zero_exchange(step, ctrl.exchange_epsilon_kw)

        updated_devices: dict[str, DeviceSetpoint] = {}

        if not is_near_zero:
            # Non-zero-exchange step: no enforcer needed. Clear all flags and
            # reset dwell tracking so selection starts fresh on the next
            # near-zero-exchange step.
            current_enforcer = None
            dwell_remaining = 0

            for name, sp in step.devices.items():
                # The two capabilities are independent, so both are evaluated
                # for every device. An EV may declare zero_exchange and
                # loadbalance together (the schema calls them orthogonal);
                # treating them as alternatives would leave such an EV without
                # load balancing on every step.
                updates: dict = {}
                if name in enforcers:
                    updates["zero_exchange_active"] = False
                if name in connected:
                    # No enforcer is active on this step, so nothing competes
                    # with the EVSE for control of grid current. Load balance
                    # whenever a vehicle is connected.
                    updates["loadbalance_active"] = connected[name]
                updated_devices[name] = (
                    DeviceSetpoint(**{**sp.model_dump(), **updates}) if updates else sp
                )
        else:
            # Near-zero-exchange step: select enforcer.
            candidates = _build_candidates(
                index, expected_kw, enforcers, headrooms, ctrl.headroom_margin_kw
            )

            # The current enforcer as a candidate of this step, scored at the
            # exchange of this step like its challengers. None when there is no
            # enforcer or when it is not eligible in this step.
            current = next((c for c in candidates if c.name == current_enforcer), None)

            if current is None:
                # Current enforcer is gone (unplugged, lost headroom, full,
                # empty or held). Select fresh.
                current_enforcer = None
                dwell_remaining = 0

            # Dwell takes priority over switch_delta hysteresis; see ARB-15 and
            # ARB-16 in mimirheim/docs/specs/closed-loop-enforcer.md.
            if current is not None and dwell_remaining > 0:
                dwell_remaining -= 1
                enforcer_name: str | None = current.name
            else:
                # No dwell lock or dwell expired. Apply switch_delta hysteresis.
                if candidates:
                    best = _best_candidate(candidates)

                    if current is None:
                        # No current enforcer: select the best candidate.
                        enforcer_name = best.name
                        current_enforcer = best.name
                        dwell_remaining = max(0, ctrl.min_enforcer_dwell_steps - 1)
                    else:
                        # Hysteresis compares level 1 of the ranking only,
                        # that is the efficiency at the expected compensation
                        # power. The later levels (headroom, wear, type, name)
                        # exist to break ties deterministically within a single
                        # step and are not on a common scale, so a delta across
                        # all levels would not mean anything. Efficiency is
                        # the discriminator that actually justifies moving the
                        # role between devices. A gain that equals switch_delta,
                        # give or take rounding, is not enough.
                        required_gain = ctrl.switch_delta + ROUNDING_TOLERANCE
                        gain = best.efficiency_score - current.efficiency_score
                        if gain > required_gain:
                            # Challenger significantly outscores current enforcer: switch.
                            current_enforcer = best.name
                            dwell_remaining = max(0, ctrl.min_enforcer_dwell_steps - 1)
                        enforcer_name = current_enforcer
                else:
                    # No eligible candidates: every capable device was dropped
                    # by _build_candidates (EV unplugged, battery full, empty
                    # or held, or headroom below
                    # control.headroom_margin_kw — e.g. already charging flat
                    # out, or PV idle). A normal operating state, not a fault
                    # (hence DEBUG, and only logged when enforcers is
                    # non-empty — an installation with no closed-loop hardware
                    # has nothing worth reading here). The fallback below
                    # clears every capable device to its explicit setpoint.
                    enforcer_name = None
                    current_enforcer = None
                    dwell_remaining = 0

                    if enforcers:
                        logger.debug(
                            "Step %d: no eligible zero-exchange enforcer candidates; "
                            "all capable devices cleared.",
                            step.t,
                        )

            # Apply the selected enforcer to the step's devices.
            stops_load_balancing = (
                enforcer_name is not None and enforcers[enforcer_name].stops_load_balancing
            )

            for name, sp in step.devices.items():
                # Both capabilities are evaluated for every device; they are
                # orthogonal and an EV may declare either or both.
                updates: dict = {}
                is_enforcer = name == enforcer_name
                if name in enforcers:
                    updates["zero_exchange_active"] = is_enforcer
                if name in connected:
                    # Suppressed while this EV or a battery is the enforcer;
                    # see ARB-02 in
                    # mimirheim/docs/specs/closed-loop-enforcer.md.
                    updates["loadbalance_active"] = (
                        connected[name]
                        and not is_enforcer
                        and not stops_load_balancing
                    )
                updated_devices[name] = (
                    DeviceSetpoint(**{**sp.model_dump(), **updates}) if updates else sp
                )

        new_schedule.append(
            ScheduleStep(
                t=step.t,
                grid_import_kw=step.grid_import_kw,
                grid_export_kw=step.grid_export_kw,
                devices=updated_devices,
            )
        )

    # Use model_copy so that any future fields added to SolveResult are
    # carried through automatically. Constructing SolveResult(...) explicitly
    # would silently drop any field not listed here — a bug that has already
    # affected deferrable_recommended_starts once.
    return result.model_copy(update={"schedule": new_schedule})
