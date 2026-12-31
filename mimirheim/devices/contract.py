"""The device contract: what central code may ask of any device.

A device type implements ``Device``, and ``mimirheim.devices.registry`` lists
it. Code that handles every device then needs no knowledge of its type. The
class does not inherit from ``Device``: the type checker compares it with the
contract at its entry in the registry.

The order of the calls in a solve is fixed:

1. ``check_inputs``, once per device type.
2. ``add_variables``, then ``add_constraints_from``.
3. ``net_power``, ``objective_terms`` and ``stored_energy``, to build the rest
   of the model.
4. After a solve that found a schedule: ``read_setpoint`` and
   ``baseline_power_kw``. Expressions from step 3 can then be evaluated with
   ``ctx.solver.var_value``.

``idle_power_kw``, ``idle_soc_kwh`` and ``must_act`` work without a solve, on a
device that was only created. What runs after the solve must not need solver
variables: it starts from the finished schedule, which may come from a dump
file, and creates its own devices with ``create_devices``. So a device answers
these from its configuration and the bundle.

What only some types do is in a Protocol of its own: ``SharesDirection``,
``ChoosesStart``, ``SuggestsStart`` and ``ChargesFully``. A class takes part by having the members,
and central code finds it with ``isinstance``. More are in the core modules that
use them: ``Enforcer`` and ``LoadBalancer`` in ``mimirheim.core.enforcement``,
and ``StoresCharge`` in ``mimirheim.core.post_process``. ``test_device_type_lists.py``
records which types take part.

``Grid`` is not a ``Device``: there is always exactly one, it has no name, and
its variables carry the prices.

What this module does not do:
    - Hold behaviour that devices share. There is no base class.
    - Describe what a device sends or receives over MQTT.
"""

from collections.abc import Collection, Sequence
from dataclasses import dataclass
from typing import Any, ClassVar, Literal, Protocol, runtime_checkable

from mimirheim.core.battery_care import CarePlan, CareTarget
from mimirheim.core.bundle import BatteryCareStatus, DeviceSetpoint, DeviceType, SolveBundle
from mimirheim.core.context import ModelContext
from mimirheim.core.start_plan import StartPlan

# The fields of ``SolveBundle`` that hold a total for the whole household.
type HouseholdTotal = Literal["pv_forecast", "base_load_forecast"]


@dataclass(frozen=True)
class StoredEnergy:
    """Energy in a device that it can still use after the horizon.

    The objective values what ``final_kwh`` gives the house, so that the solver does not empty every
    store at the end of the horizon. It uses the other steps only when their
    prices are not equally certain. The reported ``soc_credit_eur`` values the
    change from ``initial_kwh`` to ``final_kwh``.

    Attributes:
        kwh: Solver expressions for the energy at the end of each step.
            For a battery that is the energy in its cells. For a water tank it
            is the electricity needed to heat the water again.
        initial_kwh: The energy at the start of the horizon, on the same scale.
            None if the device gets no ``soc_credit_eur``. That holds for heat
            in a tank: the objective gives it a value, so that the tank is not
            left cold, but the reported costs do not count it. They do not
            have to, because the baseline buys the same electricity for heat.
        output_efficiency: The part of a stored kWh that reaches the AC side.
            The objective and the credit both count this loss.
    """

    kwh: Sequence[Any]
    initial_kwh: float | None
    output_efficiency: float

    @property
    def final_kwh(self) -> Any:
        """Solver expression for the energy at the end of the horizon."""
        return self.kwh[-1]


class Device(Protocol):
    """A device in the power balance of one solve.

    Power is in kW on the AC side. It is positive when the device delivers
    power to the house and negative when it draws power.

    Attributes:
        name: The name of the device in the configuration.
        setpoint_type: The ``type`` of its setpoints in the schedule.
        baseline_total: The household total in the bundle that the baselines of
            this type replace, or None. The naive cost counts a total from the
            bundle only when the household has no device that replaces it.
        is_load: Whether the power that it draws is consumption of the house.
            False for storage and for production. The self-sufficiency counts
            this. The reporter has a list of its own, which a test compares.
    """

    name: str
    setpoint_type: ClassVar[DeviceType]
    baseline_total: ClassVar[HouseholdTotal | None]
    is_load: ClassVar[bool]

    def __init__(self, name: str, config: Any) -> None:
        """Create the device from its entry in the configuration."""

    @classmethod
    def check_inputs(cls, bundle: SolveBundle, names: Collection[str]) -> None:
        """Check that the bundle has what the devices of this type need.

        This is also called when there are none, because the bundle can still
        have inputs for a device that was removed.

        Args:
            bundle: The runtime inputs of this solve.
            names: The names of all configured devices of this type.

        Raises:
            ValueError: If the inputs and the devices do not match.
        """

    def add_variables(self, ctx: ModelContext) -> None:
        """Declare the solver variables that do not depend on runtime inputs."""

    def add_constraints_from(self, ctx: ModelContext, bundle: SolveBundle) -> None:
        """Take the inputs of this device from the bundle and add its constraints.

        ``check_inputs`` has accepted the bundle.
        """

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
        without mimirheim, but not before the plan may. It never exceeds what
        the device can draw. Storage that can return its energy stays idle.
        """

    def idle_power_kw(self, bundle: SolveBundle) -> list[float] | None:
        """Return the power per step when the plan is not worth carrying out.

        ``apply_gain_threshold`` then replaces the plan by an idle schedule.

        Returns:
            One value per step of the horizon, or None if the device keeps its
            planned power. That holds for a forecast, which is no decision, and
            for heat, which stays mandatory when the gain is small.
        """

    def must_act(self, bundle: SolveBundle) -> bool:
        """Return whether idling would leave something undone that cannot wait.

        If one device must act, the whole plan is carried out. False for a
        device that keeps its planned power in an idle schedule.
        """

    def read_setpoint(self, ctx: ModelContext, t: int, power_kw: float) -> DeviceSetpoint:
        """Return the solved setpoint for step ``t``.

        A flag that ``control_arbitration`` sets later is False here if the
        device has the capability and None if it does not.

        Args:
            ctx: The context of a solve that found a schedule.
            t: Time step index.
            power_kw: The solved value of ``net_power(t)``.
        """


@runtime_checkable
class SharesDirection(Protocol):
    """A device that must not discharge while another of its type charges."""

    def set_external_mode(self, mode_vars: dict[int, Any]) -> None:
        """Use these direction variables, one per step, instead of its own.

        ``build_and_solve`` calls this before ``add_variables`` when the
        household has two or more devices of the type.
        """


@runtime_checkable
class ChoosesStart(Protocol):
    """A device for which the solver chooses the start of a run."""

    def chosen_start_step(self, ctx: ModelContext) -> int | None:
        """Return the step in which the planned run starts.

        None if this solve did not plan a run, for example because the device
        is already running.
        """


@runtime_checkable
class SuggestsStart(Protocol):
    """A device that can make a simple plan of its own, without a solver.

    Attributes:
        takes_what_is_left: Whether it can use any power, such as a car. It then plans
            after the devices that need their full power for a whole run.
    """

    takes_what_is_left: ClassVar[bool]

    def start_plan(
        self, ctx: ModelContext, bundle: SolveBundle, spare_kw: Sequence[float]
    ) -> StartPlan:
        """Return a plan without regard to prices, as a start for the solver.

        ``build_and_solve`` asks for it only after the first attempt ran out of
        time. The constraints of this device have been added by then.

        Args:
            ctx: The current solve context.
            bundle: The runtime inputs of this solve.
            spare_kw: What the grid connection has left for this device in each step.
        """


@runtime_checkable
class ChargesFully(Protocol):
    """A store with a policy that charges it completely from time to time.

    Attributes:
        name: The name of the device in the configuration.
        config: Its configuration, with ``capacity_kwh``.
        soc: Solver expression for the charge in kWh at the end of each step.
        initial_soc_kwh: The measured charge at the start of the horizon.
        care: What the policy asks in this solve. None if it is disabled.
        care_target: The target that was imposed. None if there is none.
    """

    name: str
    config: Any
    soc: dict[int, Any]
    initial_soc_kwh: float | None
    care: CarePlan | None
    care_target: CareTarget | None

    def enforce_care_target(
        self,
        ctx: ModelContext,
        step: int,
        target_kwh: float,
        boundaries: int = 1,
        hold_steps: int = 0,
    ) -> None:
        """Require the charge ``target_kwh`` from ``step`` on."""

    def care_status(self) -> BatteryCareStatus | None:
        """Return the state of the policy, or None if it is disabled."""
