"""Helpers for the tests that use the validator in ``tests/validator``.

These call the code under test, which the validator itself must never do, so
they live outside its package:

- ``household`` and ``bundle`` build small inputs.
- ``schedule`` writes a schedule by hand, to show that a rule can fail.
- ``solve``, ``idle_version`` and ``arbitrated`` run the real code.
- ``check`` and ``assert_breaks`` validate a schedule written by hand.
- ``cost_violations`` and ``assert_costs_break`` do so for its costs only.

This module holds no rules and no expected values.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime, timedelta
from typing import Any

from mimirheim.config.schema import MimirheimConfig
from mimirheim.core.bundle import DeviceSetpoint, ScheduleStep, SolveBundle, SolveResult
from mimirheim.core.control_arbitration import assign_control_authority
from mimirheim.core.post_process import apply_gain_threshold
from tests.solver_internals import solve_with_internals
from tests.validator import Case, Violation, rule_ids, validate
from tests.validator.engine import STEP_HOURS

T0 = datetime(2026, 6, 1, 12, 0, tzinfo=UTC)


def household(**sections: Any) -> MimirheimConfig:
    """Return a configuration with a 10 kW connection and the given sections."""
    base: dict[str, Any] = {
        "mqtt": {"host": "localhost", "client_id": "test"},
        "grid": {"import_limit_kw": 10.0, "export_limit_kw": 10.0},
    }
    return MimirheimConfig.model_validate(base | sections)


def bundle(steps: int, **inputs: Any) -> SolveBundle:
    """Return solve inputs for ``steps`` steps, with zero load and PV by default.

    ``load`` and ``pv`` set the summed forecasts. A single number applies to
    every step. The other keywords are fields of ``SolveBundle``.
    """

    def series(value: Any) -> list[float]:
        return [value] * steps if isinstance(value, (int, float)) else list(value)

    base: dict[str, Any] = {
        "solve_time_utc": T0,
        "horizon_prices": series(inputs.pop("prices", 0.25)),
        "horizon_export_prices": series(inputs.pop("export_prices", 0.05)),
        "horizon_confidence": [1.0] * steps,
        "base_load_forecast": series(inputs.pop("load", 0.0)),
        "pv_forecast": series(inputs.pop("pv", 0.0)),
    }
    return SolveBundle.model_validate(base | inputs)


def schedule(
    grid: Sequence[float],
    devices: Mapping[str, tuple[str, Sequence[float], Sequence[float] | None]] | None = None,
    **fields: Any,
) -> SolveResult:
    """Return a result with a schedule written by hand.

    Args:
        grid: Grid power per step in kW. Positive is import, negative export.
        devices: Per device its type, its power per step in kW (positive is
            production) and, for storage, its state of charge in kWh at the
            end of each step.
        fields: Other fields of ``SolveResult``. By default, the recommended start of
            an appliance is its first step with power.
    """
    devices = devices or {}
    steps = [
        ScheduleStep(
            t=t,
            grid_import_kw=max(0.0, kw),
            grid_export_kw=max(0.0, -kw),
            devices={
                name: DeviceSetpoint(kw=power[t], type=kind, soc_kwh=soc[t] if soc else None)
                for name, (kind, power, soc) in devices.items()
            },
        )
        for t, kw in enumerate(grid)
    ]
    base: dict[str, Any] = {
        "strategy": "minimize_cost",
        "solve_time_utc": T0,
        "objective_value": 0.0,
        "solve_status": "optimal",
        "schedule": steps,
        "deferrable_recommended_starts": {
            name: T0 + timedelta(hours=STEP_HOURS * next(t for t, kw in enumerate(power) if kw))
            for name, (kind, power, _) in devices.items()
            if kind == "deferrable_load" and any(power)
        },
    }
    return SolveResult(**(base | fields))


def solve(config: MimirheimConfig, inputs: SolveBundle) -> Case:
    """Solve a household and return it ready for ``validate``."""
    result, internals = solve_with_internals(inputs, config)
    return Case(config=config, bundle=inputs, result=result, internals=internals)


def idle_version(case: Case) -> Case:
    """Return what is published when the gain of ``case`` is too small to act on.

    No gain reaches the threshold, so the outcome does not depend on the prices of
    the household. ``apply_gain_threshold`` returns the schedule unchanged when a
    deadline or a limit rules out idling, or when idling changes nothing. In that
    case the solved schedule is what is published, and what is validated.

    ``balanced`` never idles a plan that imports less, so its plans are idled as
    those of ``minimize_cost``. The returned case has the threshold and the
    strategy that were used.
    """
    config = case.config.model_copy(
        update={
            "objectives": case.config.objectives.model_copy(update={"min_dispatch_gain_eur": math.inf})
        }
    )
    inputs = case.bundle
    if inputs.strategy == "balanced":
        inputs = inputs.model_copy(update={"strategy": "minimize_cost"})
    return Case(
        config=config,
        bundle=inputs,
        result=apply_gain_threshold(case.result, inputs, config),
        internals=case.internals,
        solved=case.result,
    )


def arbitrated(case: Case) -> Case:
    """Return ``case`` with control authority assigned, as it is published."""
    return Case(
        config=case.config,
        bundle=case.bundle,
        result=assign_control_authority(case.result, case.bundle, case.config),
        internals=case.internals,
        solved=case.solved,
    )


def check(case: Case) -> list[Violation]:
    """Validate a schedule written by hand.

    The accounting rules are left out, because ``schedule`` reports no costs.
    """
    return validate(case, skip=("ACC",))


def assert_breaks(case: Case, rule: str, *, step: int | None, device: str | None = None) -> None:
    """Assert that ``case`` breaks ``rule``, first at ``step``, and no other rule."""
    violations = check(case)
    assert {v.rule for v in violations} == {rule}, "\n".join(map(str, violations))
    assert (violations[0].step, violations[0].device) == (step, device)


def cost_violations(case: Case) -> list[Violation]:
    """Validate only the reported costs. The other rules do not look at them."""
    return validate(case, skip={rule_id.split("-")[0] for rule_id in rule_ids()} - {"ACC"})


def assert_costs_break(case: Case, rule: str, *, step: int | None, field: str) -> None:
    """Assert that ``case`` breaks ``rule`` once, for the reported value ``field``."""
    violations = cost_violations(case)
    assert [(v.rule, v.step) for v in violations] == [(rule, step)], violations
    assert violations[0].message.startswith(field)
