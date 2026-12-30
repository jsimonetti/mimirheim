"""Checks that a bundle has the inputs of the configured devices.

Shared by the ``check_inputs`` methods of the device classes. A forecast exists
per device and as a total for the household. Older dump files have only the
total, which is enough when there is a single device.

This module does not check the values of the inputs. ``mimirheim.core.bundle``
does.
"""

from collections.abc import Collection

from mimirheim.core.bundle import SolveBundle


def require_inputs(bundle: SolveBundle, field: str, kind: str, names: Collection[str]) -> None:
    """Check that each device has an entry.

    Args:
        bundle: The runtime inputs of this solve.
        field: The field of the bundle that holds the inputs by device name.
        kind: What to call the device in the message.
        names: The names of the configured devices.

    Raises:
        ValueError: If a device has no entry.
    """
    for name in names:
        if name not in getattr(bundle, field):
            raise ValueError(
                f"{kind} {name!r} appears in config but has no entry in bundle.{field}."
            )


def require_forecasts(
    bundle: SolveBundle, field: str, total: str, kind: str, names: Collection[str]
) -> None:
    """Check that each device has its own forecast, or that one device has the total.

    Args:
        bundle: The runtime inputs of this solve.
        field: The field of the bundle that holds the forecasts by device name.
        total: The field of the bundle that holds their total.
        kind: What to call the device in the message.
        names: The names of the configured devices.

    Raises:
        ValueError: If there is a forecast for a device that does not exist, or
            if one of several devices has no forecast.
    """
    forecasts = getattr(bundle, field)
    unknown = set(forecasts) - set(names)
    if unknown:
        # For example a device that was removed after a dump was written. Its
        # power is in the total, so the bundle looks consistent, but no device
        # would put it in the power balance or the naive cost.
        raise ValueError(
            f"bundle.{field} contains unknown {kind}(s) {sorted(unknown)!r}; "
            f"configured are {sorted(names)!r}."
        )
    missing = set(names) - set(forecasts)
    if missing and len(names) > 1:
        # Giving each device the total would count it once per device.
        raise ValueError(
            f"{kind}(s) {sorted(missing)!r} have no entry in bundle.{field}. The total in "
            f"{total} cannot be divided over several devices."
        )
