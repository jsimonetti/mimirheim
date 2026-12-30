"""Average discharge efficiency of a storage device.

Batteries and EV chargers describe their losses with segments or a curve. This
module reduces either to the one number that values stored energy. It is shared
by the devices and the cost calculation in ``model_builder``.

It does not build solver constraints. Those use the full segments or curve.
"""

from collections.abc import Sequence

from mimirheim.config.schema import EfficiencyBreakpoint, EfficiencySegment


def average_discharge_efficiency(
    segments: Sequence[EfficiencySegment] | None,
    curve: Sequence[EfficiencyBreakpoint] | None,
) -> float:
    """Return the average discharge efficiency of a storage device.

    Segments are weighted by their power. The points of a curve are not.

    Used to convert a cell-energy SOC delta into its AC-side value when
    computing ``soc_credit_eur``: each kWh stored in the cell delivers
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
        return sum(bp.efficiency for bp in curve) / len(curve)
    return 1.0
