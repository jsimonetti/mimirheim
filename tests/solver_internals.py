"""Reads solver values that are never published, for the validator rules that need them.

Some rules cannot be checked from the published schedule. A combined heat pump
publishes its total power, not how much of it heats water. A hybrid inverter
publishes its power on the AC side, not what its panels and battery do. The
maintainer has approved reading these from the solver, in test code only.

This is the only place that does so. ``_QUANTITIES`` names each value and says
how to read it from the device object. After a refactor of the devices only
that table changes; a renamed variable or method fails here with an error, and
a device that is no longer seen fails in ``Case.internal``.

The product code is not aware of this. The devices are recorded as they add
their constraints, and the values are read after the solve has finished.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from typing import Any
from unittest.mock import patch

from mimirheim.config.schema import MimirheimConfig
from mimirheim.core.bundle import SolveBundle, SolveResult
from mimirheim.core.model_builder import build_and_solve
from mimirheim.devices.combi_heat_pump import CombiHeatPumpDevice
from mimirheim.devices.hybrid_inverter import HybridInverterDevice

type Internals = dict[tuple[str, str], Sequence[float]]

# Per device class: the name of each value, and the solver expression for it in
# one step. All are in kW. Hybrid inverter values are at the DC bus.
_QUANTITIES: dict[type, dict[str, Callable[[Any, int], Any]]] = {
    CombiHeatPumpDevice: {
        "hot_water_kw": lambda device, t: device.config.elec_power_kw * device._dhw_mode[t],
        "space_heating_kw": lambda device, t: device.config.elec_power_kw * device._sh_mode[t],
    },
    HybridInverterDevice: {
        "pv_kw": lambda device, t: device.pv_dc[t],
        "charge_kw": lambda device, t: device.bat_charge_dc[t],
        "discharge_kw": lambda device, t: device.bat_discharge_dc[t],
    },
}


def solve_with_internals(
    bundle: SolveBundle, config: MimirheimConfig
) -> tuple[SolveResult, Internals]:
    """Run ``build_and_solve`` and also return the unpublished values."""
    return call_with_internals(lambda: build_and_solve(bundle, config))


def call_with_internals(solve: Callable[[], SolveResult]) -> tuple[SolveResult, Internals]:
    """Call ``solve``, which must solve one household, and also return the unpublished values.

    Returns:
        The unchanged result, and the values by device name and quantity, with
        one number per step. There are no values when there is no schedule.
    """
    with _recorded_devices() as devices:
        result = solve()
    if not result.schedule or not devices:
        return result, {}
    # When a limit cannot be kept, a second model gives the schedule.
    _, last = devices[-1]
    return result, {
        (device.name, quantity): [ctx.solver.var_value(read(device, t)) for t in ctx.T]
        for device, ctx in devices
        if ctx is last
        for quantity, read in _QUANTITIES[type(device)].items()
    }


@contextmanager
def _recorded_devices() -> Iterator[list[tuple[Any, Any]]]:
    """Collect each device in ``_QUANTITIES`` and its solve context while the block runs."""
    seen: list[tuple[Any, Any]] = []

    def recording(original: Callable[..., None]) -> Callable[..., None]:
        def add_constraints(device: Any, ctx: Any, *args: Any, **kwargs: Any) -> None:
            seen.append((device, ctx))
            original(device, ctx, *args, **kwargs)

        return add_constraints

    patches = [
        patch.object(cls, "add_constraints", recording(cls.add_constraints))  # type: ignore[attr-defined]
        for cls in _QUANTITIES
    ]
    for p in patches:
        p.start()
    try:
        yield seen
    finally:
        for p in patches:
            p.stop()
