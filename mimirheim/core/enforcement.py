"""What control arbitration asks of a device.

``control_arbitration`` chooses at most one device per step that keeps the grid
exchange at zero by itself. It knows no type of device: a device that can take
that role implements ``Enforcer``, and a charger that can follow the load of the
house implements ``LoadBalancer``. A class takes part by having the members, as
with the optional Protocols in ``mimirheim.devices.contract``.

The Protocols are here and not beside ``Device``, because core code must not
import device modules.

All members work without a solve. A device answers from its configuration, the
inputs in the bundle and the finished schedule, and must not use its solver
variables: arbitration also runs on an idle schedule, which no solver made.

What this module does not do:
    - Rank devices or remember the current enforcer. ``control_arbitration`` does.
    - Hold rules about charge or efficiency. Those are in the devices.
"""

from typing import ClassVar, Protocol, runtime_checkable

from mimirheim.core.bundle import SolveBundle, SolveResult

# Tolerance for solver rounding, in kW for power, in kWh for energy, and as a
# fraction for efficiency. A plan often lies exactly on a limit, and two devices
# are often equal; without a tolerance the last bit of the solver's answer would
# decide the comparison. See IMPLEMENTATION_DETAILS.md §9, subsections "Plans
# exactly on a limit" and "Equal devices".
ROUNDING_TOLERANCE: float = 1e-4


@runtime_checkable
class Enforcer(Protocol):
    """A device that may have a register for closed-loop zero exchange.

    Attributes:
        name: The name of the device in the configuration.
        enforcer_priority: Decides between devices that are otherwise equal. The
            highest wins.
        stops_load_balancing: Whether chargers must stop balancing the load
            while this device is the enforcer, because both would regulate the
            same grid current.
    """

    name: str
    enforcer_priority: ClassVar[int]
    stops_load_balancing: ClassVar[bool]

    @property
    def can_enforce(self) -> bool:
        """Whether this device has such a register, according to its configuration."""

    @property
    def enforcer_wear_eur_per_kwh(self) -> float:
        """The wear cost that counts against this device. Lower is better."""

    def enforcer_headroom_kw(
        self, result: SolveResult, bundle: SolveBundle, margin_kw: float
    ) -> list[float | None]:
        """Return how much more power the device can absorb, per step of the schedule.

        This is relative to its setpoint in that step, and never negative.

        Args:
            result: The finished schedule.
            bundle: The runtime inputs of this solve.
            margin_kw: ``control.headroom_margin_kw``: how far the device must be
                able to move. Arbitration compares the returned headroom with it.
                The device uses it for what else limits it, such as a store that
                is nearly empty.

        Returns:
            One value per step. None where the device must not be the enforcer.
        """

    def enforcer_efficiency(self, power_kw: float) -> float:
        """Return the efficiency, from 0 to 1, when it compensates ``power_kw``.

        0 makes the device the last resort.
        """


@runtime_checkable
class LoadBalancer(Protocol):
    """A device that may follow the load of the house by itself.

    Attributes:
        name: The name of the device in the configuration.
    """

    name: str

    @property
    def can_balance_load(self) -> bool:
        """Whether mimirheim can switch this on, according to the configuration."""

    def is_connected(self, bundle: SolveBundle) -> bool:
        """Return whether there is something to charge in this solve."""
