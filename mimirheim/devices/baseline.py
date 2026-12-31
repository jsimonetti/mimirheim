"""The baseline of devices that turn electricity into heat.

Shared by the ``baseline_power_kw`` methods of the boiler and both heat pump
types. The baselines of a car and of a deferrable load depend on a charge or a
power profile, and are in the modules of those devices.

This module does not decide how much heat is needed. It takes the electricity
of the solved plan as it is.
"""

from collections.abc import Callable
from typing import Any

from mimirheim.core.context import ModelContext


def from_first_step(
    ctx: ModelContext, net_power: Callable[[int], Any], most_kw: float
) -> list[float]:
    """Return the power of a device that does not wait for a better price.

    It uses as much electricity as in the plan, from the first step on, at the
    highest power it can draw. The last step can be partial.

    Args:
        ctx: The context of a solve that found a schedule.
        net_power: The ``net_power`` method of the device, negative when it
            draws power.
        most_kw: The most that the device can draw, in kW. The plan never
            exceeds it, so all electricity fits within the horizon.

    Returns:
        The power per step in kW, zero or negative.
    """
    left_kwh = -sum(ctx.solver.var_value(net_power(t)) for t in ctx.T) * ctx.dt
    power = []
    for _ in ctx.T:
        used_kwh = min(max(left_kwh, 0.0), most_kw * ctx.dt)
        power.append(-used_kwh / ctx.dt)
        left_kwh -= used_kwh
    return power
