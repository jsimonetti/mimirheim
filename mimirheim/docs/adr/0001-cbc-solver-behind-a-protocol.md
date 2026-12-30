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
- **The gap counts the whole objective.** CBC leaves out the constant part of the objective, so it can stop at a plan that is further from the best than 0.5 %: 10 % in one small household. mimirheim checks the gap itself and, when it is too large, lets CBC go on in the time that is left. A plan that is still outside the gap at the time limit is used and reported as `feasible`. IMPLEMENTATION_DETAILS section 2 explains how.
- **No preprocessing in the first attempt.** With it, the CBC in `mip` 2.0.2 sometimes reports `optimal` for values that break the model, such as 8.3 kW from a 4 kW battery, or for a valid plan that is needlessly expensive. It does so with default settings too, in a model of 22 rows. Seen with a battery's full charge, a car's departure target and an almost full car. The cause inside CBC is not known, so this applies to every solve.
- **A second attempt with preprocessing, only when the first finds nothing.** Without preprocessing, one of 23 random houses with a combi heat pump had no schedule after 59 seconds, and with it the first one came in 0.1 seconds. No other setting of CBC that was tried helped. The first attempt gets 80 % of the time budget. The answer of the second is reported as `feasible`, because its claim that a plan is optimal, or that none exists, cannot be trusted.
- **A limit on tightening before the solve.** CBC could report a small model as infeasible while it has a solution, because it took slow progress for a proof. The limit prevents that and does not change models of 100 variables or more. IMPLEMENTATION_DETAILS section 2 explains it under `boundPropMaxRounds`.
- **Values are checked after every attempt.** The backend compares them with the bounds, rows and whole numbers of the model, with a tolerance of 1e-4 (0.1 W). The check takes 33 ms for the 72-hour worst case. Values outside the tolerance are logged as an error and discarded.
- **Search for a feasible solution first.** With the default settings, a 672-step household had no solution at all after 59 seconds. With this setting the first one came in a few seconds.
- **SOS2 is emulated with binary variables**, using only `add_var` and `add_constraint`. This is deliberate and works with any solver.
- **Reading a variable without a solution is an error.** `var_value` does not guard against the missing value, because a guard would hide a bug in the caller.
- **Binaries are integer variables with bounds 0 and 1.** The binary type of `python-mip` ignores the bounds that are passed, which could hide a mistake.
- **A constant objective is skipped**, because `python-mip` does not accept a plain number as objective.

## Rejected options

- **HiGHS.** It competes well on larger, sparser problems, but is slow on this type of model.
- **Preprocessing on, and a second attempt only when the check fails.** Faster, but the check cannot see a plan that is only too expensive.
- **A gap of 0.1 %.** Suggested at first. It is below the measured 0.18 %, so some solves would run until the time limit.
- **Giving CBC the constant**, as a variable fixed at 1. A constant that makes the objective larger would then let CBC stop earlier than it does now, with worse plans.

## Consequences

- Solving without preprocessing takes longer. With one thread the worst-case household takes about as long for 24 hours, 3.0 s instead of 1.4 s for 48 hours, and 15 s instead of 4 s for 72 hours. Other settings of CBC did not win that back.
- A tighter model did win it back: since the limits of a tank are rounded to temperatures it can reach (`IMPLEMENTATION_DETAILS/08_mip_model_design.md`, "Which temperatures a tank can reach"), the worst case takes 1.5 s for 48 hours and 2.1 s for 72 hours, still without preprocessing. When CBC finds no schedule for an on/off device, look for limits that can be rounded like this before changing its settings.
- Not detected: a valid plan that CBC wrongly calls optimal in the first attempt, with a bound that is wrong too, and a wrong proof that there is no solution. The first was not seen without preprocessing. The second was seen once, with a cause that the limit on tightening removes.
- Going on is rare at real horizons. In 270 random households of 24, 48 and 72 hours, with one thread, it was needed in 3 of 568 solves that CBC called optimal. Those took 7 to 19 s longer, all solves together 1.4 %. It costs the most when the objective is close to zero, which was the case for about 2 % of the plans: `prosumer_ev_48h` takes 0.7 s instead of 0.3 s. With the constant changed so that every plan costs 2.5 cents, going on was needed for 43 of 108 plans and doubled the solve time of the whole set. Most of them took a few seconds at most, but 5 ran until the time limit, with little or no gain.
- Solvers choose differently between schedules of equal cost, so a change of solver, solver version or tuning can change the schedules of golden scenarios. The goldens compare outcomes, not schedules, and accept a difference of 0.5 % in the objective. Such a change is acceptable when every status is still `optimal`, no objective is more than 0.1 % worse, and the schedules obey the physical rules. A scenario that becomes infeasible is never acceptable: look for reversed constraints or bounds first.
- 72 hours is the longest horizon at which CBC reliably solves the worst-case household within 59 seconds. The seven-day benchmark (672 steps, about 24,000 binaries) was dropped: HiGHS was killed on it and CBC does not finish it in time.
- Solve time depends mostly on the number of binaries per step and on how many steps are coupled. When a model gets too slow, look there first.
- The `.mps` files in `tests/benchmarks/` hold the benchmark models in a format that other solvers can read, for a future comparison.
