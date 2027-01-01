"""Solver backend abstraction and CBC implementation.

This module defines the ``SolverBackend`` Protocol — the only interface through
which the rest of mimirheim interacts with an MILP solver — and the default
``CBCSolverBackend`` that wraps CBC (COIN-OR Branch and Cut) via the
``python-mip`` Python bindings.

Device classes, the objective builder, and the model builder all call methods on
``SolverBackend``. None of them import ``mip`` directly. This keeps the
solver dependency contained here and makes it possible to substitute a
different solver by implementing this Protocol without touching any model-building
code.

This module does not import from any other ``mimirheim`` module.
"""

import logging
import math
import time
from collections.abc import Sequence
from dataclasses import dataclass, replace
from importlib.metadata import version
from typing import Any, Protocol, runtime_checkable

import mip
from mip import OptimizationStatus as MipStatus
from mip.cbc import cbclib, ffi

logger = logging.getLogger("mimirheim.solver")

# ``cffi`` looks up a function of CBC when it is first used, and holds a lock while it
# does. When Python then happens to clean up an old model, ``python-mip`` calls this
# function, which would wait for that same lock forever if it had to be looked up too.
_DELETE_MODEL = cbclib.Cbc_deleteModel

# How far a returned value may lie outside a bound, a row or a whole number, in
# the unit of the variable or the row. CBC itself works to 1e-6, and rounding an
# integer variable can multiply that by a coefficient such as a power limit.
# 1e-4 kW is 0.1 W, which no device can follow. See ADR 0001, "The tolerance of CBC".
VIOLATION_TOLERANCE = 1e-4

# Share of the time budget for the attempt without preprocessing. The rest is
# used only when that attempt ends without a usable solution.
_FIRST_ATTEMPT_SHARE = 0.8

# The highest time limit that CBC accepts. Above it, CBC does not solve at all.
_MAX_SECONDS = 1e12

# How far a plan may be from the best one, as a share of the objective.
GAP = 5e-3

# The same as an amount, for objectives near zero, where a share means nothing.
# In the unit of the objective: at 15-minute steps 1e-3 EUR/h is 0.025 cents.
_NEGLIGIBLE_GAP = 1e-3


@dataclass(frozen=True)
class Plan:
    """A usable solution.

    Attributes:
        values: Value of each variable, by index.
        objective: Value of the objective, including its constant.
        bound: CBC's proof that no solution has a better objective than this.
    """

    values: list[float]
    objective: float
    bound: float

    def is_close_enough(self, gap: float) -> bool:
        """Return whether the objective is proven to be within this share of the best."""
        largest = max(abs(self.objective), abs(self.bound))
        return abs(self.objective - self.bound) <= max(gap * largest, _NEGLIGIBLE_GAP)


@runtime_checkable
class SolverBackend(Protocol):
    """Interface for the MILP solver used by mimirheim.

    All model-building code targets this Protocol. The concrete implementation
    (``CBCSolverBackend``) wraps CBC (COIN-OR Branch and Cut). An alternative
    backend can be injected via ``ModelContext`` without modifying any device or
    objective code.

    Variable and constraint objects returned by ``add_var`` and ``add_constraint``
    are opaque handles; callers pass them back into ``add_constraint``,
    ``set_objective_minimize``, ``set_objective_maximize``, and ``var_value``.
    The type is ``Any`` because the concrete type is solver-specific and the
    Protocol must remain solver-agnostic.

    Attributes:
        last_status_proved_infeasible: Whether the most recent ``solve()``
            proved that no solution exists. False when it returned
            ``"infeasible"`` for another reason, such as the time limit.
    """

    last_status_proved_infeasible: bool

    def add_var(self, lb: float = 0.0, ub: float = 1e30, integer: bool = False) -> Any:
        """Declare a new decision variable and return an opaque variable handle.

        Args:
            lb: Lower bound. The solver will not return solutions where this
                variable is below this value.
            ub: Upper bound. Use ``1e30`` (effectively unbounded) when only a
                lower bound is needed.
            integer: If True, constrain the variable to integer values. This
                turns the LP into a MIP, which is more expensive to solve but
                is required for binary mode guards and activation variables.

        Returns:
            An opaque variable handle suitable for passing to ``add_constraint``,
            ``set_objective_minimize``/``maximize``, and ``var_value``.
        """
        ...

    def add_constraint(self, expr: Any) -> None:
        """Add a linear constraint to the model.

        Args:
            expr: A constraint expression produced by combining variable handles
                with comparison operators (``<=``, ``>=``, ``==``). The exact
                type depends on the backend.
        """
        ...

    def set_objective_minimize(self, expr: Any) -> None:
        """Set the solver objective to minimise the given linear expression.

        Only one objective may be active at a time. Calling this method again
        replaces any previously set objective.

        Args:
            expr: A linear expression of variable handles and constants.
        """
        ...

    def set_objective_maximize(self, expr: Any) -> None:
        """Set the solver objective to maximise the given linear expression.

        Args:
            expr: A linear expression of variable handles and constants.
        """
        ...

    def solve(self, time_limit_seconds: float = 59.0, *, exact: bool = False) -> str:
        """Run the solver and return the solution status as a string.

        A time limit prevents the solver from blocking the re-solve loop
        indefinitely. If the limit is hit and an incumbent solution exists,
        the status is ``"feasible"`` (not ``"optimal"``). The incumbent is
        still available via ``var_value``.

        An implementation must never return ``"optimal"`` or ``"feasible"`` for
        values that break the model. It reports that as ``"infeasible"``.

        Args:
            time_limit_seconds: Maximum wall-clock time to spend solving.
                Defaults to 59 seconds to fit inside a 60-second solve cycle.
            exact: Whether ``"optimal"`` must mean the best solution itself.
                Otherwise it may be a small share of the objective away from it.

        Returns:
            One of:
            - ``"optimal"``: the solver proved the solution is globally optimal.
            - ``"feasible"``: a solution was found but optimality is not proven
              (time limit reached with an incumbent).
            - ``"infeasible"``: there is no usable solution. The schedule from
              the previous cycle should be retained unchanged.
        """
        ...

    def var_value(self, var: Any) -> float:
        """Return the value of a variable in the most recent solution.

        Calling this before ``solve()`` or after an infeasible solve returns
        an undefined value. Callers are responsible for checking the status
        returned by ``solve()`` before reading variable values.

        Args:
            var: An opaque variable handle previously returned by ``add_var``.

        Returns:
            The numeric value assigned to this variable by the solver.
        """
        ...

    def add_sos2(self, variables: list[Any], weights: list[float]) -> None:
        """Add a SOS type-2 constraint over the given variables.

        A SOS2 constraint specifies that at most two adjacent variables (in the
        order defined by their weights) may be nonzero simultaneously, used to
        enforce piecewise-linear interpolation along one segment of a curve at
        a time. See ADR 0001, "SOS2", for the binary-auxiliary-variable
        emulation this Protocol method requires (since not every backend
        exposes SOS2 natively) and the concrete constraint shapes.

        Args:
            variables: Solver variable objects to include in the SOS2 constraint.
                Must have at least two elements.
            weights: Numeric ordering weights, one per variable. Determines
                adjacency: ``variables[i]`` and ``variables[i+1]`` are adjacent.
                In practice these are the power breakpoint values.
        """
        ...

    def objective_value(self) -> float:
        """Return the objective function value from the most recent solve.

        Returns 0.0 before any solve or after an infeasible solve. The sign
        convention follows the solver: for minimisation objectives, a lower
        value means a better solution.

        Returns:
            The objective value from the most recent ``solve()`` call.
        """
        ...

    def keep_solution(self) -> Any:
        """Return the most recent solution, for a later ``restore_solution``.

        A later ``solve()`` that finds nothing also loses what was there before.

        Returns:
            An opaque handle. It is only meaningful after a ``solve()`` that
            found a solution.
        """
        ...

    def restore_solution(self, solution: Any) -> None:
        """Make a kept solution the most recent one again.

        Afterwards ``var_value`` reads from it, and ``objective_value`` gives
        its value for the objective that is set now. It is not checked against
        constraints that were added since, so the caller must know that the
        solution meets them.

        Args:
            solution: A handle from ``keep_solution``.
        """
        ...

    def suggest_start(self, values: Sequence[tuple[Any, float]]) -> None:
        """Suggest values for some integer variables to the next ``solve()``.

        It is only a suggestion. The solver looks for a solution with these
        values and then goes on from there, so it can end with other values. If
        there is no such solution, it searches as if nothing was suggested. An
        integer variable that is left out counts as zero.

        Args:
            values: Integer variables with their suggested value.
        """
        ...

    def model_stats(self) -> tuple[int, int, int, int]:
        """Return a summary of the built model's size.

        Intended for logging and diagnostics. Must be called after all
        variables and constraints have been added — the values are meaningless
        on an empty model.

        Returns:
            A four-tuple ``(num_cols, num_rows, num_int, num_nz)``:
            - ``num_cols``: total number of decision variables (columns).
            - ``num_rows``: total number of constraints (rows).
            - ``num_int``: number of integer/binary decision variables.
            - ``num_nz``: number of non-zero entries in the constraint matrix.
        """
        ...

    def describe(self) -> str:
        """Return the solver, its version and its settings, for the log at startup."""
        ...


def add_sos2_binaries(backend: SolverBackend, variables: Sequence[Any]) -> None:
    """Allow only two neighbours in ``variables`` above zero, with binary variables.

    Both solvers use it. See ADR 0001, "SOS2", for the constraints.

    Args:
        backend: Receives the binary variables and the constraints.
        variables: The weights of the curve, in order. At least two.

    Raises:
        ValueError: If there are fewer than two variables.
    """
    n = len(variables)
    if n < 2:
        raise ValueError(
            f"add_sos2 requires at least 2 variables, got {n}."
        )
    # One binary variable per segment (n-1 segments for n breakpoints).
    # b[i] = 1 means the operating point lies on segment [i, i+1].
    n_seg = n - 1
    binaries = [backend.add_var(lb=0.0, ub=1.0, integer=True) for _ in range(n_seg)]

    # Exactly one segment must be active per time step.
    total_b: Any = binaries[0]
    for b in binaries[1:]:
        total_b = total_b + b
    backend.add_constraint(total_b == 1)

    # Upper-bound each weight variable by the sum of binaries for its
    # adjacent segments.
    backend.add_constraint(variables[0] <= binaries[0])
    for i in range(1, n - 1):
        backend.add_constraint(variables[i] <= binaries[i - 1] + binaries[i])
    backend.add_constraint(variables[-1] <= binaries[-1])


class CBCSolverBackend:
    """CBC-backed implementation of ``SolverBackend`` via ``python-mip``.

    Wraps ``mip.Model`` (CBC solver) and translates the ``SolverBackend``
    interface into python-mip API calls. Variable handles returned by
    ``add_var`` are ``mip.Var`` objects; constraint and objective expressions
    are ``mip.LinExpr`` or ``mip.LinConstr`` objects produced via the overloaded
    comparison and arithmetic operators on those variables.

    CBC (COIN-OR Branch and Cut) is the default solver for mimirheim. It is
    bundled inside the ``mip`` package (via ``cbcbox``) as a compiled shared
    library; no external CBC installation is required.
    See https://www.python-mip.com/.

    CBC is chosen over HiGHS because it is approximately 100x faster on the
    temperature-coupled binary chains that thermal device constraints produce.
    The aggressive Gomory cuts in CBC's default cut strategy tighten the LP
    relaxation at the root node, allowing it to prove optimality in very few
    branch-and-bound nodes where HiGHS requires hundreds or thousands.
    """

    def __init__(self, threads: int = -1) -> None:
        # Create a fresh CBC model. verbose=0 suppresses all CBC console
        # output — mimirheim owns its own logging.
        self._m = mip.Model(solver_name=mip.CBC)
        self._m.verbose = 0
        # Set by every solve(). True only when CBC proved the model
        # unsatisfiable, as opposed to running out of time without an
        # incumbent — both of which solve() reports as "infeasible".
        self.last_status_proved_infeasible = False
        # The solution of the last solve(), if it found one.
        self._plan: Plan | None = None
        # Tuning parameters below (gap tolerance, feasibility emphasis,
        # threads, rounding heuristic): see ADR 0001, "Decision" and "Details
        # of the settings", for the benchmark data behind each value.
        self._gap = GAP
        self._m.max_mip_gap = self._gap
        self._m.emphasis = mip.SearchEmphasis.FEASIBILITY
        # For CBC, 1 means a worker thread and a main thread that waits for it,
        # which now and then takes 10 seconds. 0 means no worker thread.
        self._m.threads = 0 if threads == 1 else threads
        # python-mip exposes no high-level property for the rounding
        # heuristic, so it is set through the low-level cbclib C binding.
        # INT_PARAM_ROUND_INT_VARS maps to CBC's roundingHeuristic flag; value
        # 1 enables it. self._m.solver._model is the opaque C pointer to the
        # CBC model.
        cbclib.Cbc_setIntParam(
            self._m.solver._model, cbclib.INT_PARAM_ROUND_INT_VARS, 1
        )

    def add_var(self, lb: float = 0.0, ub: float = 1e30, integer: bool = False) -> Any:
        """Declare a new continuous or integer variable.

        Args:
            lb: Lower bound on the variable's value.
            ub: Upper bound. Defaults to 1e30 (effectively unbounded).
            integer: If True, declare an integer variable using
                ``mip.INTEGER``.

        Returns:
            A ``mip.Var`` handle.
        """
        var_type = mip.INTEGER if integer else mip.CONTINUOUS
        return self._m.add_var(lb=lb, ub=ub, var_type=var_type)

    def add_constraint(self, expr: Any) -> None:
        """Add a linear inequality or equality constraint.

        Args:
            expr: A ``mip.LinConstr`` constraint such as ``x + y <= 10`` or
                ``x >= 1``, produced via ``mip.Var`` arithmetic operators.
        """
        self._m += expr

    def set_objective_minimize(self, expr: Any) -> None:
        """Set the objective to minimise the given expression.

        When ``expr`` is a plain scalar constant, no objective is set and CBC
        will find any feasible solution. python-mip does not accept bare
        integers or floats as objectives; a constant objective is equivalent
        to no objective.

        Args:
            expr: A ``mip.Var`` or ``mip.LinExpr``, or a plain numeric
                constant (treated as a no-op).
        """
        if isinstance(expr, (int, float)):
            return
        self._m.objective = mip.minimize(expr)

    def set_objective_maximize(self, expr: Any) -> None:
        """Set the objective to maximise the given expression.

        When ``expr`` is a plain scalar constant, no objective is set and CBC
        will find any feasible solution.

        Args:
            expr: A ``mip.Var`` or ``mip.LinExpr``, or a plain numeric
                constant (treated as a no-op).
        """
        if isinstance(expr, (int, float)):
            return
        self._m.objective = mip.maximize(expr)

    def solve(self, time_limit_seconds: float = 59.0, *, exact: bool = False) -> str:
        """Run CBC and return the solve status.

        Calls ``model.optimize(max_seconds=time_limit_seconds)``, then maps
        the ``OptimizationStatus`` enum to the three strings the rest of mimirheim
        uses: ``"optimal"``, ``"feasible"``, or ``"infeasible"``.

        ``last_status_proved_infeasible`` records whether CBC actually proved
        the model unsatisfiable, because the returned string does not: several
        distinct outcomes collapse into ``"infeasible"`` and callers that only
        need "can I extract a schedule" are right not to care. A caller
        deciding what a failure *means* — as the full-charge probe does, where
        "no model can do this" and "the solver ran out of time" call for
        opposite responses — has to be able to tell them apart.

        CBC runs without preprocessing, because with it CBC has reported
        ``"optimal"`` for impossible values and for needlessly expensive plans.
        If that ends without a usable solution and without a proof that there
        is none, a second attempt uses preprocessing in the time that is left,
        because it sometimes finds a schedule where the first cannot. That
        answer is never reported as ``"optimal"``. See
        mimirheim/docs/adr/0001-cbc-solver-behind-a-protocol.md.

        CBC can also stop too early, at a plan that is further from the best
        than ``GAP``. It then goes on in the time that is left. See ADR 0001,
        "Going on when CBC stops too early".

        The values of all attempts are compared with the model. Values that
        break it are logged as an error and discarded.

        Args:
            time_limit_seconds: Wall-clock time budget for all attempts together.
            exact: Whether to look for the best solution itself, instead of one
                within ``GAP`` of it.

        Returns:
            ``"optimal"``, ``"feasible"``, or ``"infeasible"``.
        """
        started = time.monotonic()
        self._gap = 0.0 if exact else GAP
        self._m.max_mip_gap = self._gap
        status = self._attempt(time_limit_seconds * _FIRST_ATTEMPT_SHARE, preprocess=False)
        if status == "optimal":
            return self._close_gap(time_limit_seconds - (time.monotonic() - started))
        if status == "infeasible" and not self.last_status_proved_infeasible:
            remaining = time_limit_seconds - (time.monotonic() - started)
            if remaining > 0.0:
                status = self._attempt(remaining, preprocess=True)
                # Its proof that there is no solution is not trusted either.
                self.last_status_proved_infeasible = False
                if status == "optimal":
                    status = "feasible"
        return status

    def _close_gap(self, time_limit_seconds: float) -> str:
        """Go on solving if the plan that CBC calls optimal is not as good as promised.

        CBC starts from the plan that it found. The better of the two plans is
        kept, so going on never makes the result worse.

        Args:
            time_limit_seconds: Wall-clock time that is left.

        Returns:
            ``"optimal"``, or ``"feasible"`` if that did not succeed in time.
        """
        first = self._plan
        assert first is not None
        if first.is_close_enough(self._gap):
            return "optimal"

        best = first
        if time_limit_seconds > 0.0:
            # An amount instead of a share, because CBC takes the share of an
            # objective without its constant. The objective ends up between these
            # two, so the smaller one is safe, and zero if the sign can change.
            ends = (abs(first.objective), abs(first.bound))
            smallest = min(ends) if first.objective * first.bound > 0.0 else 0.0
            usual_amount = self._m.max_mip_gap_abs
            self._m.max_mip_gap = 0.0
            self._m.max_mip_gap_abs = max(self._gap * smallest, _NEGLIGIBLE_GAP)
            self._attempt(time_limit_seconds, preprocess=False)
            self._m.max_mip_gap = self._gap
            self._m.max_mip_gap_abs = usual_amount
            # There is a plan, so a proof that there is none would be wrong.
            self.last_status_proved_infeasible = False
            if self._plan is not None:
                best = self._better(first, self._plan)
        self._plan = best
        if best.is_close_enough(self._gap):
            return "optimal"
        logger.warning(
            "No proof within the time limit that the plan is within %g percent of the "
            "best: its objective is %.4f, and the best possible one may be %.4f.",
            100 * self._gap,
            best.objective,
            best.bound,
        )
        return "feasible"

    def _better(self, a: Plan, b: Plan) -> Plan:
        """Return the better of two plans, with the better proof of the two."""
        # Both proofs are about the same model, so the one that leaves less room counts.
        if self._m.sense == mip.MAXIMIZE:
            best, bound = max(a, b, key=lambda plan: plan.objective), min(a.bound, b.bound)
        else:
            best, bound = min(a, b, key=lambda plan: plan.objective), max(a.bound, b.bound)
        return replace(best, bound=bound)

    def _attempt(self, time_limit_seconds: float, *, preprocess: bool) -> str:
        """Run CBC once, and discard its values if they break the model.

        Args:
            time_limit_seconds: Wall-clock time budget for this attempt.
            preprocess: Whether CBC may simplify the model first.

        Returns:
            ``"optimal"``, ``"feasible"``, or ``"infeasible"``.
        """
        self._plan = None
        self._m.preprocess = 1 if preprocess else 0
        status = self._m.optimize(max_seconds=min(time_limit_seconds, _MAX_SECONDS))
        self.last_status_proved_infeasible = status in (
            MipStatus.INFEASIBLE,
            MipStatus.INT_INFEASIBLE,
        )
        if status not in (MipStatus.OPTIMAL, MipStatus.FEASIBLE):
            # Includes NO_SOLUTION_FOUND, UNBOUNDED and ERROR: there is nothing
            # to extract a schedule from.
            return "infeasible"
        size, place = self._largest_violation()
        if size > VIOLATION_TOLERANCE:
            # After a reset there are no values left that could be read.
            self._m.reset()
            logger.error(
                "The solver returned values that break the model by %g (%s); they are not used.",
                size,
                place,
            )
            return "infeasible"
        self._plan = Plan(
            values=ffi.unpack(cbclib.Cbc_getColSolution(self._m.solver._model), self._m.num_cols),
            objective=float(self._m.objective_value),
            bound=float(self._m.objective_bound),
        )
        return "optimal" if status == MipStatus.OPTIMAL else "feasible"

    def _largest_violation(self) -> tuple[float, str]:
        """Compare the values of the last solve with the model that CBC holds.

        Reads rows and bounds from CBC in bulk, because going through the
        objects of python-mip takes many times longer.

        Returns:
            How far the worst value lies outside its rule, and which rule that
            is. Infinity if CBC returned something that is not a number.
        """
        model = self._m.solver._model
        num_cols = self._m.num_cols
        x = ffi.unpack(cbclib.Cbc_getColSolution(model), num_cols)
        lower = ffi.unpack(cbclib.Cbc_getColLower(model), num_cols)
        upper = ffi.unpack(cbclib.Cbc_getColUpper(model), num_cols)
        if not all(map(math.isfinite, x)):
            return math.inf, "a value that is not finite"

        worst, place = 0.0, "nothing"
        for i, (value, low, high) in enumerate(zip(x, lower, upper, strict=True)):
            outside = max(low - value, value - high)
            if outside > worst:
                worst, place = outside, f"bound of variable {i}"
            if cbclib.Cbc_isInteger(model, i) and abs(value - round(value)) > worst:
                worst, place = abs(value - round(value)), f"whole number of variable {i}"
        for row in range(self._m.num_rows):
            size = cbclib.Cbc_getRowNz(model, row)
            columns = ffi.unpack(cbclib.Cbc_getRowIndices(model, row), size)
            factors = ffi.unpack(cbclib.Cbc_getRowCoeffs(model, row), size)
            excess = sum(f * x[i] for f, i in zip(factors, columns, strict=True))
            excess -= cbclib.Cbc_getRowRHS(model, row)
            sense = cbclib.Cbc_getRowSense(model, row)
            outside = excess if sense == b"L" else -excess if sense == b"G" else abs(excess)
            if outside > worst:
                worst, place = outside, f"row {row}"
        return worst, place

    def var_value(self, var: Any) -> float:
        """Return the solver-assigned value of a variable.

        Args:
            var: A ``mip.Var`` handle returned by ``add_var``, or an expression
                of such variables.

        Returns:
            The numeric value of the variable in the current solution.
        """
        if self._plan is None:
            raise TypeError("There is no solution to read a value from.")
        values = self._plan.values
        if isinstance(var, mip.LinExpr):
            return float(var.const + sum(f * values[v.idx] for v, f in var.expr.items()))
        return values[var.idx]

    def add_sos2(self, variables: list[Any], weights: list[float]) -> None:
        """Enforce SOS2 adjacency on ``variables`` via binary auxiliary variables.

        See ADR 0001, "SOS2", for the constraint derivation. Relies only on
        ``self.add_var`` and ``self.add_constraint``, both defined by the
        ``SolverBackend`` Protocol, so any future backend can inherit or copy
        it unchanged.

        Args:
            variables: List of solver variable handles to constrain. Must
                contain at least two elements.
            weights: Numeric ordering values (one per variable). Not used by
                this implementation (ordering is implied by index), but must
                be provided for Protocol conformance and documentation.
        """
        add_sos2_binaries(self, variables)

    def objective_value(self) -> float:
        """Return the objective function value from the most recent solve.

        Returns:
            The objective value, or 0.0 if no solve has completed.
        """
        return self._plan.objective if self._plan is not None else 0.0

    def keep_solution(self) -> Plan | None:
        """Return the plan of the last solve, or None if it found none."""
        return self._plan

    def restore_solution(self, solution: Plan) -> None:
        """Use a kept plan again, valued by the objective that is set now.

        Args:
            solution: A plan from ``keep_solution``.
        """
        self._plan = solution
        # Nothing is proven about this plan for the current objective.
        unproven = math.inf if self._m.sense == mip.MAXIMIZE else -math.inf
        self._plan = replace(
            solution, objective=self.var_value(self._m.objective), bound=unproven
        )

    def suggest_start(self, values: Sequence[tuple[Any, float]]) -> None:
        """Hand the values to CBC as a MIP start.

        CBC fixes them in a copy of the model and solves that. If that has no
        solution, it releases the values that are zero and tries once more. The
        model itself keeps its bounds. See ADR 0001, "A start".

        Args:
            values: Integer variables with their suggested value.
        """
        # python-mip adds a zero for every integer variable that is left out.
        self._m.start = list(values)

    def model_stats(self) -> tuple[int, int, int, int]:
        """Return a summary of the built model's size.

        Returns:
            ``(num_cols, num_rows, num_int, num_nz)``.
        """
        return (
            self._m.num_cols,
            self._m.num_rows,
            self._m.num_int,
            self._m.num_nz,
        )

    def describe(self) -> str:
        """Return the solver, its version and its settings, for the log at startup."""
        # 0 is how CBC is told to use one thread, see __init__.
        threads = {0: "1", -1: "all"}.get(self._m.threads, str(self._m.threads))
        return (
            f"CBC (cbcbox {version('cbcbox')}), threads={threads}, "
            f"gap={self._gap:g}, preprocess=off (on for a second attempt)"
        )
