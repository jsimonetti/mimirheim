# CBC as the solver, behind a protocol

Status: accepted
Date: 2026-12-30 (recorded; the decision was taken earlier, in plans 04, 23 and 32-37)
Extended: 2026-12-30, with the model details that were in IMPLEMENTATION_DETAILS
Extended: 2026-12-31, with the tolerance of CBC and factors near zero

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
- **The gap counts the whole objective.** CBC leaves out the constant part of the objective, so it can stop at a plan that is further from the best than 0.5 %: 10 % in one small household. mimirheim checks the gap itself and, when it is too large, lets CBC go on in the time that is left. A plan that is still outside the gap at the time limit is used and reported as `feasible`. See "Going on when CBC stops too early" below.
- **No preprocessing in the first attempt.** With it, CBC sometimes reports `optimal` for values that break the model, such as 8.3 kW from a 4 kW battery, or for a valid plan that is needlessly expensive. It does so with default settings too, in a model of 22 rows. Seen with a battery's full charge, a car's departure target and an almost full car. The cause inside CBC is not known, so this applies to every solve. `cbcbox` 2.939 still does it.
- **A second attempt with preprocessing, only when the first finds nothing.** Without preprocessing, one of 23 random houses with a combi heat pump had no schedule after 59 seconds, and with it the first one came in 0.1 seconds. No other setting of CBC that was tried helped. The first attempt gets 80 % of the time budget. The answer of the second is reported as `feasible`, because its claim that a plan is optimal, or that none exists, cannot be trusted.
- **Values are checked after every attempt.** The backend compares them with the bounds, rows and whole numbers of the model, with a tolerance of 1e-4 (0.1 W). The check takes 33 ms for the 72-hour worst case. Values outside the tolerance are logged as an error and discarded.
- **CBC works to 1e-7 instead of 1e-6.** Errors add up over the steps, and other constraints are built from values that were read from a plan. See "The tolerance of CBC" below.
- **Search for a feasible solution first.** With the default settings, a 672-step household had no solution at all after 59 seconds. With this setting the first one came in a few seconds.
- **SOS2 is emulated with binary variables**, using only `add_var` and `add_constraint`. This is deliberate and works with any solver.
- **Reading a variable without a solution is an error.** `var_value` does not guard against the missing value, because a guard would hide a bug in the caller.
- **Binaries are integer variables with bounds 0 and 1.** The binary type of `python-mip` ignores the bounds that are passed, which could hide a mistake.
- **A constant objective is skipped**, because `python-mip` does not accept a plain number as objective.

## Rejected options

- **HiGHS.** It competes well on larger, sparser problems, but is slow on this type of model.
- **Preprocessing on, and a second attempt only when the check fails.** Faster, but the check cannot see a plan that is only too expensive.
- **A higher tolerance for the check**, when a plan was discarded for being 1.07e-4 outside a bound. The error came from the model, see "Factors near zero" below. Without that fault the largest error is 2e-6, so the check still has a wide margin.
- **A gap of 0.1 %.** Suggested at first. It is below the measured 0.18 %, so some solves would run until the time limit.
- **Giving CBC the constant**, as a variable fixed at 1. A constant that makes the objective larger would then let CBC stop earlier than it does now, with worse plans.

## Consequences

- Solving without preprocessing takes longer. With one thread the worst-case household takes about as long for 24 hours, 3.0 s instead of 1.4 s for 48 hours, and 15 s instead of 4 s for 72 hours. Other settings of CBC did not win that back.
- A tighter model did win it back: since the limits of a tank are rounded to temperatures it can reach (ADR 0007, "Which temperatures a tank can reach"), the worst case takes 1.5 s for 48 hours and 2.1 s for 72 hours, still without preprocessing. When CBC finds no schedule for an on/off device, look for limits that can be rounded like this before changing its settings.
- Not detected: a valid plan that CBC wrongly calls optimal in the first attempt, with a bound that is wrong too, and a wrong proof that there is no solution. The first was seen once in 2000 random households, with `cbcbox` 2.937, and not with 2.939. The second was seen with `cbcbox` 2.937, see "No limit on tightening any more" below, and not with 2.939.
- Going on is rare at real horizons. In 270 random households of 24, 48 and 72 hours, with one thread, it was needed in 3 of 568 solves that CBC called optimal. Those took 7 to 19 s longer, all solves together 1.4 %. It costs the most when the objective is close to zero, which was the case for about 2 % of the plans: `prosumer_ev_48h` takes 0.7 s instead of 0.3 s. With the constant changed so that every plan costs 2.5 cents, going on was needed for 43 of 108 plans and doubled the solve time of the whole set. Most of them took a few seconds at most, but 5 ran until the time limit, with little or no gain.
- Solvers choose differently between schedules of equal cost, so a change of solver, solver version or tuning can change the schedules of golden scenarios. The goldens compare outcomes, not schedules, and accept a difference of 0.5 % in the objective. Such a change is acceptable when every status is still `optimal`, no objective is more than 0.1 % worse, and the schedules obey the physical rules. A scenario that becomes infeasible is never acceptable: look for reversed constraints or bounds first.
- 72 hours is the longest horizon at which CBC reliably solves the worst-case household within 59 seconds. The seven-day benchmark (672 steps, about 24,000 binaries) was dropped: HiGHS was killed on it and CBC does not finish it in time.
- Solve time depends mostly on the number of binaries per step and on how many steps are coupled. When a model gets too slow, look there first.
- The `.mps` files in `tests/benchmarks/` hold the benchmark models in a format that other solvers can read, for a future comparison.

## Details of the settings

HiGHS was removed from the code when CBC replaced it. The protocol stays, so that another solver can be tried without touching the model code.

**Time limit.** `solver.time_limit_seconds` covers the whole solve cycle, not one run of the solver. When it is reached, the best plan found so far is used: a plan that is slightly too expensive is better than none. ADR 0003 lists the solves of one cycle.

**The version of CBC.** `mip` runs the CBC in the package `cbcbox`. That package is a direct dependency, with a lowest version, because `mip` 2.0.2 also accepts versions with a fault that leaves a house without a schedule. `cbcbox` 2.938 and 2.939 hold the same CBC, commit `24e9f22`; 2.939 leaves out the debug builds.

**The highest time limit.** CBC 24e9f22 does not solve at all with a time limit above 1e12 seconds. The configuration has no highest limit, so the backend passes on 1e12 at most.

**The gap.** On a bill of 50 euros a day, 0.5 % is at most 25 cents.

**No limit on tightening any more.** Before it solves, CBC narrows the range of each variable in rounds, and also inside its search tree. In a loop, such as charging and discharging with losses, each round may win only a little less than the one before. The CBC in `cbcbox` 2.937 took such slow progress for a proof that there is no solution: a house with an empty battery and no import got no schedule. mimirheim limited the number of rounds (`boundPropMaxRounds`) to prevent that. CBC fixed it on 17 December 2026 (commit `c2c2350`, `CbcBoundPropagation.cpp`), so the limit is gone. Without it, 286 of 3000 small random houses with empty storage had no schedule with 2.937. With 2.939 all 3000 had one.

**Going on when CBC stops too early.** `python-mip` adds the constant part of the objective after the solve, so CBC takes the 0.5 % without it. Example: CBC stops at -7.407 with a proof that nothing is below -7.438, which is 0.4 %. With the constant of 7.736 the plan costs 0.329 and the best could cost 0.298, which is 10 %. So the backend compares the objective and the bound itself, constant included. If they are more than 0.5 % apart, it runs CBC again in the time that is left, starting from the plan it has, with the allowed difference as an amount (`max_mip_gap_abs`). The better plan of the two is kept, and the better bound. A difference of up to 0.001 EUR/h (0.025 cents per step of 15 minutes) is always accepted, because near an objective of zero every difference is a large percentage. The solve that finds out by how much a limit has to be missed asks for no percentage at all (`exact`), see ADR 0013, "A limit that cannot be kept".

**Search for a feasible solution first** (`SearchEmphasis.FEASIBILITY`). It runs 50 passes of the feasibility pump, and a search near the plans found, before branching. It does not change which gap is accepted.

**The rounding heuristic** (`INT_PARAM_ROUND_INT_VARS`). At each node CBC rounds the fractional binaries and checks whether that gives a plan. It costs almost nothing, and helps when the feasibility pump finds nothing at first. `python-mip` has no property for it, so it is set through the C binding.

**The tolerance of CBC.** CBC accepts a value that lies up to its primal tolerance outside a bound or a row. The backend sets this to 1e-7 with the CBC parameter `primalT`. The setting `infeas_tol` of `python-mip` has no effect on the values. With 1e-6, 1138 of 3010 runs in 1600 random households ended with an error above 1e-7, most of them of 1e-6. With 1e-7, and without the fault below, the largest error was 2.3e-7, and 3.3e-7 in another 1600 households. Most were around 1e-14. Every household still had a schedule, with the same objective within the gap. The proof that a plan is optimal can come just before or just after the time limit: household 1080 gained it, and 5162 lost it, with an objective that is 0.002 % higher. The random households took 3 to 17 % longer, and the benchmarks of 48 and 72 hours, with one thread, about as long as before.

**Factors near zero.** A factor in the model must not be the rounding difference of two numbers that are equal. `add_min_run` had such a factor: the lowest temperature of a tank and the one at which it counts as full, 7e-15 apart. Three things then came together in household 620986:

- CBC widens each limit that it derives for a continuous variable by a share of 1e-5 (`continuousBoundMargin` in `CbcBoundPropagation.cpp`). The highest charge of 2.471 kWh became 2.471025 kWh. This is harmless as long as the original limits hold.
- Clp scales rows and columns to bring all factors closer together, and applies its tolerance to the scaled values. With the tiny factor, 1e-4 kW passed.
- The feasibility pump found that plan, and CBC accepted it: 1.70011 kW from a battery of 1.7 kW.

The values were right without the factor, and also with any one of these three switched off. mimirheim removes the factor. In the same 1600 households it was behind every error above 2e-6: 9 runs were more than 1e-5 off, and at most 7.8e-5. Without the factor none was above 2e-6.

**Threads.** The default of -1 uses all cores, which suits a home server that is idle between solves. A setting of 1 is passed on as 0, which lets CBC search without a worker thread. In 116 random households and benchmarks of 24 to 72 hours that was as fast as one worker.

**Known limitation: a wait of 10 seconds.** With worker threads, about one in two thousand solves takes 10 seconds longer. The result is right. At the end of the search the main thread tells each worker to stop, with a signal that is lost when the worker is about to start waiting (`CbcBaseModel::waitForThreadsInTree` and `CbcThread::waitThread` in `CbcThread.cpp`, which use different locks). The worker then looks again after its fixed wait of 10 seconds. It can only be fixed in CBC, so it is accepted. `threads: 1` does not have it.

**A start.** `suggest_start` passes values for integer variables to CBC as a MIP start. Checked in the source of the CBC that is used (commit `24e9f22`, `CbcMipStart.cpp`, `computeCompleteSolution`) and of `python-mip` 2.0.2 (`set_start`):

- CBC fixes the integer variables in a copy of the model and solves the rest as a linear program. The model itself keeps its bounds, so a start never fixes a variable.
- An integer variable without a value counts as zero, in `python-mip` and in CBC. Continuous values are ignored.
- When that has no solution, CBC releases the values that are zero, keeps the others, and searches in at most 10,000 nodes, within the time limit. When that fails too, it drops the start and solves as if there was none. A start with one wrong zero therefore costs time: about 0.6 seconds instead of 0.01 in a 72-hour model.
- CBC keeps the solution of a solve as the start of the next one, also after new constraints. So one start before the first solve of an attempt is enough.

**A lookup that can hang.** `cffi` looks up each function of CBC at its first use, under a lock. If Python cleans up an old model at that moment, `python-mip` calls `Cbc_deleteModel`, and if that has to be looked up too, the process waits for itself forever. The first version of `suggest_start` made this happen in one of 900 generated households, every time. The backend therefore looks up `Cbc_deleteModel` when it is imported.

**SOS2.** In a list of N weights, only two neighbours may be above zero. The emulation adds N-1 binaries `b`, one per pair of neighbours. Exactly one is 1: `sum(b) == 1`. Each weight is held at zero unless one of its pairs is chosen: `w[0] <= b[0]`, `w[i] <= b[i-1] + b[i]`, `w[N-1] <= b[N-2]`.
