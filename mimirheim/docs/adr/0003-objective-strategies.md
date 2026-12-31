# Objective strategies

Status: accepted
Date: 2026-12-30 (recorded; the decision was taken earlier, in plans 12, 17 and 44)
Extended: 2026-12-30, with the model details that were in IMPLEMENTATION_DETAILS

## Context

A user chooses between lowest cost, lowest grid import, and a mix. Several details of the objective look arbitrary in the code but have a reason.

## Decision

- **Confidence scales the cost of energy, not the cost of wear.** A step with an uncertain forecast counts for less. Wear happens whatever the forecast was.
- **`minimize_consumption` solves twice.** The first solve finds the lowest possible import volume. The second keeps that volume, with a margin of 0.00001, and minimises the full cost objective. The margin prevents rounding differences between the two solves from making the second one infeasible.
- **The value of stored energy counts only in the second solve.** In the first it would reward charging from the grid, which is what that solve must avoid.
- **`balanced` uses total import as its self-sufficiency term**, with weights that are normalised to a sum of 1.
- **Power caps are constraints, not costs.** They hold under every strategy.
- **Energy left at the end of the horizon is worth the average import price, after the loss of taking it out of the battery.** That is the best estimate of the import that it will save. Without this value the solver empties every battery at the end of the horizon.
- **`exchange_shaping_weight` adds a small cost on all grid exchange**, off by default. With flat prices many schedules cost the same, and this prefers the one with the least exchange. Around 0.0001 EUR/kWh is low enough not to influence real price differences.

## Rejected options

- **A second solve that only maximises export revenue.** This was the first design for `minimize_consumption`. It did not look at import prices, so the import happened at arbitrary moments.
- **A separate `zero_exchange` strategy.** Under net metering, `minimize_cost` with a small `exchange_shaping_weight` and a realistic wear cost gives the same result. Another strategy would add a choice for the user without a real difference.
- **Penalties in the first solve of `minimize_consumption`.** That solve sees only constraints. Anything that must hold under every strategy has to be a constraint.

## Units of the objective

The objective is in EUR/h: the cost of energy enters it as price times power (EUR/kWh x kW), without the length of the step. Every other term must be on the same scale, or it counts for too much or too little against the price of energy.

- **Device costs** are in EUR per step, so that a device can be understood on its own. The objective builder divides them by the length of the step. Before it did, wear counted at a quarter of its configured value, and nobody noticed: a device term with the length of the step looks right on its own, and so does the energy term without it.
- **Tie-breakers of PV arrays** pass through the same conversion. They are not costs. At about 1e-6 they stay far below any price.
- **The value of stored energy** is the average import price divided by the length of the step.

## Stored energy counts after losses

A kWh in the cells saves less than a kWh of import, so it is worth the average import price times the efficiency of taking it out. `soc_credit_eur` uses the same value. The objective therefore equals the reported net cost plus wear, penalties and confidence, apart from a constant and the value of heat. With the full price, which was used before, the plan stored panel power that was worth more when used at once. The consequences:

- A store serves the house whenever the import price is above the average of the horizon.
- At a constant price, using and keeping stored energy are worth the same. Without `wear_cost_eur_per_kwh` the solver may choose either. Where the efficiency depends on the power, it does use the store, at its most efficient power, because the value is based on the average efficiency. A wear cost or `min_dispatch_gain_eur` prevents such cycles.

## The solves of one cycle

`build_and_solve` is one call with one result, but it can solve several times. In this order, all within `solver.time_limit_seconds`:

1. Recovery, when a measured state is outside its range (ADR 0013).
2. The full charge of a battery, when one is due (ADR 0011).
3. The lowest import, only with `minimize_consumption`.
4. The schedule itself.

When this gives no schedule, the same solves follow once more, in the time that is left, with limits that may be missed (ADR 0013, "A limit that cannot be kept"). The first of them then finds the smallest shortfall.

**When the lowest import is not proven.** If the third solve finds no plan, there is no volume to keep, and the last solve looks at cost alone. If it stops at the time limit, the volume that it found is kept, although a lower one may exist. In both cases the schedule is published under the requested strategy, with `strategy_degraded` set.

**When only the last solve finds no plan.** The plan of the third solve is then the schedule. It keeps to every limit and has the lowest import, but it ignores prices. That is better than no schedule, because the house would then keep the old one. `solve_status` is `feasible` and `strategy_degraded` is set.

## The margin

The volume is the sum of the import power of all steps, in kW, and the margin is in the same unit. When the plan has little freedom left, CBC can use that margin at a place where it should not: it gives panels more power than their forecast, by exactly the margin. Until 2026-12-31 the margin was 0.0001 kW, which is also the largest violation that the backend accepts. Rounding then decided whether the plan was used, and now and then a house got no schedule.

Measured on 5858 solves of 900 random households and their variants, about 10,900 runs of CBC per margin, without the limit of the backend:

| Margin in kW | Runs that end at the limit of 0.0001 | Largest violation | Households without a schedule |
|---|---|---|---|
| 0.0001 | 7 | 0.0001 | 0 |
| 0.00001 | 0 | 0.000045 | 0 |
| 0.000001 | 0 | 0.000045 | 3 |

The largest violations of the last two rows come from the recovery solve, which has a margin of its own. A higher limit in the backend was not chosen: the plan would still contain the error, and the validator uses the same limit.

## The size of `exchange_shaping_weight`

At 0.0001 EUR/kWh, an exchange of 10 kW for 24 hours adds 0.0001 x 10 x 24 = 0.024 EUR. That is far below what makes a battery worth using, so the term decides only between plans that cost the same. With `minimize_consumption` it counts in the last solve only, so that it does not disturb the search for the lowest import.

## The gain threshold

Added: 2026-12-31. `min_dispatch_gain_eur` prevents that storage works for a gain that is too small. Until then the gain was counted against the naive baseline for every strategy.

**The gain counts against the idle schedule**, which is what replaces the plan. The baseline also lets heat and cars wait for nothing, so their timing counted as a gain of the battery, although the idle schedule keeps it. Example: a heat pump that moves 1 kWh from 0.60 to 0.10 EUR/kWh saves 0.50 EUR over the baseline. A small battery beside it that saves 0.05 EUR was used at a threshold of 0.10 EUR, and is now idle. The baseline also knows no limits, so a negative saving did not mean that idling was cheaper, and such a plan was always carried out. Against the idle schedule a negative gain does mean that.

**The gain is in money at the published prices.** Wear and confidence do not count, as in the reported costs. So a plan can have a negative gain: the solver counts an uncertain price for less, but the stored energy in full, and then buys energy that is not worth its price.

**`balanced` keeps a plan that imports less than its idle schedule**, whatever it gains. It pays for self-sufficiency on purpose. Example: with import at 0.25 and export at 0.24 EUR/kWh, a battery with an efficiency of 0.9 each way stores 1 kWh of sun. That costs 0.0375 EUR more than idling and imports 0.81 kWh less. A plan that imports as much or more has only money as a reason, so it needs the threshold. `minimize_consumption` is never idled.

- **Any real difference in import is enough.** The tolerance is 0.0001 kW on average over the horizon, which is the error that the solver backend accepts in one step. In 1000 random households of at most 4 hours, a difference was either below 0.00001 kWh or above 0.001 kWh, and the tolerance for 4 hours is 0.0004 kWh.
- **A plan that empties a battery imports less too**, although the energy has to be bought back later. So `balanced` carries out such a plan also when it gains nothing.
- **Rejected: money only.** It would undo what `balanced` is for.
- **Rejected: the weighted score that the solver minimises.** It is not in EUR, and what the threshold means would depend on the weights.

**`idle_cost_eur` is published only when the comparison was made.** It is null when idling is not an option, for instance without a threshold or when the idle schedule breaks a grid limit. The cost of a schedule that mimirheim could never publish would invite the question why it was not chosen. It is null and not absent, as other optional values in a payload are, so an automation can always read it. A number of 0 would be a real cost.
