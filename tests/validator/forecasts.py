"""Which forecast belongs to a device. Used by the PV and static load rules.

Holds no rules.
"""

from collections.abc import Mapping, Sequence


def own_forecast(
    name: str,
    per_device: Mapping[str, Sequence[float]],
    summed: Sequence[float],
    device_count: int,
) -> Sequence[float]:
    """Return the forecast of one device in kW per step.

    Args:
        name: Device name.
        per_device: The forecasts by device name.
        summed: The forecast of all devices of this type together.
        device_count: Number of configured devices of this type.

    Raises:
        LookupError: If the device has no forecast of its own while there are
            others. The sum says nothing about a single device then.
    """
    if name in per_device:
        return per_device[name]
    if device_count == 1:
        return summed
    raise LookupError(f"{name!r} has no forecast of its own, and is not the only device.")
