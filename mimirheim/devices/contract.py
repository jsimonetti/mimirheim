"""The device contract: what central code may ask of any device.

A device type implements ``Device``, and ``mimirheim.devices.registry`` lists
it. Code that handles every device then needs no knowledge of its type. The
class does not inherit from ``Device``: the type checker compares it with the
contract at its entry in the registry.

The order of the calls in a solve is fixed:

1. ``add_variables``, then ``add_constraints``.
2. ``net_power``, ``objective_terms`` and ``stored_energy``, to build the rest
   of the model.
3. After a solve that found a schedule: ``baseline_power_kw``. Expressions from
   step 2 can then be evaluated with ``ctx.solver.var_value``.

``add_constraints`` is not in the contract, because its inputs differ per device
type. ``Grid`` is not a ``Device``: there is always exactly one, it has no name,
and its variables carry the prices.

What this module does not do:
    - Hold behaviour that devices share. There is no base class.
    - Describe what a device sends or receives over MQTT.
"""

from dataclasses import dataclass
from typing import Any, ClassVar, Protocol

from mimirheim.core.bundle import DeviceType
from mimirheim.core.context import ModelContext


@dataclass(frozen=True)
class StoredEnergy:
    """Energy that a device can still use after the horizon.

    The objective values ``final_kwh``, so that the solver does not empty every
    store at the end of the horizon. The reported ``soc_credit_eur`` values the
    change from ``initial_kwh`` to ``final_kwh``.

    Attributes:
        final_kwh: Solver expression for the energy at the end of the horizon.
            For a battery that is the energy in its cells. For a water tank it
            is the electricity needed to heat the water again.
        initial_kwh: The energy at the start of the horizon, on the same scale.
            None if the device gets no ``soc_credit_eur``. That holds for heat
            in a tank, which the objective does value.
        output_efficiency: The part of a stored kWh that reaches the AC side.
            The credit counts this loss. The objective does not yet, see
            ``ObjectiveBuilder._terminal_soc_terms``.
    """

    final_kwh: Any
    initial_kwh: float | None
    output_efficiency: float


class Device(Protocol):
    """A device in the power balance of one solve.

    Power is in kW on the AC side. It is positive when the device delivers
    power to the house and negative when it draws power.

    Attributes:
        name: The name of the device in the configuration.
        setpoint_type: The ``type`` of its setpoints in the schedule.
    """

    name: str
    setpoint_type: ClassVar[DeviceType]

    def add_variables(self, ctx: ModelContext) -> None:
        """Declare the solver variables that do not depend on runtime inputs."""

    def net_power(self, t: int) -> Any:
        """Return the power in step ``t``: a solver expression or a number."""

    def objective_terms(self, t: int) -> Any:
        """Return the cost in EUR in step ``t``, such as wear.

        This is 0, one solver expression, or a list of them.
        """

    def stored_energy(self, ctx: ModelContext) -> StoredEnergy | None:
        """Return the energy that is left after the horizon.

        None if the device stores nothing that has a value to the house. A
        charge-only car is such a device: its energy never comes back.
        """

    def baseline_power_kw(self, ctx: ModelContext) -> list[float]:
        """Return the power per step if nothing were optimised.

        ``naive_cost_eur`` is the cost of these powers together. The device
        delivers the same service as in the solved plan, at the time it would
        without mimirheim. Storage that can return its energy stays idle.
        """
