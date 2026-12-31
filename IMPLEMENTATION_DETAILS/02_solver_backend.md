# 2. Solver backend

**Decision: CBC (COIN-OR Branch and Cut), abstracted interface**

mimirheim uses [CBC](https://github.com/coin-or/Cbc) (free, Eclipse Public Licence 2.0) via the
[`python-mip`](https://www.python-mip.com/) package for MILP solving. CBC is bundled as a
compiled shared library inside `python-mip`; no external binary installation is required.

## Rationale

The benchmark scenario `prosumer_ev_48h` (192 time steps, 768 binary variables) was measured
under both solvers on the same model:

| Solver | Method | Total time |
|---|---|---|
| HiGHS via `highspy` | Python API (addVar/addConstr) | ~21 s |
| HiGHS | CLI from MPS file | ~6 s |
| CBC | CLI from MPS file | **~0.2 s** |
| CBC via `python-mip` | Python API | **~1 s** |

The dominant cause is cut generation. CBC's aggressive Gomory cuts are highly effective on the
temperature-coupled binary chains that thermal device constraints (boiler, combi heat pump, space
heating HP) produce. At the root node, CBC tightens the LP relaxation enough to prove optimality
with very few branch-and-bound nodes. HiGHS converges slowly on the same structure.

A secondary cause is model-build overhead: `highspy` adds variables and constraints one at a time
via FFI calls, producing approximately 8 seconds of pure Python→C++ overhead at 192 steps before
the solver even starts. `python-mip` via CBC has similar call-by-call overhead but the solver
itself is so much faster that it dominates less.

CBC is free, redistributable, and well-established (it is the default solver in PuLP and many
other open-source optimisation tools). No licence management is required.

The measurements above are the record of that decision. HiGHS was removed from the codebase once
CBC had replaced it; the `SolverBackend` Protocol remains so that another backend can be
substituted without touching model-building code.

## Configurable time limit

A `time_limit_seconds` cap prevents the solver from blocking the re-solve loop. It is set by
`solver.time_limit_seconds` in the config (default: 59 s) and is threaded from `build_and_solve`
into `SolverBackend.solve`. If the limit is hit, CBC returns the best incumbent found so far. This
is acceptable for a rolling-horizon strategy — a slightly suboptimal schedule is better than no
schedule.

The cap covers the whole solve cycle, not one solver invocation. `minimize_consumption` is
lexicographic and solves twice: `ObjectiveBuilder.build` runs the phase-1 volume minimisation
internally and returns the unspent half of the budget, which `build_and_solve` passes to the
phase-2 solve. The total therefore stays inside the configured limit.

## SolverBackend interface

The solver is not called directly from device or objective code. All interactions go through a
thin `SolverBackend` Protocol so any compliant backend can be substituted without touching
model-building code:

```python
# mimirheim/core/solver_backend.py
from typing import Any, Protocol

class SolverBackend(Protocol):
    last_status_proved_infeasible: bool  # tells a proof apart from running out of time
    def add_var(self, lb: float = 0.0, ub: float = 1e30, integer: bool = False) -> Any: ...
    def add_constraint(self, expr) -> None: ...
    def set_objective_minimize(self, expr) -> None: ...
    def set_objective_maximize(self, expr) -> None: ...
    def solve(self, time_limit_seconds: float) -> str: ...   # returns "optimal" | "feasible" | "infeasible"
    def var_value(self, var: Any) -> float: ...
    def add_sos2(self, variables: list[Any], weights: list[float]) -> None: ...
    def objective_value(self) -> float: ...
    def keep_solution(self) -> Any: ...
    def restore_solution(self, solution: Any) -> None: ...
    def model_stats(self) -> tuple[int, int, int, int]: ...
```

`ModelContext.solver` is typed as `SolverBackend`. The concrete implementation is
`CBCSolverBackend`, which wraps `mip.Model`. Device classes never import `mip` directly.

## python-mip API mapping

| `SolverBackend` method | `python-mip` equivalent |
|---|---|
| `add_var(lb, ub, integer)` | `model.add_var(lb=lb, ub=ub, var_type=INTEGER\|CONTINUOUS)` |
| `add_constraint(expr)` | `model += expr` |
| `set_objective_minimize(expr)` | `model.objective = mip.minimize(expr)` |
| `set_objective_maximize(expr)` | `model.objective = mip.maximize(expr)` |
| `solve(t)` | `model.optimize`, once or twice within `t`, then check the values and the gap and map `OptimizationStatus` |
| `var_value(var)` | `var.x` |
| `objective_value()` | `model.objective_value` |
| `add_sos2(vars, weights)` | Binary emulation (see below) |

## SOS2 implementation

`python-mip` does not expose a native SOS2 constraint API that maps cleanly to the
`SolverBackend` Protocol. The `add_sos2` method is implemented via a binary emulation that relies
only on `add_var` and `add_constraint`, so it is portable across any backend:

```
For N weight variables w[0..N-1], create N-1 binary variables b[0..N-2]:
    sum(b_i) == 1                       (exactly one segment active)
    w[0]   <= b[0]
    w[i]   <= b[i-1] + b[i]             (interior variables)
    w[N-1] <= b[N-2]
```

When `b[i] = 1`, only `w[i]` and `w[i+1]` can be nonzero; all others are forced to zero by
their upper-bound constraints. This correctly models piecewise-linear interpolation along a
single segment at a time.

## CBC tuning parameters

`CBCSolverBackend.__init__` (`mimirheim/core/solver_backend.py`) sets several CBC parameters beyond the defaults, each justified by a specific benchmark observation:

- **`preprocess`** is off in the first attempt of every solve and on in the second, which runs only when the first finds nothing usable. With preprocessing, CBC can report `optimal` for values that break the model, or for a plan that is needlessly expensive. `solve` sets it, not `__init__`. The reasons and measurements are in `mimirheim/docs/adr/0001-cbc-solver-behind-a-protocol.md`.
- **`boundPropMaxRounds`** is the number of variables in the model, and at most 100, which is CBC's default. Before it solves, CBC narrows the range of each variable in rounds: the limits of one variable give tighter limits for the next. In a loop, such as charging and discharging with losses, each round may win only a little less than the one before. The CBC in `cbcbox` 2.937 reports the model as infeasible when the progress has not halved over as many rounds as there are variables (at least 10). That is not a proof: a house with an empty battery and no import got no schedule, although leaving the battery at rest is one. With this limit CBC never gets that far. It keeps the ranges found so far, which are right, and the solve itself decides whether a schedule exists. Models of 100 variables or more, which includes any battery household from about 15 steps, are solved exactly as before. CBC fixed this on 17 December 2026 (commit `c2c2350`, `CbcBoundPropagation.cpp`), so the setting can go once the bundled CBC has that commit. CBC also tightens ranges inside its search tree, with the same wrong conclusion and without a limit on the rounds. No wrong answer from that has been seen.
- **`max_mip_gap = 5e-3`** (accept a solution within 0.5% of the true optimum). For a residential energy schedule this is imperceptible in practice — on a EUR 50/day schedule the error is at most 25 cents. The threshold must be at least as large as the model's natural integrality gap, the gap that branch-and-bound cannot close within the 59-second wall-clock limit: the `prosumer_ev_48h` benchmark (192 steps, 768 binary variables) has an integrality gap of approximately 0.18%. 0.5% gives comfortable margin above the observed gap across all benchmark scenarios, so CBC exits as soon as it has a good solution rather than spending the remaining budget proving negligible improvements.
- **Going on when CBC stops too early.** CBC takes the 0.5% of the objective without its constant part, because `python-mip` adds that part afterwards. Example: CBC stops at -7.407 with a proof that nothing is below -7.438, which is 0.4%. With the constant of 7.736 the plan costs 0.329 and the best could cost 0.298, which is 10%. So `solve` compares the objective and the bound itself, constant included. If they are more than 0.5% apart, it runs CBC again in the time that is left, starting from the plan it has (CBC does that by itself) and with the allowed difference as an amount (`max_mip_gap_abs`). The better plan of the two is kept, and the better bound. If the difference is still too large at the time limit, the plan is used, the status is `feasible` and a warning is logged. A difference of up to 0.001 EUR/h (0.025 cents at 15-minute steps) is always accepted, because near an objective of zero every difference is a large percentage. The measurements are in `mimirheim/docs/adr/0001-cbc-solver-behind-a-protocol.md`.
- **`emphasis = mip.SearchEmphasis.FEASIBILITY`** (prioritise finding a first feasible integer solution). On the 672-step `worst_case_7d` scenario, the default heuristic budget is too small to find any feasible solution within 59 seconds. This setting runs 50 feasibility pump passes and enables proximity search before branching, bringing time-to-first-feasible from over 59 seconds to a few seconds on that scenario. It has no effect on the gap acceptance threshold above.
- **`threads = -1`** by default (use all available CPU cores) — appropriate for a dedicated home server otherwise idle between solve cycles. `1` is passed on as `0`, which lets CBC search without a worker thread. In 116 random households and benchmarks of 24 to 72 hours that was as fast as one worker.
- **Known wait with worker threads.** About one in two thousand solves takes 10 seconds longer. The result is right. At the end of the search the main thread tells each worker to stop, with a signal that is lost when the worker is about to start waiting (`CbcBaseModel::waitForThreadsInTree` and `CbcThread::waitThread` in `CbcThread.cpp`, which use different locks). The worker then looks again after its fixed wait of 10 seconds. It can only be fixed in CBC, so it is accepted. `threads: 1` does not have it.
- **`INT_PARAM_ROUND_INT_VARS` (LP-rounding heuristic), set via the low-level `cbclib` C binding** since `python-mip` exposes no high-level property for it. After solving the LP relaxation at each branch-and-bound node, CBC rounds fractional binary variables to the nearest integer and checks feasibility. Near-zero cost, and a fast fallback when the feasibility pump does not converge immediately — without it, some models with many near-integer LP solutions spend extra time in the tree before a first feasible incumbent appears.
