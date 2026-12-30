"""Average discharge efficiency of a storage device.

Batteries and EV chargers describe their losses with segments or a curve. This
module reduces either to the one number that values stored energy, for the
``stored_energy`` method of the devices.

It does not build solver constraints. Those use the full segments or curve.
"""

from collections.abc import Sequence
from itertools import pairwise

from mimirheim.config.schema import EfficiencyBreakpoint, EfficiencySegment


def average_discharge_efficiency(
    segments: Sequence[EfficiencySegment] | None,
    curve: Sequence[EfficiencyBreakpoint] | None,
) -> float:
    """Return the average discharge efficiency of a storage device.

    Segments are weighted by their power. A curve is treated as segments: each
    point gives its efficiency to the power between the point before it and
    itself. The first point is at 0 kW, so it does not count.

    Converts energy in the cells into its AC-side value, for the objective and
    for ``soc_credit_eur``: each kWh stored in the cell delivers
    ``avg_discharge_eff`` kWh of AC on the way out, which displaces that
    much grid import.

    Args:
        segments: List of ``EfficiencySegment`` from the stacked-segment
            model, or None.
        curve: List of ``EfficiencyBreakpoint`` from the SOS2 model, or None.

    Returns:
        A scalar efficiency in (0, 1]. Returns 1.0 when neither model is
        provided.
    """
    if segments:
        total_kw = sum(s.power_max_kw for s in segments)
        if total_kw == 0.0:
            return sum(s.efficiency for s in segments) / len(segments)
        return sum(s.efficiency * s.power_max_kw for s in segments) / total_kw
    if curve:
        steps = [
            (point.efficiency, point.power_kw - before.power_kw)
            for before, point in pairwise(curve)
        ]
        total_kw = sum(kw for _, kw in steps)
        # A curve with only the point at 0 kW cannot discharge at all.
        if total_kw == 0.0:
            return curve[0].efficiency
        return sum(efficiency * kw for efficiency, kw in steps) / total_kw
    return 1.0
