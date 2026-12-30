"""The solver's naive baseline for flexible loads, read from dump pairs.

The solver's ``naive_cost_eur`` runs flexible loads the way they would run
without mimirheim (``baseline_power_kw`` in ``mimirheim/devices/ev.py`` and
``deferrable_load.py``):
a plugged-in charge-only EV charges at full power (derated if configured) from
the first step until it holds the energy the plan gives it, and a deferrable load the solver scheduled
runs from the first step of its window. This module computes the same load per
step from a dump pair, for every report that shows the baseline.

A single plan is not the whole story for the household view's "today", which
stitches the quarter hours already past from the first step of each earlier
plan. Every plan's baseline starts its car and its scheduled loads afresh, so
stitching those would make the naive car charge whenever the real one did and
the naive dishwasher run whenever the real one ran. ``naive_overrides`` follows
one naive car per plug-in session across the earlier plans instead. Deferrable
loads are left as planned in earlier quarters (see ``naive_overrides``).

What this module does not do:
    - Read files, render anything, or import from ``mimirheim``.
    - Price the load. Callers add it to base load before the import/export
      split, as the solver does.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any


@dataclass
class Overrides:
    """Replacements for one plan's own naive flexible load.

    Attributes:
        ev_needed: Per charge-only EV, the cell energy in kWh the naive car
            still takes from the plan's first step, instead of the energy the
            plan itself gives the car.
        ev_soc: Per charge-only EV, the naive car's own SOC in kWh at the
            plan's first step, instead of the real car's. It sets where charge
            derating starts.
    """

    ev_needed: dict[str, float] = field(default_factory=dict)
    ev_soc: dict[str, float] = field(default_factory=dict)


def ev_full_rate(charger: dict[str, Any], soc_kwh: float, step_h: float) -> tuple[float, float]:
    """A charger at full power for one step, derated if configured.

    The same rule as the solver's naive baseline (``mimirheim.devices.ev``'s
    ``charge_derate_line`` and ``max_charge_energy_kwh``): with
    ``reduce_charge_above_soc_kwh`` set, the power falls linearly from full
    power at that SOC to ``reduce_charge_min_kw`` at ``capacity_kwh``,
    evaluated at the start-of-step SOC. The power fills the
    highest-efficiency segments first.

    Args:
        charger: The charger's config from the dump.
        soc_kwh: The car's SOC in kWh at the start of the step.
        step_h: Step length in hours.

    Returns:
        The AC draw in kW, and the cell energy in kWh that adds in one step at
        that power.
    """
    segments = charger.get("charge_segments") or []
    full_kw = sum(float(seg["power_max_kw"]) for seg in segments)
    kw = full_kw
    above = charger.get("reduce_charge_above_soc_kwh")
    floor = charger.get("reduce_charge_min_kw")
    capacity = charger.get("capacity_kwh")
    if above is not None and floor is not None and capacity is not None:
        slope = (float(floor) - full_kw) / (float(capacity) - float(above))
        kw = min(full_kw, max(0.0, slope * (soc_kwh - float(above)) + full_kw))
    remaining = kw
    stored = 0.0
    for seg in sorted(segments, key=lambda seg: float(seg["efficiency"]), reverse=True):
        seg_kw = min(float(seg["power_max_kw"]), max(remaining, 0.0))
        stored += seg_kw * float(seg["efficiency"]) * step_h
        remaining -= seg_kw
    return kw, stored


def naive_flexible_kw(
    inp: dict[str, Any],
    schedule: list[dict[str, Any]],
    step_h: float,
    starts: dict[str, Any],
    overrides: Overrides | None = None,
) -> list[float]:
    """AC power per step that flexible loads draw in the solver's naive baseline.

    Without ``overrides`` this is the solver's own rule for one plan:

    - A plugged-in charge-only EV charges at full power from the first step
      until its cell holds what the plan's last step holds. Charge derating
      caps each step at its start-of-step SOC (``ev_full_rate``).
    - A deferrable load with a recommended start (``starts``) runs its
      ``power_profile`` from the first step of its window.
    - Any other deferrable load draws what the plan draws.

    Args:
        inp: The input dump of the plan.
        schedule: The plan's steps, or a slice starting at its first step.
        step_h: Step length in hours.
        starts: The plan's ``deferrable_recommended_starts``.
        overrides: Replacements from ``naive_overrides``, or None.

    Returns:
        Power in kW per step, never negative.
    """
    over = overrides or Overrides()
    cfg = inp.get("config") or {}
    chargers = cfg.get("ev_chargers") or {}
    load = [0.0] * len(schedule)
    if not schedule:
        return load
    last = schedule[-1].get("devices") or {}
    for name, ev in (inp.get("ev_inputs") or {}).items():
        c = chargers.get(name)
        end = (last.get(name) or {}).get("soc_kwh")
        if not ev.get("available") or c is None or end is None or c.get("discharge_segments"):
            continue
        needed = over.ev_needed.get(name, float(end) - float(ev["soc_kwh"]))
        soc = over.ev_soc.get(name, float(ev["soc_kwh"]))
        for t in range(len(schedule)):
            kw, per_step = ev_full_rate(c, soc, step_h)
            # A remainder this small is solver rounding, not energy to deliver.
            if needed <= 1e-9 or per_step <= 0.0:
                break
            share = min(1.0, needed / per_step)
            load[t] += kw * share
            needed -= per_step * share
            soc += per_step * share

    loads = cfg.get("deferrable_loads") or {}
    windows = inp.get("deferrable_windows") or {}
    solve = parse_utc(inp.get("solve_time_utc"))
    for name in _deferrable_names(schedule):
        earliest = parse_utc((windows.get(name) or {}).get("earliest"))
        c = loads.get(name)
        if name in starts and c is not None and earliest is not None and solve is not None:
            first = _first_step(earliest, solve, step_h)
            for i, kw in enumerate(c.get("power_profile") or []):
                if first + i < len(load):
                    load[first + i] += float(kw)
            continue
        for t, kw in enumerate(_planned_draw(schedule, name)):
            load[t] += kw
    return load


def naive_overrides(
    history: list[tuple[dict[str, Any], dict[str, Any], dict[str, Any]]],
    inp: dict[str, Any],
    out: dict[str, Any],
    step_h: float,
    breaks: list[set[str]] | None = None,
) -> tuple[list[Overrides], Overrides]:
    """Naive flexible loads that carry across a run of consecutive plans.

    Each EV: one naive car per plug-in session. From plug-in it charges at
    full power until it holds what the real car has taken so far plus what the
    latest plan still gives it. It keeps charging through a gap between dumps,
    for as long as the gap lasts. Charge derating follows the naive car's own
    SOC, not the real car's. Unplugging ends the session. The charger
    config of each plan sets that plan's rate.

    Deferrable loads are not tracked across plans. Earlier quarters draw
    them as planned, so the saving of a shifted run leaves "today" once the
    solver no longer has a recommended start for it: which window a run
    belonged to cannot be told reliably from the dumps.

    Args:
        history: Earlier plans in time order, as ``(step, inp, out)`` with
            ``step`` that plan's first step. Each is assumed to be what
            happened in its quarter hour.
        inp: The current plan's input dump.
        out: The current plan's output dump.
        step_h: Step length in hours.
        breaks: Per entry of ``history``, then one for the current plan, the
            EVs seen unplugged since the entry before it in dumps that are not
            part of ``history`` (an older dump of the same quarter). Each
            ends that EV's session before the entry. None means no breaks.

    Returns:
        One ``Overrides`` per entry of ``history``, for that entry's first
        step alone, and one for the current plan's whole schedule.
    """
    plans = [(pinp, pout) for _, pinp, pout in history] + [(inp, out)]
    real: dict[str, float] = {}
    naive: dict[str, float] = {}

    def owed(plan_inp: dict[str, Any], plan_out: dict[str, Any], name: str) -> float | None:
        ev = (plan_inp.get("ev_inputs") or {}).get(name)
        sched = plan_out.get("schedule") or []
        end = ((sched[-1].get("devices") or {}).get(name) or {}).get("soc_kwh") if sched else None
        if not ev or not ev.get("available") or end is None:
            real[name] = naive[name] = 0.0
            return None
        remaining = max(0.0, float(end) - float(ev["soc_kwh"]))
        return max(0.0, real.get(name, 0.0) + remaining - naive.get(name, 0.0))

    times = [parse_utc(pinp.get("solve_time_utc")) for pinp, _ in plans]
    cuts = breaks if breaks is not None else [set() for _ in plans]

    def restart(k: int) -> None:
        for name in cuts[k]:
            real[name] = naive[name] = 0.0

    per_quarter = []
    for k, (step, pinp, pout) in enumerate(history):
        restart(k)
        # Quarters until the next dump: the naive car charges through a gap.
        here, there = times[k], times[k + 1]
        gap = 1
        if here is not None and there is not None:
            gap = max(1, round((there - here) / timedelta(hours=step_h)))
        next_ev = (plans[k + 1][0].get("ev_inputs") or {})
        chargers = (pinp.get("config") or {}).get("ev_chargers") or {}
        needed: dict[str, float] = {}
        socs: dict[str, float] = {}
        for name, c in chargers.items():
            if c.get("discharge_segments"):
                continue
            due = owed(pinp, pout, name)
            if due is None:
                continue
            needed[name] = due
            before = float(pinp["ev_inputs"][name]["soc_kwh"])
            # The naive car's own SOC: the session's start plus what it took.
            socs[name] = soc = before - real.get(name, 0.0) + naive.get(name, 0.0)
            taken = 0.0
            for _ in range(gap):
                if due - taken <= 1e-9:
                    break
                step_kwh = min(due - taken, ev_full_rate(c, soc, step_h)[1])
                if step_kwh <= 0.0:
                    break
                taken += step_kwh
                soc += step_kwh
            naive[name] = naive.get(name, 0.0) + taken
            after = _num(((step.get("devices") or {}).get(name) or {}).get("soc_kwh"), before)
            if gap > 1 and (next_ev.get(name) or {}).get("available"):
                # Over a gap only the next reading tells what the car took.
                after = _num(next_ev[name].get("soc_kwh"), after)
            real[name] = real.get(name, 0.0) + max(0.0, after - before)
        per_quarter.append(Overrides(needed, socs))

    current = Overrides()
    restart(len(history))
    for name, c in ((inp.get("config") or {}).get("ev_chargers") or {}).items():
        if c.get("discharge_segments"):
            continue
        due = owed(inp, out, name)
        if due is not None:
            current.ev_needed[name] = due
            current.ev_soc[name] = (
                float(inp["ev_inputs"][name]["soc_kwh"]) - real.get(name, 0.0) + naive.get(name, 0.0)
            )
    return per_quarter, current


def parse_utc(value: Any) -> datetime | None:
    """An ISO 8601 timestamp from a dump as an aware UTC datetime, or None."""
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed.astimezone(UTC) if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def _first_step(earliest: datetime, solve: datetime, step_h: float) -> int:
    """The first step that begins at or after a window's earliest moment, never
    before the first, with the solver's rule (``first_start_step`` in
    ``mimirheim/devices/deferrable_load.py``)."""
    return max(0, math.ceil((earliest - solve).total_seconds() / 3600.0 / step_h - 1e-9))


def _deferrable_names(schedule: list[dict[str, Any]]) -> set[str]:
    """Names of the deferrable loads that appear in ``schedule``."""
    return {
        name
        for step in schedule
        for name, sp in (step.get("devices") or {}).items()
        if (sp or {}).get("type") == "deferrable_load"
    }


def _planned_draw(schedule: list[dict[str, Any]], name: str) -> list[float]:
    """A deferrable load's draw per step in the plan, in kW (positive)."""
    return [
        max(0.0, -_num(((step.get("devices") or {}).get(name) or {}).get("kw")))
        for step in schedule
    ]


def _num(value: Any, default: float = 0.0) -> float:
    """A dump value as a float, or ``default`` when missing or unreadable."""
    try:
        return float(value)
    except (TypeError, ValueError):
        return default
