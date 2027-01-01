# HiGHS as the solver, behind a protocol

Status: accepted
Date: 2026-12-30 (recorded; CBC was chosen earlier, in plans 04, 23 and 32-37)
Changed: 2027-01-01, from CBC to HiGHS. The text about CBC is in the git history of this file, under the name `0001-cbc-solver-behind-a-protocol.md`.

## Context

The first version solved with HiGHS through `highspy`. Models with thermal devices were too slow: hot water tanks and buildings couple the on/off choice of every step to the next one. CBC through `python-mip` took 1 second where HiGHS took 21, of which 8 went to building the model, with one library call per variable and constraint. So CBC replaced it.

Since then the models became tighter, HiGHS became faster, and the benchmarks grew from 5 to 50 households. Measured again, on an i5-14600K with one thread:

| | CBC (`cbcbox` 2.939) | HiGHS (`highspy` 1.16.1) |
|---|---|---|
| Median of 50 households | 1.15 s | 0.76 s |
| 95th percentile | 55.2 s | 39.4 s |
| Proven optimal, of 50 | 33 | 38 |
| Hard runs without a plan in the first attempt | 14 of 51 | 0 of 51 |
| Hard runs proven optimal | 0 of 51 | 11 of 51 |

The hard runs are the 17 households that CBC could not finish, with three seeds each. HiGHS solved those with a prototype of the backend, which used 80 % of the time limit. With 10 threads these households took 578 s with CBC and 439 s with HiGHS. The plan of HiGHS was better in 8, equal in 6, and worse in 3, by at most 1.8 %. The worst case for HiGHS is `heat_pump_spring_48h`: neither solver finishes it, and the plan of HiGHS was 12 % more expensive in one run. The maintainer ran HiGHS in production before the switch.

## Decision

mimirheim solves with HiGHS through `highspy`, which bundles the solver. All model code talks to the `SolverBackend` protocol and never imports `highspy`.

- **One solver.** Two would need every test and every fix twice.
- **The whole model goes to HiGHS in one call.** The backend keeps variables and constraints in plain Python until then.
- **Integer tolerance 1e-7 and presolve off.** With the defaults of HiGHS, some answers are wrong. See "Wrong answers with the defaults" below. These are not settings in the configuration, because that would only offer a way to get wrong answers.
- **Gap 0.5 %.** On a bill of 50 euros a day, that is at most 25 cents. A smaller gap spends the time on improvements that nobody notices. The constant of the objective is passed along, so the gap counts the whole objective.
- **Absolute gap 1e-6.** The solve that looks for the fastest recovery has an objective below 0.001. With an absolute gap of 1e-3, household 3779 got a recovery that was not the fastest.
- **Values are checked after every solve.** The backend compares them with the bounds, rows and whole numbers of the model. Values outside the tolerance are logged as an error and discarded.
- **SOS2 is emulated with binary variables**, because HiGHS has no SOS2 constraints. The number of binaries grows with the logarithm of the number of points. See "SOS2" below.
- **Reading a variable without a solution is an error.** `var_value` does not guard against the missing value, because a guard would hide a bug in the caller.

## Rejected options

- **Staying with CBC.** It found no plan in the first attempt for more than a quarter of the hard runs, and needed a second attempt with preprocessing that it could not be trusted with.
- **Reoptimization settings of CBC** (`lp_reopt_method`). The dual method was 12 % faster on solved households, but on hard ones the plans varied from 65 % better to 26 % worse.
- **Presolve on, with the integer tolerance of 1e-7.** It passes the six households below. It was not faster: 1334 s against 1289 s for the hard runs, measured with the default tolerance. So it would remove a protection for nothing.
- **Other settings of HiGHS.** None of those tried helped consistently.

## Consequences

- Households with a heat pump and a building model can still reach the time limit: 12 of the 50 take over 30 seconds.
- Solvers choose differently between schedules of equal cost, so a change of solver, version or setting can change the schedules of golden scenarios. The goldens compare outcomes, not schedules, and accept a difference of 0.5 % in the objective. The switch to HiGHS needed no change to a golden. A scenario that becomes infeasible is never acceptable: look for reversed constraints or bounds first.
- Not detected: a valid plan that HiGHS wrongly calls optimal, and a wrong proof that there is no solution. After an upgrade of `highspy`, run at least 1000 random households: `uv run pytest tests/generated --seeds 5000:6000`.
- Solve time depends mostly on the number of binaries per step and on how many steps are coupled. When a model gets too slow, look there first. Limits rounded to what a device can reach helped a lot (ADR 0007, "Which temperatures a tank can reach").
- 72 hours is the longest horizon that is measured. A benchmark of seven days was dropped when CBC could not finish it, and was not tried again with HiGHS.
- `numpy` is a dependency of the core.
- `uv run python -m tests.benchmarks.run --export DIRECTORY` writes the benchmark models in a format that other solvers can read (MPS), for a future comparison.

## Details

**Time limit.** `solver.time_limit_seconds` covers the whole solve cycle, not one run of the solver. When it is reached, the best plan found so far is used and reported as `feasible`: a plan that is slightly too expensive is better than none. ADR 0003 lists the solves of one cycle.

**Wrong answers with the defaults.** HiGHS lets an integer variable be 1e-6 away from a whole number, and simplifies the model first (presolve). Six random households show what each setting does:

| Presolve | Integer tolerance | Households 66, 2081, 2366, 2419, 2461, 2473 | Household 3268 |
|---|---|---|---|
| on | 1e-6, the default | all wrong | not measured |
| on | 1e-7 | all right | not measured |
| off | 1e-6 | all right | no schedule, although there is one |
| off | 1e-7 | all right | right |

In household 2419 the plan was called optimal and was 13 % too expensive. Household 2366 got no schedule. The check of the values finds neither. These households are in the fixed set of `tests/generated`, except 2081 and 2473.

**Tolerances.** A solver accepts a value that lies slightly outside a bound or a row, by about 1e-6. A constraint that is built from a value of an earlier plan therefore needs a margin (ADR 0011, "The margin for rounding"). The backend accepts an error of 1e-4, which is 0.1 W for a power.

**Near zero.** Near an objective of zero, every difference is a large percentage. A plan also counts as optimal when it is within 0.001 EUR/h of the best, which is 0.025 cents per step of 15 minutes.

**Factors near zero.** A factor in the model must not be the rounding difference of two numbers that are equal. `add_min_run` had such a factor: the lowest temperature of a tank and the one at which it counts as full, 7e-15 apart. With CBC that gave 1.70011 kW from a battery of 1.7 kW. mimirheim leaves such a factor out.

**Rows without room.** A row that is added to speed up the search must not meet a bound exactly. Random household 20541, with too much load or sun, may not import, so its tank gets no heat. A row and a bound then left exactly one value for how cold the water is. All devices off met every row to within 1e-14, but HiGHS claimed a proof that there is no schedule. It did so only with presolve off and an integer tolerance of 1e-7, not with 5e-8 or 2e-7. The row now has the slack of 1e-6 C that the other limits of a tank have.

**Threads.** The default of -1 uses all cores, which suits a home server that is idle between solves. HiGHS keeps one pool of threads per process, so the backend resets it when the number changes.

**A start.** `suggest_start` passes values for integer variables to HiGHS. An integer variable without a value counts as zero. For a curve of `add_sos2`, a device names the point that it wants to work in, and the backend finds its own binary variables for that. Left at zero, they keep a device between the lowest two points. A start that counted on the full power of a heat pump with stages then did not add up when panels delivered a part of it, and HiGHS dropped it. HiGHS drops a start that cannot work, and a start never fixes a variable. Without one, each solve begins with the plan of the solve before it.

**SOS2.** A curve with N points has N-1 segments, the lines between neighbouring points. Each point has a weight from 0 to 1, and the weights add up to 1. Only two neighbours may be above zero, so the operating point lies on one segment.

The emulation gives each segment a number in base two, with one binary variable per digit. That takes log2(N-1) binaries, rounded up, where one binary per segment takes N-1. The method is known as the LOG formulation. Two points need no binary, because there is only one segment.

The numbers are a Gray code: between two neighbouring segments, exactly one digit differs. For five points, A to E:

| Segment | A-B | B-C | C-D | D-E |
|---|---|---|---|---|
| Number | 00 | 01 | 11 | 10 |

Each digit `z` has two rules:

- The weights of the points that touch only segments with a 1 add up to at most `z`.
- The weights of the points that touch only segments with a 0 add up to at most `1 - z`.

Take the number 01, segment B-C. The first digit is 0, which forces D and E to zero: they touch only segments that begin with a 1. C touches 01 and 11, so the first digit has no rule for it. The second digit is 1, which forces A to zero: it touches only 00. E touches only 10, so this digit forces it to zero as well. B and C are left.

This works because of the Gray code. A point touches two segments whose numbers differ in one digit, so it is free only for those two numbers. With ordinary counting, B-C and C-D would be 01 and 10. C would then have no rule at all, and could go together with A or E.

With three segments, one number is not used. It forces every weight to zero, and then they cannot add up to 1, so the solver cannot choose it.

*The weights must add up to 1.* The caller adds that constraint, and no weight may be negative. Without the sum, the middle one of three points has no limit, and two neighbours together are sometimes limited to 1 and sometimes not. The formulation with one binary per segment limited each weight by itself, and did not need the sum.

Measured against one binary per segment, on ten benchmarks with power stages or an efficiency curve, with HiGHS, one thread and six seeds each: LOG takes 15 % less time on average (95 % range: 6 to 23 %). It was faster in 37 of 60 runs and slower in 14. The largest gain is `everything_summer_48h`, with a median of 12.0 s instead of 19.6 s. Two cases were about 10 % slower on average, `staged_heat_pump_winter_48h` and `staged_heat_pump_winter_72h`.

Two other formulations were tried with a prototype and one seed: an incremental one (18 % faster) and the old one with tighter rules (10 % faster). In that same test LOG was 30 % faster.
