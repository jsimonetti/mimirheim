# CBC as the solver, behind a protocol

Status: accepted
Date: 2026-12-30 (recorded; the decision was taken earlier, in plans 04, 23 and 32-37)
Extended: 2026-12-30, with the model details that were in IMPLEMENTATION_DETAILS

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
- **A limit on tightening before the solve.** CBC could report a small model as infeasible while it has a solution, because it took slow progress for a proof. The limit prevents that and does not change models of 100 variables or more. See "The limit on tightening" below.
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
- A tighter model did win it back: since the limits of a tank are rounded to temperatures it can reach (ADR 0007, "Which temperatures a tank can reach"), the worst case takes 1.5 s for 48 hours and 2.1 s for 72 hours, still without preprocessing. When CBC finds no schedule for an on/off device, look for limits that can be rounded like this before changing its settings.
- Not detected: a valid plan that CBC wrongly calls optimal in the first attempt, with a bound that is wrong too, and a wrong proof that there is no solution. The first was seen once in 2000 random households, with `cbcbox` 2.937, and not with 2.939. The second was seen once, with a cause that the limit on tightening removes.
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

**The limit on tightening** (`boundPropMaxRounds`). Before it solves, CBC narrows the range of each variable in rounds: the limits of one variable give tighter limits for the next. In a loop, such as charging and discharging with losses, each round may win only a little less than the one before. The CBC in `cbcbox` 2.937 reports the model as infeasible when the progress has not halved over as many rounds as there are variables (at least 10). That is not a proof: a house with an empty battery and no import got no schedule, although leaving the battery at rest is one. The limit is the number of variables, and at most 100, which is CBC's default, so CBC never gets that far. It keeps the ranges found so far, which are right, and the solve itself decides whether a schedule exists. Models of 100 variables or more, which includes any battery household from about 15 steps, are solved exactly as before.

CBC fixed this on 17 December 2026 (commit `c2c2350`, `CbcBoundPropagation.cpp`), so the setting can go once the bundled CBC has that commit. CBC also tightens ranges inside its search tree, with the same wrong conclusion and without a limit on the rounds. No wrong answer from that has been seen.

**Going on when CBC stops too early.** `python-mip` adds the constant part of the objective after the solve, so CBC takes the 0.5 % without it. Example: CBC stops at -7.407 with a proof that nothing is below -7.438, which is 0.4 %. With the constant of 7.736 the plan costs 0.329 and the best could cost 0.298, which is 10 %. So the backend compares the objective and the bound itself, constant included. If they are more than 0.5 % apart, it runs CBC again in the time that is left, starting from the plan it has, with the allowed difference as an amount (`max_mip_gap_abs`). The better plan of the two is kept, and the better bound. A difference of up to 0.001 EUR/h (0.025 cents per step of 15 minutes) is always accepted, because near an objective of zero every difference is a large percentage. The solve that finds out by how much a limit has to be missed asks for no percentage at all (`exact`), see ADR 0013, "A limit that cannot be kept".

**Search for a feasible solution first** (`SearchEmphasis.FEASIBILITY`). It runs 50 passes of the feasibility pump, and a search near the plans found, before branching. It does not change which gap is accepted.

**The rounding heuristic** (`INT_PARAM_ROUND_INT_VARS`). At each node CBC rounds the fractional binaries and checks whether that gives a plan. It costs almost nothing, and helps when the feasibility pump finds nothing at first. `python-mip` has no property for it, so it is set through the C binding.

**Threads.** The default of -1 uses all cores, which suits a home server that is idle between solves. A setting of 1 is passed on as 0, which lets CBC search without a worker thread. In 116 random households and benchmarks of 24 to 72 hours that was as fast as one worker.

**Known limitation: a wait of 10 seconds.** With worker threads, about one in two thousand solves takes 10 seconds longer. The result is right. At the end of the search the main thread tells each worker to stop, with a signal that is lost when the worker is about to start waiting (`CbcBaseModel::waitForThreadsInTree` and `CbcThread::waitThread` in `CbcThread.cpp`, which use different locks). The worker then looks again after its fixed wait of 10 seconds. It can only be fixed in CBC, so it is accepted. `threads: 1` does not have it.

**SOS2.** In a list of N weights, only two neighbours may be above zero. The emulation adds N-1 binaries `b`, one per pair of neighbours. Exactly one is 1: `sum(b) == 1`. Each weight is held at zero unless one of its pairs is chosen: `w[0] <= b[0]`, `w[i] <= b[i-1] + b[i]`, `w[N-1] <= b[N-2]`.
