"""Pure bookkeeping for the stored grid energy tax refund.

Some suppliers do not charge energy tax on grid electricity that was only
stored in a home battery and then fed back to the grid through the same
connection. This module holds the plain-Python rules behind that credit:

- the measured grid-origin reading type and its invalid sentinel;
- how a measured reading becomes the starting pool of a solve;
- the reference rule that tracks the grid-origin pool per quarter and decides
  which exported energy is eligible for the credit;
- the split of a quarter's grid-attributed energy over several batteries;
- the efficiency bounds the pool uses;
- the reference pass over a planned schedule that produces the reported
  refund.

The reference rule is deliberately stricter than the solver's planning model:
battery energy used in the house drains the grid-origin pool before any of it
can be exported for credit. It is used for the refund mimirheim reports, and
the README documents it as the rule an external counter should apply. See
IMPLEMENTATION_DETAILS §8, subsection "Stored grid energy tax refund".

This module performs no I/O and does not log. It does not build solver
variables or constraints; the battery device and ``build_and_solve`` do that.
"""

from datetime import datetime, timedelta
from enum import Enum
import math
import re
from typing import NamedTuple

from pydantic import BaseModel, ConfigDict, Field, field_validator

from mimirheim.config.schema import BatteryConfig, EfficiencyBreakpoint, EfficiencySegment
from mimirheim.core.bundle import StoredEnergyAccounting

# ISO 8601 date-time with a mandatory offset: YYYY-MM-DDTHH:MM[:SS[.fff]] then
# Z or +HH:MM. datetime.fromisoformat alone accepts any separator between date
# and time, so the text is checked first.
_ISO_8601_WITH_OFFSET = re.compile(
    r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(:\d{2}(\.\d{1,6})?)?(Z|[+-](?:[01]\d|2[0-3]):[0-5]\d)"
)

# A reading timestamped further than this beyond the current time is treated as
# invalid. Absorbs small clock differences between the counter and mimirheim.
_FUTURE_SKEW = timedelta(minutes=1)


class GridOriginReading(BaseModel):
    """A measured amount of grid-origin energy stored in one battery.

    Attributes:
        kwh: Grid-origin energy in the battery, in kWh. Finite and >= 0.
        ts: End of the last quarter the external counter included. Must carry
            a timezone.
    """

    model_config = ConfigDict(extra="forbid")

    kwh: float = Field(ge=0.0, allow_inf_nan=False)
    ts: datetime

    @field_validator("ts", mode="before")
    @classmethod
    def _require_iso_string(cls, value: object) -> object:
        """Accept only ISO 8601 strings or datetimes, not epoch numbers.

        Pydantic would otherwise read a number, or a numeric string, as Unix
        time, which a counter publishing the wrong field could produce
        silently. Strings are parsed here with ``datetime.fromisoformat`` so
        only ISO 8601 text gets through.
        """
        if isinstance(value, datetime):
            return value
        if not isinstance(value, str) or not _ISO_8601_WITH_OFFSET.fullmatch(value):
            raise ValueError("ts must be an ISO 8601 string with a timezone")
        try:
            return datetime.fromisoformat(value)
        except ValueError as exc:
            raise ValueError(f"ts is not ISO 8601: {value!r}") from exc

    @field_validator("ts")
    @classmethod
    def _require_timezone(cls, value: datetime) -> datetime:
        """Reject naive timestamps; their instant is ambiguous."""
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("ts must include a timezone offset")
        return value


class InvalidReading(Enum):
    """Sentinel type for a grid-origin message that could not be used."""

    INVALID = "invalid"


INVALID_READING = InvalidReading.INVALID
"""Stored in place of a reading when a message fails validation.

It replaces any earlier valid reading, so a malformed message can never leave
an outdated pool in place.
"""


def efficiency_minima(config: BatteryConfig) -> tuple[float, float]:
    """Return the lowest charge and discharge efficiency of a battery.

    The grid-origin pool gains energy at the lowest charge efficiency and loses
    it at the lowest discharge efficiency, so it never claims more stored grid
    energy than any operating point could have delivered. Breakpoints at zero
    power are ignored: they never carry power.

    Args:
        config: Battery configuration with either segments or curves per
            direction.

    Returns:
        ``(eta_charge_min, eta_discharge_min)``, each in (0, 1].
    """

    def _minimum(
        segments: list[EfficiencySegment] | None,
        curve: list[EfficiencyBreakpoint] | None,
    ) -> float:
        if segments is not None:
            return min(seg.efficiency for seg in segments)
        assert curve is not None  # guaranteed by BatteryConfig validation
        return min(bp.efficiency for bp in curve if bp.power_kw > 0.0)

    return (
        _minimum(config.charge_segments, config.charge_efficiency_curve),
        _minimum(config.discharge_segments, config.discharge_efficiency_curve),
    )


def max_discharge_kw(config: BatteryConfig) -> float:
    """Return the maximum AC discharge power of a battery in kW.

    The sum of the discharge segment limits, or the last breakpoint of the
    discharge curve. Derating can only lower the real limit, so using this
    value overestimates what the battery could have discharged, which keeps
    the stale-reading reduction conservative.

    Args:
        config: Battery configuration.

    Returns:
        Maximum discharge power in kW.
    """
    if config.discharge_segments is not None:
        return sum(seg.power_max_kw for seg in config.discharge_segments)
    assert config.discharge_efficiency_curve is not None
    return config.discharge_efficiency_curve[-1].power_kw


def starting_pool_kwh(
    reading: GridOriginReading | InvalidReading | None,
    slot_start_utc: datetime,
    now_utc: datetime,
    soc_kwh: float,
    max_discharge_kw: float,
    eta_discharge_min: float,
) -> tuple[float, str | None]:
    """Turn the latest measured reading into the starting pool of a solve.

    Rules, in order:

    1. No reading gives 0 (reason ``"missing"``); an invalid one gives 0
       (``"invalid"``).
    2. A timestamp more than one minute after ``now_utc`` gives 0
       (``"future"``).
    3. A timestamp before the slot start is reduced by the most the battery
       could have discharged since then: ``max_discharge_kw`` for the unobserved
       hours, divided by the lowest discharge efficiency, floored at 0
       (``"stale"``). Energy exported while the counter was silent is therefore
       never claimed twice.
    4. The result is capped at the measured SOC (``"clipped"`` when the cap
       applied; this reason takes precedence over ``"stale"``).

    Args:
        reading: Latest stored reading, the invalid sentinel, or None when no
            message has arrived.
        slot_start_utc: Start of the 15-minute slot of this solve.
        now_utc: Current time, used only for the future check.
        soc_kwh: Measured state of charge in kWh.
        max_discharge_kw: Maximum AC discharge power of the battery in kW.
        eta_discharge_min: Lowest discharge efficiency of the battery.

    Returns:
        ``(pool_kwh, reason)``. ``reason`` is None when the reading was used
        unchanged, otherwise a short word for the caller to log.
    """
    if reading is None:
        return 0.0, "missing"
    if reading is INVALID_READING:
        return 0.0, "invalid"
    assert isinstance(reading, GridOriginReading)
    if reading.ts > now_utc + _FUTURE_SKEW:
        return 0.0, "future"

    pool = reading.kwh
    reason: str | None = None
    if reading.ts < slot_start_utc:
        unobserved_h = (slot_start_utc - reading.ts).total_seconds() / 3600.0
        pool = max(0.0, pool - max_discharge_kw * unobserved_h / eta_discharge_min)
        reason = "stale"
    if pool > soc_kwh:
        pool = max(0.0, soc_kwh)
        reason = "clipped"
    return pool, reason


def reference_pool_step(
    pool_kwh: float,
    grid_in_kwh: float,
    grid_out_kwh: float,
    discharge_kwh: float,
    soc_after_kwh: float,
    eta_charge_min: float,
    eta_discharge_min: float,
) -> tuple[float, float]:
    """Advance one battery's grid-origin pool by one interval.

    Order within the interval:

    1. House use: discharge not attributed to export
       (``discharge_kwh - grid_out_kwh``) drains the pool first, at the lowest
       discharge efficiency.
    2. Export: the eligible part of ``grid_out_kwh`` is what the remaining
       pool can deliver at the lowest discharge efficiency.
    3. Charge: grid-attributed charge adds ``grid_in_kwh * eta_charge_min``.
    4. The pool is capped at the state of charge after the interval and
       floored at 0.

    Args:
        pool_kwh: Grid-origin pool at the start of the interval, in kWh.
        grid_in_kwh: AC charge energy attributed to grid import in this
            interval, in kWh (see ``allocate``).
        grid_out_kwh: AC discharge energy attributed to grid export in this
            interval, in kWh (see ``allocate``).
        discharge_kwh: Total AC discharge energy of the battery in this
            interval, in kWh.
        soc_after_kwh: State of charge at the end of the interval, in kWh.
        eta_charge_min: Lowest charge efficiency of the battery.
        eta_discharge_min: Lowest discharge efficiency of the battery.

    Returns:
        ``(new_pool_kwh, eligible_export_kwh)``. The eligible export is the AC
        energy that qualifies for the credit.
    """
    pool = pool_kwh
    house_kwh = max(0.0, discharge_kwh - grid_out_kwh)
    pool = max(0.0, pool - house_kwh / eta_discharge_min)
    eligible = min(max(0.0, grid_out_kwh), pool * eta_discharge_min)
    pool = max(0.0, pool - eligible / eta_discharge_min)
    pool += max(0.0, grid_in_kwh) * eta_charge_min
    pool = max(0.0, min(pool, soc_after_kwh))
    return pool, eligible


def allocate(total: float, parts: list[float]) -> list[float]:
    """Split ``total`` over batteries in proportion to their ``parts``.

    Used for a quarter's grid-attributed charge (``min(import, sum charge)``
    split by each battery's charge) and export (``min(export, sum discharge)``
    split by each battery's discharge).

    Args:
        total: Energy to split, in kWh. Negative values are treated as 0.
        parts: Each battery's own flow in the same interval, in kWh.

    Returns:
        One share per entry of ``parts``. All zeros when the parts sum to 0
        or ``total`` is not positive.
    """
    denominator = sum(max(0.0, p) for p in parts)
    if total <= 0.0 or denominator <= 0.0 or not math.isfinite(denominator):
        return [0.0 for _ in parts]
    return [total * max(0.0, p) / denominator for p in parts]


class BatteryFlows(NamedTuple):
    """Planned flows of one flagged battery, as input to ``reference_accounting``.

    Attributes:
        pool0_kwh: Starting grid-origin pool in kWh, already capped at the SOC.
        charge_kwh: AC charge energy per step in kWh.
        discharge_kwh: AC discharge energy per step in kWh.
        soc_after_kwh: State of charge at the end of each step in kWh.
        eta_charge_min: Lowest charge efficiency of the battery.
        eta_discharge_min: Lowest discharge efficiency of the battery.
    """

    pool0_kwh: float
    charge_kwh: list[float]
    discharge_kwh: list[float]
    soc_after_kwh: list[float]
    eta_charge_min: float
    eta_discharge_min: float


def reference_accounting(
    rate_eur_per_kwh: float,
    import_kwh: list[float],
    export_kwh: list[float],
    batteries: dict[str, BatteryFlows],
) -> StoredEnergyAccounting:
    """Apply the reference rule to a planned schedule and price the refund.

    Per step, the grid-attributed charge ``min(import, sum of charge)`` and the
    grid-attributed export ``min(export, sum of discharge)`` are split over the
    flagged batteries with ``allocate``. Each battery's pool then advances with
    ``reference_pool_step``. The result depends only on the planned flows, so
    it is the same for any way the solver split its own attribution variables.

    Args:
        rate_eur_per_kwh: Refund per eligible exported kWh, in EUR.
        import_kwh: Grid import energy per step in kWh.
        export_kwh: Grid export energy per step in kWh.
        batteries: Planned flows per flagged battery, each list aligned with
            ``import_kwh``.

    Returns:
        The reported accounting, with per-step and total refund.
    """
    names = list(batteries)
    pools = {name: batteries[name].pool0_kwh for name in names}
    pool_kwh: dict[str, list[float]] = {name: [] for name in names}
    eligible_kwh: dict[str, list[float]] = {name: [] for name in names}
    refund_per_step: list[float] = []

    for t, (imp, exp) in enumerate(zip(import_kwh, export_kwh, strict=True)):
        charges = [batteries[name].charge_kwh[t] for name in names]
        discharges = [batteries[name].discharge_kwh[t] for name in names]
        in_shares = allocate(min(imp, sum(max(0.0, c) for c in charges)), charges)
        out_shares = allocate(min(exp, sum(max(0.0, d) for d in discharges)), discharges)
        step_eligible = 0.0
        for i, name in enumerate(names):
            flows = batteries[name]
            pools[name], eligible = reference_pool_step(
                pools[name],
                in_shares[i],
                out_shares[i],
                max(0.0, discharges[i]),
                flows.soc_after_kwh[t],
                flows.eta_charge_min,
                flows.eta_discharge_min,
            )
            pool_kwh[name].append(pools[name])
            eligible_kwh[name].append(eligible)
            step_eligible += eligible
        refund_per_step.append(rate_eur_per_kwh * step_eligible)

    return StoredEnergyAccounting(
        rate_eur_per_kwh=rate_eur_per_kwh,
        refund_eur=sum(refund_per_step),
        refund_eur_per_step=refund_per_step,
        pool_kwh=pool_kwh,
        eligible_export_kwh=eligible_kwh,
    )
