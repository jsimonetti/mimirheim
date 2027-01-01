"""The interface to the solver, and its implementation with HiGHS.

This module defines the ``SolverBackend`` Protocol, the only interface through which
the rest of mimirheim uses a MIP solver, and ``HighsSolverBackend``. Devices, the
objective and the model builder call the methods of the protocol and never import
``highspy``, so another solver would only change this module.

The model is kept in plain Python and given to HiGHS in one call per solve. One
library call per variable and constraint made the first HiGHS backend slow, see
ADR 0001, "Context".

What this module does not do:
- Offer the settings of HiGHS as configuration. Some of them give wrong answers on
  these models, see ``_set_options``.
- Detect a plan that HiGHS wrongly calls optimal. The values are checked against the
  model, and such a plan obeys it.
- Import any other ``mimirheim`` module.
"""

from __future__ import annotations

import logging
import math
import os
import time
from collections.abc import Sequence
from dataclasses import dataclass, replace
from typing import Any, Protocol, runtime_checkable

import highspy
import numpy as np

logger = logging.getLogger("mimirheim.solver")

# How far a returned value may lie outside a bound, a row or a whole number, in
# the unit of the variable or the row. The solver itself works to about 1e-6, and
# rounding an integer variable can multiply that by a coefficient such as a power
# limit. 1e-4 kW is 0.1 W, which no device can follow. See ADR 0001, "Tolerances".
_VIOLATION_TOLERANCE = 1e-4

# How far a plan may be from the best one, as a share of the objective.
_GAP = 5e-3

# The same as an amount, for objectives near zero, where a share means nothing.
# In the unit of the objective: at 15-minute steps 1e-3 EUR/h is 0.025 cents.
_NEGLIGIBLE_GAP = 1e-3

# The protocol uses 1e30 for "no bound". HiGHS has its own value for that.
_NO_BOUND = 1e30

# The gap as an amount, in the unit of the objective. It must be this small, because
# the solve that looks for the fastest recovery has an objective below 0.001.
_ABSOLUTE_GAP = 1e-6

# HiGHS lets an integer variable be this far from a whole number. With its default of
# 1e-6 it once claimed that a household without any fault had no solution.
_INTEGER_TOLERANCE = 1e-7


@dataclass(frozen=True)
class _Plan:
    """A usable solution.

    Attributes:
        values: Value of each variable, by index.
        objective: Value of the objective, including its constant.
        bound: The solver's proof that no solution has a better objective than this.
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

    All model-building code targets this Protocol, so another solver needs no change
    to a device or to the objective. ``HighsSolverBackend`` implements it.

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

        At most two adjacent variables (in the order of the list) may be above
        zero, so that a point lies on one segment of a piecewise-linear curve.

        The caller must also add the constraint that the variables add up to 1,
        and give each a lower bound of 0. An implementation may rely on both, and
        without them it can allow too much or too little. See ADR 0001, "SOS2".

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
        """Suggest values for some variables to the next ``solve()``.

        It is only a suggestion. The solver looks for a solution with these
        values and then goes on from there, so it can end with other values. If
        there is no such solution, it searches as if nothing was suggested. An
        integer variable that is left out counts as zero.

        Args:
            values: Integer variables with their suggested value, and for a curve of
                ``add_sos2`` the variable of the point to work in, with 1.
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


class _Row:
    """A constraint: ``low <= sum(factor * variable) <= high``."""

    __slots__ = ("high", "low", "terms")

    def __init__(self, terms: dict[int, float], low: float, high: float) -> None:
        self.terms = terms
        self.low = low
        self.high = high

    def __bool__(self) -> bool:
        raise TypeError("A constraint is not true or false before the solve.")


class _Expression:
    """A linear expression: a constant plus a factor for each variable, by index."""

    __slots__ = ("constant", "terms")

    def __init__(self, terms: dict[int, float], constant: float = 0.0) -> None:
        self.terms = terms
        self.constant = constant

    def _plus(self, other: Any, factor: float) -> _Expression:
        """Return ``self + factor * other``."""
        if not isinstance(other, _Expression):
            return _Expression(self.terms, self.constant + factor * float(other))
        terms = dict(self.terms)
        for index, value in other.terms.items():
            terms[index] = terms.get(index, 0.0) + factor * value
        return _Expression(terms, self.constant + factor * other.constant)

    def __add__(self, other: Any) -> _Expression:
        return self._plus(other, 1.0)

    __radd__ = __add__

    def __sub__(self, other: Any) -> _Expression:
        return self._plus(other, -1.0)

    def __rsub__(self, other: Any) -> _Expression:
        return (self * -1.0)._plus(other, 1.0)

    def __mul__(self, factor: float) -> _Expression:
        factor = float(factor)
        return _Expression({i: factor * v for i, v in self.terms.items()}, factor * self.constant)

    __rmul__ = __mul__

    def __truediv__(self, divisor: float) -> _Expression:
        return self * (1.0 / divisor)

    def __neg__(self) -> _Expression:
        return self * -1.0

    def __le__(self, other: Any) -> _Row:
        difference = self - other
        return _Row(difference.terms, -math.inf, -difference.constant)

    def __ge__(self, other: Any) -> _Row:
        difference = self - other
        return _Row(difference.terms, -difference.constant, math.inf)

    def __eq__(self, other: Any) -> Any:
        """Return a constraint, so an expression cannot be a dictionary key."""
        difference = self - other
        return _Row(difference.terms, -difference.constant, -difference.constant)


class HighsSolverBackend:
    """HiGHS-backed implementation of ``SolverBackend``.

    Args:
        threads: Number of threads, or -1 for all cores.
    """

    # HiGHS shares its threads between all models of a process, and their number is
    # fixed until they are released.
    _threads_in_use: int | None = None

    def __init__(self, threads: int = -1) -> None:
        self._threads = (os.cpu_count() or 1) if threads == -1 else max(1, threads)
        self._lower: list[float] = []
        self._upper: list[float] = []
        self._integer: list[int] = []
        self._rows: list[_Row] = []
        self._objective = _Expression({})
        self._maximize = False
        self._plan: _Plan | None = None
        # Values of integer variables to begin the next solve with, by index.
        self._start: dict[int, float] = {}
        # For each point of a curve, by the index of its variable: the binary variables
        # that choose a segment which this point lies on, with their values.
        self._at_point: dict[int, list[tuple[int, float]]] = {}
        self.last_status_proved_infeasible = False

    def add_var(self, lb: float = 0.0, ub: float = 1e30, integer: bool = False) -> Any:
        """Declare a new variable and return its handle."""
        self._lower.append(-math.inf if lb <= -_NO_BOUND else float(lb))
        self._upper.append(math.inf if ub >= _NO_BOUND else float(ub))
        self._integer.append(int(integer))
        return _Expression({len(self._lower) - 1: 1.0})

    def add_constraint(self, expr: Any) -> None:
        """Add a constraint, made by comparing expressions.

        Raises:
            TypeError: If ``expr`` is something else, such as a comparison of numbers.
        """
        if not isinstance(expr, _Row):
            raise TypeError(f"This is not a constraint: {expr!r}")
        self._rows.append(expr)

    def set_objective_minimize(self, expr: Any) -> None:
        """Set the objective. A plain number asks for any plan."""
        self._set_objective(expr, maximize=False)

    def set_objective_maximize(self, expr: Any) -> None:
        """Set the objective. A plain number asks for any plan."""
        self._set_objective(expr, maximize=True)

    def _set_objective(self, expr: Any, *, maximize: bool) -> None:
        if isinstance(expr, _Expression):
            self._objective = expr
            self._maximize = maximize

    def solve(self, time_limit_seconds: float = 59.0, *, exact: bool = False) -> str:
        """Run HiGHS once and return the status.

        A solve begins with the plan of the one before, or with the values of
        ``suggest_start``.

        Args:
            time_limit_seconds: Wall-clock time, including handing over the model.
            exact: Whether to look for the best solution itself, instead of one
                within ``_GAP`` of it.

        Returns:
            ``"optimal"``, ``"feasible"``, or ``"infeasible"``.
        """
        started = time.monotonic()
        gap = 0.0 if exact else _GAP
        before, self._plan = self._plan, None
        self.last_status_proved_infeasible = False

        lower, upper = np.array(self._lower), np.array(self._upper)
        integer = np.array(self._integer, dtype=np.int32)
        low = np.array([row.low for row in self._rows])
        high = np.array([row.high for row in self._rows])
        sizes = [len(row.terms) for row in self._rows]
        columns = np.array([i for row in self._rows for i in row.terms], dtype=np.int32)
        factors = np.array([f for row in self._rows for f in row.terms.values()], dtype=float)
        cost = np.zeros(len(lower))
        for index, value in self._objective.terms.items():
            cost[index] = value

        highs = highspy.Highs()
        self._set_options(highs, gap)
        sense = highspy.ObjSense.kMaximize if self._maximize else highspy.ObjSense.kMinimize
        # The constant goes along, so that HiGHS takes the gap of the whole objective.
        highs.passModel(
            len(lower),
            len(low),
            len(columns),
            int(highspy.MatrixFormat.kRowwise),
            int(sense),
            self._objective.constant,
            cost,
            lower,
            upper,
            low,
            high,
            np.concatenate(([0], np.cumsum(sizes, dtype=np.int32))).astype(np.int32),
            columns,
            factors,
            integer,
        )
        self._set_start(highs, before, integer)
        left = time_limit_seconds - (time.monotonic() - started)
        highs.setOptionValue("time_limit", max(1e-3, left))
        highs.run()

        status = highs.getModelStatus()
        information = highs.getInfo()
        if status == highspy.HighsModelStatus.kInfeasible:
            self.last_status_proved_infeasible = True
            return "infeasible"
        found = highspy.SolutionStatus.kSolutionStatusFeasible
        if information.primal_solution_status != found:
            # Out of time, or an error of HiGHS. Neither says that there is no plan.
            return "infeasible"

        values = np.array(highs.getSolution().col_value)
        rows = np.repeat(np.arange(len(low)), sizes)
        activity = np.bincount(rows, weights=factors * values[columns], minlength=len(low))
        # The worst of every rule: bounds, rows and whole numbers.
        excess = np.concatenate(
            [
                lower - values,
                values - upper,
                low - activity,
                activity - high,
                np.abs(values - np.round(values))[integer == 1],
            ]
        )
        worst = float(excess.max()) if np.isfinite(values).all() else math.inf
        if worst > _VIOLATION_TOLERANCE:
            logger.error(
                "The solver returned values that break the model by %g; they are not used.", worst
            )
            return "infeasible"

        objective = float(information.objective_function_value)
        # Without integer variables there is no search, and the optimum is its own proof.
        is_search = bool(integer.any())
        self._plan = _Plan(
            values=values.tolist(),
            objective=objective,
            bound=float(information.mip_dual_bound) if is_search else objective,
        )
        proven = status == highspy.HighsModelStatus.kOptimal and self._plan.is_close_enough(gap)
        if proven:
            return "optimal"
        logger.warning(
            "No proof within the time limit that the plan is within %g percent of the "
            "best: its objective is %.4f, and the best possible one may be %.4f.",
            100 * gap,
            self._plan.objective,
            self._plan.bound,
        )
        return "feasible"

    def _set_options(self, highs: highspy.Highs, gap: float) -> None:
        """Set everything but the time limit. See ADR 0001, "Wrong answers with the defaults"."""
        if HighsSolverBackend._threads_in_use not in (None, self._threads):
            highspy.Highs.resetGlobalScheduler(True)
        HighsSolverBackend._threads_in_use = self._threads
        options: dict[str, bool | float | str] = {
            "output_flag": False,
            # With presolve and its default integer tolerance, HiGHS 1.16.1 called plans
            # optimal that were 13 percent too expensive. Either one of these two lines
            # prevents that, and presolve saves no time. See ADR 0001.
            "presolve": "off",
            "mip_feasibility_tolerance": _INTEGER_TOLERANCE,
            "mip_rel_gap": gap,
            "mip_abs_gap": _ABSOLUTE_GAP,
            "threads": self._threads,
            "parallel": "on" if self._threads > 1 else "off",
        }
        for name, value in options.items():
            if highs.setOptionValue(name, value) != highspy.HighsStatus.kOk:
                raise ValueError(f"HiGHS does not accept {value!r} for {name}.")

    def _set_start(self, highs: highspy.Highs, before: _Plan | None, integer: Any) -> None:
        """Give HiGHS the suggested values, or else the plan of the last solve."""
        if self._start:
            # An integer variable that was left out counts as zero, as the protocol says.
            indices = np.flatnonzero(integer).astype(np.int32)
            values = [self._start.get(int(i), 0.0) for i in indices]
        elif before is not None:
            indices = np.arange(len(before.values), dtype=np.int32)
            values = before.values
        else:
            return
        self._start = {}
        highs.setSolution(len(indices), indices, np.array(values, dtype=float))

    def var_value(self, var: Any) -> float:
        """Return the value of a variable or an expression in the last solution."""
        if self._plan is None:
            raise TypeError("There is no solution to read a value from.")
        values = self._plan.values
        return float(var.constant + sum(f * values[i] for i, f in var.terms.items()))

    def add_sos2(self, variables: list[Any], weights: list[float]) -> None:
        """Allow only two neighbours in ``variables`` above zero, with binary variables.

        HiGHS has no SOS2 constraints. The rules below are right only if the caller
        also adds ``sum(variables) == 1`` and no variable can be negative. See ADR 0001,
        "SOS2".

        Args:
            variables: The weights of the curve, in order. At least two.
            weights: Not used: the order of ``variables`` says which ones are neighbours.

        Raises:
            ValueError: If there are fewer than two variables.
        """
        n = len(variables)
        if n < 2:
            raise ValueError(
                f"add_sos2 requires at least 2 variables, got {n}."
            )
        # Segment i is the line between points i and i+1. Each gets a number in base two.
        # These numbers are a Gray code: from one segment to the next, one digit changes
        # (00, 01, 11, 10). Ordinary counting changes two digits from 01 to 10.
        n_segments = n - 1
        codes = [i ^ (i >> 1) for i in range(n_segments)]
        for position in range((n_segments - 1).bit_length()):
            # digit: 0 or 1, no unit. The solver chooses it. All digits together are the
            # number of the segment that the operating point lies on.
            digit = self.add_var(lb=0.0, ub=1.0, integer=True)
            only_with_1, only_with_0 = [], []
            for i, variable in enumerate(variables):
                # The segments that touch point i: two, or one at an end of the curve.
                touching = {codes[s] >> position & 1 for s in (i - 1, i) if 0 <= s < n_segments}
                if touching == {1}:
                    only_with_1.append(variable)
                elif touching == {0}:
                    only_with_0.append(variable)
            # Weights (shares from 0 to 1) are zero if their point touches only segments
            # with the other digit. A point between a 0 and a 1 gets no rule here. Over
            # all digits, only the two ends of the chosen segment are left.
            self.add_constraint(sum(only_with_1) <= digit)
            self.add_constraint(sum(only_with_0) <= 1 - digit)
            for i, variable in enumerate(variables):
                # Point i is the end of segment i - 1, and the first point begins segment 0.
                value = codes[max(i - 1, 0)] >> position & 1
                for index in variable.terms:
                    at_point = self._at_point.setdefault(index, [])
                    at_point += [(i_digit, float(value)) for i_digit in digit.terms]

    def objective_value(self) -> float:
        """Return the objective of the last solution, or 0.0 without one."""
        return self._plan.objective if self._plan is not None else 0.0

    def keep_solution(self) -> _Plan | None:
        """Return the plan of the last solve, or None if it found none."""
        return self._plan

    def restore_solution(self, solution: _Plan) -> None:
        """Use a kept plan again, valued by the objective that is set now."""
        self._plan = solution
        # Nothing is proven about this plan for the current objective.
        unproven = math.inf if self._maximize else -math.inf
        self._plan = replace(solution, objective=self.var_value(self._objective), bound=unproven)

    def suggest_start(self, values: Sequence[tuple[Any, float]]) -> None:
        """Suggest a start. HiGHS drops one that cannot work."""
        self._start = {}
        for var, value in values:
            for index in var.terms:
                if index not in self._at_point:
                    self._start[index] = value
                elif value:
                    self._start.update(self._at_point[index])

    def model_stats(self) -> tuple[int, int, int, int]:
        """Return the number of variables, rows, integer variables and factors."""
        factors = sum(len(row.terms) for row in self._rows)
        return len(self._lower), len(self._rows), sum(self._integer), factors

    def describe(self) -> str:
        """Return the solver, its version and its settings, for the log at startup.

        The settings are read back from HiGHS, so the log shows what it really uses.
        """
        highs = highspy.Highs()
        self._set_options(highs, _GAP)
        names = (
            "threads",
            "parallel",
            "presolve",
            "mip_rel_gap",
            "mip_abs_gap",
            "mip_feasibility_tolerance",
        )
        settings = ", ".join(f"{name}={highs.getOptionValue(name)[1]}" for name in names)
        return f"HiGHS {highs.version()}, {settings}"
