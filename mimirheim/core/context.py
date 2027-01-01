"""ModelContext — shared solve-cycle state threaded through all model-building calls.

This module defines ``ModelContext``, a short-lived container created once at the
start of each solve in ``build_and_solve()`` and passed to every device and
objective builder method.

``ModelContext`` holds the solver instance, the time index range, the time step
duration, and the shortfalls that devices declare when they cannot keep to a
limit (see ``mimirheim.core.recovery``). It deliberately does not carry
``SolveBundle`` or ``MimirheimConfig`` — those are passed explicitly at each call site
so the data flow remains visible in the model-building code.

This module imports only from ``mimirheim.core.solver_backend``.
"""

from dataclasses import dataclass
from datetime import datetime
from typing import Any

from mimirheim.core.solver_backend import SolverBackend


@dataclass(frozen=True)
class Shortfall:
    """How far a device stays behind the best it could do on its own.

    Attributes:
        device: Name of the device, for the log.
        amounts: Solver variables, all zero or more, in the unit of the device.
        kwh_per_unit: Weight of one unit in kWh, so that degrees and kWh of
            different devices can be added up.
        limit: The limit that is not kept, in words for the user, such as "the
            heat demand of 9.0 kWh". None when another message covers it.
        unit: Unit of the amounts, for the same message.
    """

    device: str
    amounts: list[Any]
    kwh_per_unit: float
    limit: str | None = None
    unit: str = ""


@dataclass(frozen=True)
class WindowOverrun:
    """How far an appliance may run past the end of its window.

    Attributes:
        device: Name of the appliance, for the log.
        latest: When its run should have ended, for the same message.
        late_starts: The starts that are too late. The key is how many steps later
            that is than the last start in time, the value its binary variable.
        left_out: Binary variable: 1 if the appliance does not run at all.
    """

    device: str
    latest: datetime
    late_starts: dict[int, Any]
    left_out: Any


@dataclass(frozen=True)
class LimitExcess:
    """How far the grid power may be above one limit, because of devices without a choice.

    Attributes:
        name: The limit in words for the user, such as "the import limit of 5 kW".
        limit_kw: The limit in kW.
        is_connection: Whether it is a limit of the connection itself, and not one
            of ``constraints``.
        above_kw: Per step in which those devices need more than the limit, the
            solver variable for the power above it, in kW.
        devices: Those devices with their power, for the same steps.
    """

    name: str
    limit_kw: float
    is_connection: bool
    above_kw: dict[int, Any]
    devices: dict[int, str]


class ModelContext:
    """Shared context for a single solve cycle.

    Created once per solve in ``build_and_solve()`` and threaded through every
    ``add_variables``, ``add_constraints``, ``net_power``, and
    ``objective_terms`` call across all devices and the objective builder.

    Attributes:
        solver: The live solver backend instance. Devices add variables and
            constraints to this object. All solver interaction goes through
            ``SolverBackend``; devices never import ``mip`` directly.
        T: A ``range`` object covering the time step indices for this solve
            horizon. ``len(ctx.T)`` equals the number of prices in
            ``SolveBundle.horizon_prices``. Devices iterate ``for t in ctx.T``
            to create one variable or constraint per step.
        dt: Time step duration in hours. Always ``0.25``: mimirheim's grid is
            fixed at 15 minutes and only the horizon length varies. Used to
            convert power (kW) to energy (kWh) in SOC update constraints and
            wear cost terms.
        shortfalls: What devices that start outside their range, or that cannot
            deliver what is asked, allow themselves to miss. Empty in a normal
            solve. ``core.recovery.settle_shortfalls`` makes them as small as
            possible before the real objective is set.
        overruns: The appliances that may run after their window, or not at all.
            Empty unless ``limits_may_give``. ``settle_shortfalls`` settles them
            before the shortfalls.
        excesses: The limits on grid power that loads or panels exceed. Empty
            unless ``limits_may_give``. ``settle_shortfalls`` settles them first.
        limits_may_give: Whether devices may miss a limit that a user sets, such
            as a comfort band or the window of an appliance. False in the first attempt of every solve. True
            only in the second one, after the first found no schedule. See
            ADR 0013, "A limit that cannot be kept".
    """

    def __init__(
        self,
        solver: SolverBackend,
        horizon: int,
        dt: float,
        *,
        limits_may_give: bool = False,
    ) -> None:
        """Initialise the context for a single solve horizon.

        Args:
            solver: A ``SolverBackend`` instance (typically
                ``HighsSolverBackend``) that has not yet been populated with
                any variables or constraints. The caller must ensure this is
                a fresh instance for each solve cycle.
            horizon: Number of time steps in the optimisation horizon. Must
                equal ``len(bundle.horizon_prices)``.
            dt: Duration of each time step in hours (e.g. ``0.25`` for
                quarter-hourly steps).
            limits_may_give: See the class.
        """
        self.solver = solver
        self.T = range(horizon)
        self.dt = dt
        self.shortfalls: list[Shortfall] = []
        self.overruns: list[WindowOverrun] = []
        self.excesses: list[LimitExcess] = []
        self.limits_may_give = limits_may_give
