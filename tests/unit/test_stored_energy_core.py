"""Tests for mimirheim.core.stored_energy (pure grid-origin pool bookkeeping)."""

from datetime import UTC, datetime, timedelta, timezone

import pytest
from pydantic import ValidationError

from mimirheim.config.schema import BatteryConfig
from mimirheim.core.stored_energy import (
    INVALID_READING,
    GridOriginReading,
    InvalidReading,
    allocate,
    efficiency_minima,
    max_discharge_kw,
    reference_pool_step,
    starting_pool_kwh,
)

SLOT = datetime(2027, 1, 5, 12, 0, tzinfo=UTC)


def _reading(kwh: float, ts: datetime) -> GridOriginReading:
    return GridOriginReading(kwh=kwh, ts=ts)


# --- GridOriginReading ------------------------------------------------------


def test_reading_requires_timezone() -> None:
    with pytest.raises(ValidationError):
        GridOriginReading(kwh=1.0, ts=datetime(2027, 1, 5, 12, 0))


@pytest.mark.parametrize("bad", [-0.1, float("nan"), float("inf")])
def test_reading_rejects_negative_and_non_finite(bad: float) -> None:
    with pytest.raises(ValidationError):
        GridOriginReading(kwh=bad, ts=SLOT)


def test_reading_rejects_extra_keys() -> None:
    with pytest.raises(ValidationError):
        GridOriginReading.model_validate({"kwh": 1.0, "ts": SLOT, "x": 1})


# --- efficiency_minima ----------------------------------------------------------


def test_efficiency_minima_segments() -> None:
    cfg = BatteryConfig(
        capacity_kwh=10.0,
        charge_segments=[
            {"power_max_kw": 2.0, "efficiency": 0.97},
            {"power_max_kw": 3.0, "efficiency": 0.92},
        ],
        discharge_segments=[{"power_max_kw": 5.0, "efficiency": 0.95}],
    )
    assert efficiency_minima(cfg) == (0.92, 0.95)


def test_efficiency_minima_curve_ignores_zero_power_breakpoint() -> None:
    cfg = BatteryConfig(
        capacity_kwh=10.0,
        charge_efficiency_curve=[
            {"power_kw": 0.0, "efficiency": 0.10},
            {"power_kw": 2.0, "efficiency": 0.96},
            {"power_kw": 5.0, "efficiency": 0.93},
        ],
        discharge_efficiency_curve=[
            {"power_kw": 0.0, "efficiency": 0.20},
            {"power_kw": 5.0, "efficiency": 0.94},
        ],
    )
    assert efficiency_minima(cfg) == (0.93, 0.94)


# --- starting_pool_kwh --------------------------------------------------------


def _start(
    reading: GridOriginReading | InvalidReading | None,
    soc: float = 10.0,
    now: datetime | None = None,
) -> tuple[float, str | None]:
    return starting_pool_kwh(
        reading,
        slot_start_utc=SLOT,
        now_utc=now or SLOT + timedelta(minutes=1),
        soc_kwh=soc,
        max_discharge_kw=4.0,
        eta_discharge_min=1.0,
    )


def test_missing_reading_gives_zero() -> None:
    assert _start(None) == (0.0, "missing")


def test_invalid_reading_gives_zero() -> None:
    assert _start(INVALID_READING) == (0.0, "invalid")


def test_fresh_reading_used_unchanged() -> None:
    assert _start(_reading(3.0, SLOT)) == (3.0, None)


def test_fresh_reading_in_other_timezone() -> None:
    cet = timezone(timedelta(hours=1))
    assert _start(_reading(3.0, SLOT.astimezone(cet))) == (3.0, None)


def test_future_reading_gives_zero() -> None:
    assert _start(_reading(3.0, SLOT + timedelta(minutes=5))) == (0.0, "future")


def test_small_clock_skew_is_tolerated() -> None:
    assert _start(_reading(3.0, SLOT + timedelta(minutes=1, seconds=30))) == (3.0, None)


def test_stale_reading_already_exported_gives_zero() -> None:
    # Pool 1 kWh at 11:45; a 4 kW battery can export 1 kWh by 12:00.
    pool, reason = _start(_reading(1.0, SLOT - timedelta(minutes=15)), soc=1.0)
    assert pool == pytest.approx(0.0)
    assert reason == "stale"


def test_stale_reading_partially_reduced_with_efficiency() -> None:
    pool, reason = starting_pool_kwh(
        _reading(5.0, SLOT - timedelta(minutes=15)),
        slot_start_utc=SLOT,
        now_utc=SLOT,
        soc_kwh=10.0,
        max_discharge_kw=2.0,
        eta_discharge_min=0.5,
    )
    # 2 kW for 0.25 h at efficiency 0.5 drains 1 kWh from the cells.
    assert pool == pytest.approx(4.0)
    assert reason == "stale"


def test_pool_clipped_to_soc() -> None:
    assert _start(_reading(8.0, SLOT), soc=3.0) == (3.0, "clipped")


# --- reference_pool_step ------------------------------------------------------


def _step(
    pool: float,
    gin: float = 0.0,
    gout: float = 0.0,
    dis: float = 0.0,
    soc: float = 100.0,
    ec: float = 1.0,
    ed: float = 1.0,
) -> tuple[float, float]:
    return reference_pool_step(pool, gin, gout, dis, soc, ec, ed)


def test_charge_adds_at_lowest_charge_efficiency() -> None:
    assert _step(0.0, gin=2.0, ec=0.9) == (pytest.approx(1.8), 0.0)


def test_export_from_pool_is_eligible() -> None:
    assert _step(2.0, gout=1.0, dis=1.0) == (pytest.approx(1.0), pytest.approx(1.0))


def test_export_bounded_by_remaining_pool() -> None:
    pool, eligible = _step(0.1, gout=1.0, dis=1.0)
    assert eligible == pytest.approx(0.1)
    assert pool == pytest.approx(0.0)


def test_house_use_drains_pool_first() -> None:
    # 1 kWh discharged, 0.5 to the house and 0.5 exported, pool 0.6.
    pool, eligible = _step(0.6, gout=0.5, dis=1.0)
    assert eligible == pytest.approx(0.1)
    assert pool == pytest.approx(0.0)


def test_depleted_pool_gives_nothing() -> None:
    assert _step(0.0, gout=1.0, dis=1.0) == (0.0, 0.0)


def test_discharge_efficiency_applies_to_drain() -> None:
    pool, eligible = _step(1.0, gout=0.4, dis=0.4, ed=0.8)
    assert eligible == pytest.approx(0.4)
    assert pool == pytest.approx(0.5)


def test_pool_capped_at_soc_after() -> None:
    pool, _ = _step(5.0, gin=2.0, soc=4.0)
    assert pool == pytest.approx(4.0)


def test_review_counterexample_is_deterministic() -> None:
    # Pool 1 kWh, SOC 2 -> 1 kWh, 1 kWh (4 kW x 0.25 h) exported: 1 kWh eligible.
    pool, eligible = _step(1.0, gout=1.0, dis=1.0, soc=1.0)
    assert eligible == pytest.approx(1.0)
    assert pool == pytest.approx(0.0)


# --- allocate ---------------------------------------------------------------------


def test_allocate_proportional() -> None:
    assert allocate(1.0, [1.0, 3.0]) == [pytest.approx(0.25), pytest.approx(0.75)]


def test_allocate_zero_denominator() -> None:
    assert allocate(1.0, [0.0, 0.0]) == [0.0, 0.0]


def test_allocate_non_positive_total() -> None:
    assert allocate(0.0, [1.0, 1.0]) == [0.0, 0.0]


def test_allocate_import_plus_pv_into_two_batteries() -> None:
    # 1 kWh import + 1 kWh PV charge two batteries 1 kWh each: only 1 kWh is grid.
    shares = allocate(min(1.0, 2.0), [1.0, 1.0])
    assert sum(shares) == pytest.approx(1.0)


# --- review additions ----------------------------------------------------------


def test_stale_then_clipped_reports_clipped() -> None:
    # 5 kWh 15 min old, 4 kW drains 1 kWh -> 4 kWh, capped at SOC 2.
    assert _start(_reading(5.0, SLOT - timedelta(minutes=15)), soc=2.0) == (2.0, "clipped")


def test_future_boundary_exactly_one_minute_is_accepted() -> None:
    now = SLOT + timedelta(minutes=1)
    assert _start(_reading(3.0, now + timedelta(minutes=1)), now=now) == (3.0, None)


def test_future_boundary_just_beyond_is_rejected() -> None:
    now = SLOT + timedelta(minutes=1)
    late = now + timedelta(minutes=1, seconds=1)
    assert _start(_reading(3.0, late), now=now) == (0.0, "future")


def test_stale_over_depleted_floors_at_zero() -> None:
    assert _start(_reading(1.0, SLOT - timedelta(hours=2)), soc=5.0) == (0.0, "stale")


def test_negative_soc_floors_starting_pool() -> None:
    pool, _ = _start(_reading(1.0, SLOT), soc=-1.0)
    assert pool == 0.0


def test_negative_soc_floors_reference_pool() -> None:
    pool, _ = _step(1.0, gin=1.0, soc=-1.0)
    assert pool == 0.0


def test_house_use_drain_uses_discharge_efficiency() -> None:
    # 0.5 kWh house use at 0.8 drains 0.625 > 0.6 pool: nothing left to export.
    _, eligible = _step(0.6, gout=0.5, dis=1.0, ed=0.8)
    assert eligible == pytest.approx(0.0)


def test_export_ceiling_uses_discharge_efficiency() -> None:
    _, eligible = _step(0.1, gout=1.0, dis=1.0, ed=0.8)
    assert eligible == pytest.approx(0.08)


def test_max_discharge_kw_segments_and_curve() -> None:
    seg = BatteryConfig(
        capacity_kwh=10.0,
        charge_segments=[{"power_max_kw": 2.0, "efficiency": 0.95}],
        discharge_segments=[
            {"power_max_kw": 2.0, "efficiency": 0.95},
            {"power_max_kw": 1.5, "efficiency": 0.9},
        ],
    )
    curve = BatteryConfig(
        capacity_kwh=10.0,
        charge_efficiency_curve=[
            {"power_kw": 0.0, "efficiency": 0.9},
            {"power_kw": 3.0, "efficiency": 0.9},
        ],
        discharge_efficiency_curve=[
            {"power_kw": 0.0, "efficiency": 0.9},
            {"power_kw": 4.5, "efficiency": 0.9},
        ],
    )
    assert max_discharge_kw(seg) == pytest.approx(3.5)
    assert max_discharge_kw(curve) == pytest.approx(4.5)
