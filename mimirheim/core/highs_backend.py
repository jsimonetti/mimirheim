"""HiGHS implementation of the ``SolverBackend`` protocol.

``solver.backend: highs`` selects it. It exists next to ``CBCSolverBackend`` only to
compare the two in production; the better one stays. That is why this module has its
own variables and expressions and does not use ``python-mip``: either backend can be
removed without touching the other.

The model is kept in plain Python and given to HiGHS in one call per solve. One
library call per variable and constraint made the first HiGHS backend slow, see
ADR 0001, "Context".

What this module does not do:
- Offer the settings of HiGHS as configuration. Presolve gives wrong answers on these
  models, so a setting for it would only be a trap.
- Detect a plan that HiGHS wrongly calls optimal. Like for CBC, the values are checked
  against the model, and such a plan obeys it.
"""

from __future__ import annotations

import logging
import math
import os
import time
from collections.abc import Sequence
from dataclasses import replace
from typing import Any

import highspy
import numpy as np

from mimirheim.core.solver_backend import (
    GAP,
    VIOLATION_TOLERANCE,
    Plan,
    add_sos2_binaries,
)

logger = logging.getLogger("mimirheim.solver")

# The protocol uses 1e30 for "no bound". HiGHS has its own value for that.
_NO_BOUND = 1e30

# The gap as an amount, in the unit of the objective. It must be this small, because
# the solve that looks for the fastest recovery has an objective below 0.001.
_ABSOLUTE_GAP = 1e-6

# HiGHS lets an integer variable be this far from a whole number. With its default of
# 1e-6 it once claimed that a household without any fault had no solution.
_INTEGER_TOLERANCE = 1e-7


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
        self._plan: Plan | None = None
        # Values of integer variables to begin the next solve with, by index.
        self._start: dict[int, float] = {}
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
        """Set the objective. A plain number changes nothing, as with CBC."""
        self._set_objective(expr, maximize=False)

    def set_objective_maximize(self, expr: Any) -> None:
        """Set the objective. A plain number changes nothing, as with CBC."""
        self._set_objective(expr, maximize=True)

    def _set_objective(self, expr: Any, *, maximize: bool) -> None:
        if isinstance(expr, _Expression):
            self._objective = expr
            self._maximize = maximize

    def solve(self, time_limit_seconds: float = 59.0, *, exact: bool = False) -> str:
        """Run HiGHS once and return the status.

        There is no second attempt as for CBC: HiGHS found a first plan in every
        benchmark. A solve begins with the plan of the one before, or with the values
        of ``suggest_start``.

        Args:
            time_limit_seconds: Wall-clock time, including handing over the model.
            exact: Whether to look for the best solution itself, instead of one
                within ``GAP`` of it.

        Returns:
            ``"optimal"``, ``"feasible"``, or ``"infeasible"``.
        """
        started = time.monotonic()
        gap = 0.0 if exact else GAP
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
        if worst > VIOLATION_TOLERANCE:
            logger.error(
                "The solver returned values that break the model by %g; they are not used.", worst
            )
            return "infeasible"

        objective = float(information.objective_function_value)
        # Without integer variables there is no search, and the optimum is its own proof.
        is_search = bool(integer.any())
        self._plan = Plan(
            values=values.tolist(),
            objective=objective,
            bound=float(information.mip_dual_bound) if is_search else objective,
        )
        proven = status == highspy.HighsModelStatus.kOptimal and self._plan.is_close_enough(gap)
        return "optimal" if proven else "feasible"

    def _set_options(self, highs: highspy.Highs, gap: float) -> None:
        """Set everything but the time limit. ADR 0001 has the measurements."""
        if HighsSolverBackend._threads_in_use not in (None, self._threads):
            highspy.Highs.resetGlobalScheduler(True)
        HighsSolverBackend._threads_in_use = self._threads
        options: dict[str, bool | float | str] = {
            "output_flag": False,
            # Presolve of 1.16.1 makes HiGHS call plans optimal that are 13 percent too
            # expensive, and call households impossible that have a schedule.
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

    def _set_start(self, highs: highspy.Highs, before: Plan | None, integer: Any) -> None:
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
        """Allow only two neighbours in ``variables`` above zero. HiGHS has no SOS2."""
        add_sos2_binaries(self, variables)

    def objective_value(self) -> float:
        """Return the objective of the last solution, or 0.0 without one."""
        return self._plan.objective if self._plan is not None else 0.0

    def keep_solution(self) -> Plan | None:
        """Return the plan of the last solve, or None if it found none."""
        return self._plan

    def restore_solution(self, solution: Plan) -> None:
        """Use a kept plan again, valued by the objective that is set now."""
        self._plan = solution
        # Nothing is proven about this plan for the current objective.
        unproven = math.inf if self._maximize else -math.inf
        self._plan = replace(solution, objective=self.var_value(self._objective), bound=unproven)

    def suggest_start(self, values: Sequence[tuple[Any, float]]) -> None:
        """Suggest values for integer variables. HiGHS drops a start that cannot work."""
        self._start = {index: value for var, value in values for index in var.terms}

    def model_stats(self) -> tuple[int, int, int, int]:
        """Return the number of variables, rows, integer variables and factors."""
        factors = sum(len(row.terms) for row in self._rows)
        return len(self._lower), len(self._rows), sum(self._integer), factors

    def describe(self) -> str:
        """Return the solver, its version and its settings, for the log at startup.

        The settings are read back from HiGHS, so the log shows what it really uses.
        """
        highs = highspy.Highs()
        self._set_options(highs, GAP)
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
