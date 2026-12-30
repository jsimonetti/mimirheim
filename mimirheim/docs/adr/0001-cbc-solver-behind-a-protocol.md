# CBC as the solver, behind a protocol

Status: accepted
Date: 2026-12-30 (recorded; the decision was taken earlier, in plans 04, 23 and 32-37)

## Context

The first version solved with HiGHS through `highspy`. Models with thermal devices were too slow: hot water tanks and buildings couple the on/off choice of every step to the next one. Measurements at the time of the change, on the `prosumer_ev_48h` benchmark (192 steps, 768 binary variables):

| Method | Total time |
|---|---|
| HiGHS through `highspy` | about 21 s, of which about 8 s to build the model |
| HiGHS command line, from an MPS file | about 6 s |
| CBC through `python-mip` | about 1 s |
| CBC command line, from an MPS file | about 0.2 s |

CBC is fast here because it generates Gomory cuts aggressively, and these work well on long chains of binaries coupled by a temperature. The `highspy` build time came from one library call per variable and constraint.

## Decision

mimirheim solves with CBC through `python-mip`, which bundles the solver. All model code talks to the `SolverBackend` protocol and never imports `mip`.

- **Gap 0.5 %.** The gap that branching cannot close within the time limit is about 0.18 % on `prosumer_ev_48h`. A smaller setting spends the rest of the time budget proving improvements that nobody notices.
- **Search for a feasible solution first.** With the default settings, a 672-step household had no solution at all after 59 seconds. With this setting the first one came in a few seconds.
- **SOS2 is emulated with binary variables**, using only `add_var` and `add_constraint`. This is deliberate and works with any solver.
- **Reading a variable without a solution is an error.** `var_value` does not guard against the missing value, because a guard would hide a bug in the caller.
- **Binaries are integer variables with bounds 0 and 1.** The binary type of `python-mip` ignores the bounds that are passed, which could hide a mistake.
- **A constant objective is skipped**, because `python-mip` does not accept a plain number as objective.

## Rejected options

- **HiGHS.** It competes well on larger, sparser problems, but is slow on this type of model.
- **A gap of 0.1 %.** Suggested at first. It is below the measured 0.18 %, so some solves would run until the time limit.

## Consequences

- Solvers choose differently between schedules of equal cost, so a change of solver, solver version or tuning can change the schedules of golden scenarios. The goldens compare outcomes, not schedules, and accept a difference of 0.5 % in the objective. Such a change is acceptable when every status is still `optimal`, no objective is more than 0.1 % worse, and the schedules obey the physical rules. A scenario that becomes infeasible is never acceptable: look for reversed constraints or bounds first.
- 72 hours is the longest horizon at which CBC reliably solves the worst-case household within 59 seconds. The seven-day benchmark (672 steps, about 24,000 binaries) was dropped: HiGHS was killed on it and CBC does not finish it in time.
- Solve time depends mostly on the number of binaries per step and on how many steps are coupled. When a model gets too slow, look there first.
- The `.mps` files in `tests/benchmarks/` hold the benchmark models in a format that other solvers can read, for a future comparison.
