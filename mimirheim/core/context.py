"""ModelContext — shared solve-cycle state threaded through all model-building calls.

This module defines ``ModelContext``, a short-lived container created once at the
start of each solve in ``build_and_solve()`` and passed to every device and
objective builder method.

``ModelContext`` holds the solver instance, the time index range, the time step
duration, and the shortfalls that devices declare while they recover (see
``mimirheim.core.recovery``). It deliberately does not carry
``SolveBundle`` or ``MimirheimConfig`` — those are passed explicitly at each call site
so the data flow remains visible in the model-building code.

This module imports only from ``mimirheim.core.solver_backend``.
"""

from dataclasses import dataclass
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
    """

    device: str
    amounts: list[Any]
    kwh_per_unit: float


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
    """

    def __init__(self, solver: SolverBackend, horizon: int, dt: float) -> None:
        """Initialise the context for a single solve horizon.

        Args:
            solver: A ``SolverBackend`` instance (typically
                ``CBCSolverBackend``) that has not yet been populated with
                any variables or constraints. The caller must ensure this is
                a fresh instance for each solve cycle.
            horizon: Number of time steps in the optimisation horizon. Must
                equal ``len(bundle.horizon_prices)``.
            dt: Duration of each time step in hours (e.g. ``0.25`` for
                quarter-hourly steps).
        """
        self.solver = solver
        self.T = range(horizon)
        self.dt = dt
        self.shortfalls: list[Shortfall] = []
