"""Grid device — models the physical connection between the home and the public grid.

The Grid device is architecturally different from battery, EV, and load devices:

- There is exactly one Grid instance per solve (a single ``grid:`` config section,
  not a named map).
- Its variables (``import_[t]``, ``export_[t]``) are the primary economic variables
  referenced directly by ``ObjectiveBuilder``.
- It has no MQTT runtime inputs — its physical limits come entirely from config.

A physical grid connection cannot simultaneously import and export; see
ADR 0004, "One device or the grid", for the single-binary direction encoding
used to enforce this and why one binary suffices instead of two.

This module does not import from ``mimirheim.io`` or ``mimirheim.config`` beyond accepting a
``GridConfig`` argument at construction. It does not import ``python-mip`` directly;
all solver interaction goes through ``ModelContext.solver`` (a ``SolverBackend``).
"""

from collections.abc import Mapping, Sequence
from typing import Any, Literal

from mimirheim.config.schema import GridConfig
from mimirheim.core.context import LimitExcess, ModelContext

# Keeps float error in a sum of powers from counting as an excess.
_ROUNDING_KW = 1e-6


class Grid:
    """Models the grid connection limits as MIP variables and bounds.

    Declares three variables per time step:

    - ``import_[t]``: power drawn from the grid (kW), bounded by
      ``import_limit_kw``.
    - ``export_[t]``: power fed into the grid (kW), bounded by
      ``export_limit_kw``.
    - ``_grid_dir[t]``: a single binary that encodes the allowed direction (0
      = import, 1 = export). See the module docstring for why one binary is
      enough to enforce mutual exclusion.

    When no schedule keeps every limit, devices without a choice, such as a load,
    may exceed one. ``above_limit`` then adds a variable for the excess.

    Attributes:
        name: Fixed string ``"grid"``. Used by the power balance assembler and
            the MQTT publisher to identify this device.
        config: The static grid configuration loaded at startup.
        import_: Mapping from time step index to the import variable handle.
            Populated by ``add_variables``; empty before that call.
        export_: Mapping from time step index to the export variable handle.
            Populated by ``add_variables``; empty before that call.
    """

    name: str = "grid"

    def __init__(
        self, config: GridConfig, fixed_power: Sequence[Mapping[str, float]] = ()
    ) -> None:
        """Initialise the Grid device with its static configuration.

        Args:
            config: Validated grid configuration containing import and export
                power limits.
            fixed_power: Per step the power in kW of each device that has no
                choice, such as a load. Positive is production. The limits may be
                exceeded for these devices only. Empty when every limit is hard.
        """
        self.config = config
        self._fixed_power = fixed_power
        self.import_: dict[int, Any] = {}
        self.export_: dict[int, Any] = {}
        # Single binary per step that encodes the allowed flow direction.
        # Populated by add_variables.
        self._grid_dir: dict[int, Any] = {}

    def add_variables(self, ctx: ModelContext) -> None:
        """Declare import, export, and direction variables for every time step.

        For each step: ``import_[t]`` in kW, bounded by ``import_limit_kw``
        (the DNO agreement or main fuse limit); ``export_[t]`` in kW, bounded
        by ``export_limit_kw`` (zero for zero-export mode); and
        ``_grid_dir[t]``, the single binary direction selector coupled to both
        by the Big-M constraints in ``add_constraints``.

        Args:
            ctx: The current solve context. Variables are registered on
                ``ctx.solver`` via ``add_var``.
        """
        for t in ctx.T:
            self.import_[t] = ctx.solver.add_var(
                lb=0.0,
                ub=self._most_kw(t, "import"),
            )
            self.export_[t] = ctx.solver.add_var(
                lb=0.0,
                ub=self._most_kw(t, "export"),
            )
            self._grid_dir[t] = ctx.solver.add_var(lb=0.0, ub=1.0, integer=True)

    def add_constraints(self, ctx: ModelContext, inputs: None) -> None:
        """Couple the direction binary to the import and export variables.

        Two Big-M constraints per step: ``import_[t] <= import_limit_kw * (1 -
        grid_dir[t])`` and ``export_[t] <= export_limit_kw * grid_dir[t]``.
        Together they force whichever direction ``grid_dir[t]`` does not
        select to zero, with no separate mutual-exclusion constraint needed —
        see ADR 0004, "One device or the grid".

        In a step in which devices without a choice need more than a limit, the
        two constraints use that need instead. A third one then keeps the power
        to the limit plus what ``above_limit`` allows.

        Args:
            ctx: The current solve context.
            inputs: Always ``None`` for the Grid device.
        """
        for t in ctx.T:
            ctx.solver.add_constraint(
                self.import_[t] <= self._most_kw(t, "import") * (1 - self._grid_dir[t])
            )
            ctx.solver.add_constraint(
                self.export_[t] <= self._most_kw(t, "export") * self._grid_dir[t]
            )
        import_kw, export_kw = self.config.import_limit_kw, self.config.export_limit_kw
        for t, above in self.above_limit(ctx, "import", import_kw, "import limit").items():
            ctx.solver.add_constraint(self.import_[t] <= import_kw + above)
        for t, above in self.above_limit(ctx, "export", export_kw, "export limit").items():
            ctx.solver.add_constraint(self.export_[t] <= export_kw + above)

    def _fixed_need_kw(self, t: int, direction: Literal["import", "export"]) -> float:
        """Return what the grid carries when every device with a choice does nothing, in kW."""
        delivered_kw = sum(self._fixed_power[t].values()) if self._fixed_power else 0.0
        return delivered_kw if direction == "export" else -delivered_kw

    def _most_kw(self, t: int, direction: Literal["import", "export"]) -> float:
        """Return the highest grid power in a step: the limit, or the fixed need above it."""
        config = self.config
        limit_kw = config.import_limit_kw if direction == "import" else config.export_limit_kw
        need_kw = self._fixed_need_kw(t, direction)
        return need_kw if need_kw > limit_kw + _ROUNDING_KW else limit_kw

    def above_limit(
        self,
        ctx: ModelContext,
        direction: Literal["import", "export"],
        limit_kw: float,
        name: str,
        *,
        is_connection: bool = True,
    ) -> dict[int, Any]:
        """Return how far a limit may be exceeded, for the steps in which it may be.

        That is where devices without a choice need more than the limit, and by no
        more than they need. In every other step the limit stays hard, so nothing
        else in the house can use the extra room. See ADR 0013, "Power that cannot
        change above a limit".

        Args:
            ctx: The current solve context. The variables are registered there, so
                that ``core.recovery`` can make them as small as possible.
            direction: Which flow the limit is for.
            limit_kw: The limit in kW.
            name: What the user calls the limit.
            is_connection: Whether it is a limit of the connection itself.

        Returns:
            A solver variable in kW per step. Empty in a normal solve.
        """
        above_kw: dict[int, Any] = {}
        devices: dict[int, str] = {}
        for t in ctx.T:
            need_kw = self._fixed_need_kw(t, direction)
            if need_kw <= limit_kw + _ROUNDING_KW:
                continue
            # above_kw[t]: power in kW above the limit. At most what the devices
            # without a choice need, so the rest of the house can only lower it.
            above_kw[t] = ctx.solver.add_var(lb=0.0, ub=need_kw - limit_kw)
            sign = 1.0 if direction == "export" else -1.0
            devices[t] = ", ".join(
                f"{device} ({abs(kw):.2f} kW)"
                for device, kw in self._fixed_power[t].items()
                if sign * kw > 0.0
            )
        if above_kw:
            ctx.excesses.append(
                LimitExcess(
                    f"the {name} of {limit_kw:g} kW", limit_kw, is_connection, above_kw, devices
                )
            )
        return above_kw

    def start_values(self, needed_kw: Sequence[float]) -> list[tuple[Any, float]]:
        """Return the direction of each step, as part of a start for the solver.

        Args:
            needed_kw: For each step the power that the house draws in that start. It is
                negative when panels that cannot be limited deliver more than that.
        """
        return [(self._grid_dir[t], float(kw < 0.0)) for t, kw in enumerate(needed_kw)]

    def net_power(self, t: int) -> Any:
        """Return the net power expression at time step t.

        Net power is defined as import minus export. A positive value means
        the home is drawing power from the grid; a negative value means the
        home is feeding power into the grid.

        This expression is used by ``build_and_solve()`` when assembling the
        system-wide power balance constraint:

            sum of all device net_power(t) == 0   (for each t)

        Args:
            t: Time step index within ``ctx.T``.

        Returns:
            A linear expression ``import_[t] - export_[t]``.
        """
        return self.import_[t] - self.export_[t]

    def objective_terms(self, t: int) -> int:
        """Return zero — the Grid device contributes no objective terms directly.

        All economic terms (import cost, export revenue, export penalty) are
        built by ``ObjectiveBuilder``, which holds a direct reference to the
        Grid instance and accesses ``import_[t]`` and ``export_[t]`` directly.
        Placing economic terms here would give the Grid device knowledge of
        prices and strategy, which belongs in the objective layer.

        Args:
            t: Time step index (unused).

        Returns:
            Zero, always.
        """
        return 0
