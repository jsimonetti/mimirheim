# Objective strategies

Status: accepted
Date: 2026-12-30 (recorded; the decision was taken earlier, in plans 12, 17 and 44)
Extended: 2026-12-30, with the model details that were in IMPLEMENTATION_DETAILS

## Context

A user chooses between lowest cost, lowest grid import, and a mix. Several details of the objective look arbitrary in the code but have a reason.

## Decision

- **Prices count as published.** The confidence of a price only chooses between price sources (ADR 0012). See "Uncertain prices".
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

A kWh in the cells saves less than a kWh of import, so it is worth the average import price times the efficiency of taking it out. `soc_credit_eur` uses the same value. The objective therefore equals the reported net cost plus wear and penalties, apart from a constant and the value of heat. With the full price, which was used before, the plan stored panel power that was worth more when used at once. The consequences:

- A store serves the house whenever the import price is above the average of the horizon.
- At a constant price, using and keeping stored energy are worth the same. Without `wear_cost_eur_per_kwh` the solver may choose either. Where the efficiency depends on the power, it does use the store, at its most efficient power, because the value is based on the average efficiency. A wear cost or `min_dispatch_gain_eur` prevents such cycles.

## Uncertain prices

Added: 2026-12-31. It replaces two earlier rules, described below.

**The rule.** The solver calculates with every price as it was published, whatever its confidence. The same holds for the value of stored energy, the gain threshold and all reported costs. The confidence only decides which source supplies the price of a step (ADR 0012).

**Why.** Import and export used to count for confidence times price. That did not make mimirheim careful. It made an uncertain step look cheap. Example: 0.25 EUR/kWh now, and 0.30 with a confidence of 0.5 later. Later counted as 0.15, so a car, a heat pump and an appliance all waited, and paid 0.30.

**The earlier rules.**

- At first only import and export were weighted, and stored energy kept its full value. The solver then bought energy in uncertain steps that was not worth its price.
- After that, stored energy was weighted with the confidence of its step (#282). That corrected batteries and tanks, but not work that has to run.

**Are predicted prices right on average?** That decides which rule is best. 52 forecasts of EpexPredictor for Belgium, from 20 October to 31 December 2026, were compared with the later real prices. If a forecast lies 10 ct from the average of the horizon, the real price lies on average `b` x 10 ct from it. A `b` of 1 means right on average.

| Hours ahead | Default confidence | b | 95% interval | Typical error, ct/kWh |
|---|---|---|---|---|
| 24-48 | 0.55 | 0.83 | 0.63 to 1.19 | 3.52 |
| 48-72 | 0.35 | 0.83 | 0.62 to 1.20 | 4.09 |

- **A `b` of 1 fits the data.** The default confidences are too low to be a `b`, and `b` does not fall with the distance, as they do.
- **The published forecast chose the cheapest hours.** For a load of 1 to 24 hours within 72 hours, the old weighting paid 0.98 to 2.61 ct/kWh more, and the expected price (see "Rejected") 0.29 to 0.99 more. This was a sort by price, not a run of mimirheim.

**Limits of this evidence.**

- It covers one source, one country and 10 weeks in autumn and early winter. Days with much sun and negative prices are missing. For the Netherlands there is no archive, only the similar errors in the backtest of the project.
- Six days in November and December carry half of the weight. With an average of 24 hours instead of the horizon, `b` is about 0.7, and 0.55 can then not be excluded for 24 to 48 hours.
- Forecasts for less than 24 hours ahead were not in the data.
- The forecasts were 1.4 to 1.6 ct/kWh too high.
- Nearly all of them are from before the project changed its model on 2026-12-30.

**Effect on plans.** 60 random houses of 48 hours with a battery, panels, a load, a car that can only charge, a heat pump and an appliance, and 60 with only a battery, panels and a load, with `minimize_cost`. The table gives the cost compared with the rule of #282, in EUR for all 60 houses together, with one standard error. Negative is cheaper. "Predicted" has the default confidences of EpexPredictor, "day-ahead" has 1.0 for the first 24 to 34 hours. "If the forecast is right" counts at the published prices. "If prices move to the average" takes the confidence as the part of the difference from the average that comes true, which is the assumption that favours the rejected rule.

| Houses | Confidence | If the forecast is right | If prices move to the average |
|---|---|---|---|
| With work | predicted | -27.29 +- 3.54 | -30.19 +- 4.56 |
| With work | day-ahead | -54.82 +- 6.13 | -63.74 +- 7.42 |
| Only a battery | predicted | -5.21 +- 1.10 | -1.90 +- 0.63 |
| Only a battery | day-ahead | -5.21 +- 0.81 | -1.21 +- 0.54 |

Not measured: planning again during the day, `balanced` and `minimize_consumption` over 48 hours, and real houses.

**What follows.**

- With a confidence of 1.0 everywhere nothing changes. The model for the solver is the same as before in 300 random households with each strategy and in 23 golden scenarios.
- A low confidence does not make mimirheim careful. Whoever publishes prices that are too extreme has to correct the prices themselves.
- A plan can rely on a prediction that proves wrong. A new plan corrects that only for the steps that are still to come.

**Rejected.**

- **The expected price**, `confidence x price + (1 - confidence) x average`, for import and export. It is the best rule if the confidence says how much of the difference from the average comes true. With the default confidences the data contradict that. With confidences of about 0.8 it fits, but is then almost the same as the published price. In 60 houses with only a battery it costs 8.65 EUR more than the rule of #282 with predicted prices and 4.56 with day-ahead prices, if the forecast is right. If prices move to the average, it saves 2.96 and 2.13.
- **The expected price only for work that has to run.** It needs a term per device, and it counts too much for a car that charges from the sun.

## The solves of one cycle

`build_and_solve` is one call with one result, but it can solve several times. In this order, all within `solver.time_limit_seconds`:

1. Recovery, when a measured state is outside its range (ADR 0013).
2. The full charge of a battery, when one is due (ADR 0011).
3. The lowest import, only with `minimize_consumption`.
4. The schedule itself.

When this gives no schedule, the same solves follow once more, in the time that is left (at least a third of the limit), with limits that may be missed (ADR 0013, "A limit that cannot be kept"). The first of them then finds the smallest shortfall.

**`minimize_consumption` can pass the time limit in the second attempt.** The third solve always gets half of the time of an attempt. In the second attempt, the solves before it can use more than the other half, so the total can be up to 8 percent longer than `solver.time_limit_seconds`: 63.9 seconds at a limit of 59. This is accepted. A third solve that leaves room for the last one was tried and rejected, because the plans became worse. Two large benchmark households were forced into the second attempt with a due full charge. `everything_winter_48h` then imported 105 kWh instead of 87, and `worst_case_72h` 34 to 56 kWh instead of 5.

**When the lowest import is not proven.** If the third solve finds no plan, there is no volume to keep, and the last solve looks at cost alone. If it stops at the time limit, the volume that it found is kept, although a lower one may exist. In both cases the schedule is published under the requested strategy, with `strategy_degraded` set.

**When only the last solve finds no plan.** The plan of the third solve is then the schedule. It keeps to every limit and has the lowest import, but it ignores prices. That is better than no schedule, because the house would then keep the old one. `solve_status` is `feasible` and `strategy_degraded` is set.

## The margin

The volume is the sum of the import power of all steps, in kW, and the margin is in the same unit. When the plan has little freedom left, a solver can use that margin at a place where it should not: it gives panels more power than their forecast, by exactly the margin. Until 2026-12-31 the margin was 0.0001 kW, which is also the largest violation that the backend accepts. Rounding then decided whether the plan was used, and now and then a house got no schedule.

Measured on 5858 solves of 900 random households and their variants, about 10,900 runs of the earlier solver CBC per margin, without the limit of the backend:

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

**The gain is in money at the published prices.** Wear and penalties do not count, as in the reported costs. So a plan can have a negative gain, for example when it charges a battery to its preferred minimum, `optimal_lower_soc_kwh`.

**`balanced` keeps a plan that imports less than its idle schedule**, whatever it gains. It pays for self-sufficiency on purpose. Example: with import at 0.25 and export at 0.24 EUR/kWh, a battery with an efficiency of 0.9 each way stores 1 kWh of sun. That costs 0.0375 EUR more than idling and imports 0.81 kWh less. A plan that imports as much or more has only money as a reason, so it needs the threshold. `minimize_consumption` is never idled.

- **Any real difference in import is enough.** The tolerance is 0.0001 kW on average over the horizon, which is the error that the solver backend accepts in one step. In 1000 random households of at most 4 hours, a difference was either below 0.00001 kWh or above 0.001 kWh, and the tolerance for 4 hours is 0.0004 kWh.
- **Stored energy counts as import.** A kWh that the plan takes out of the cells counts as a kWh of import, and a kWh that it adds as a kWh less. The next section explains why.
- **Rejected: money only.** It would undo what `balanced` is for.
- **Rejected: the weighted score that the solver minimises.** It is not in EUR, and what the threshold means would depend on the weights.

**How `balanced` counts stored energy.** Until this rule, a plan that only emptied a battery imported less and was always carried out, although the energy is bought back later. The rule counts a kWh in the cells as a whole kWh, without losses. What enters the house must leave it or be lost, so the rule says the same as: the plan uses more sun that idling would export than it loses in storage. Per kWh, with an efficiency of 0.9 each way:

| Plan | Less import from the grid | Change in the cells | Together | Needs the threshold |
|---|---|---|---|---|
| Only empties a battery | 0.90 | -1.00 | -0.10 | yes |
| Fills a battery from the grid | -1.00 | 0.90 | -0.10 | yes |
| Stores sun for later | 0 | 0.90 | 0.90 | no |
| Stores sun and uses it | 0.81 | 0 | 0.81 | no |

- **Losses need no factor.** They are already in the import and in the charge, and they always make the first two plans worse. Even a store without losses reaches only 0 there.
- **`soc_credit_eur` does count the efficiency of taking energy out**, because it says what stored energy is worth in money. Here only the sign of the sum matters. The average efficiency of the credit would keep plans that only empty a battery: at its most efficient power, a battery gives more than its average. In 1000 random households that kept 34 plans that this rule idles.
- **Rejected: a kWh in full when it is taken out, and after losses when it is added.** It is more exact for a plan that adds energy, but needs two rules. It decided the same in all 1000 households.
- **All storage counts**, also a car that can only charge. It never gives energy back, so it has no `soc_credit_eur`, but sun in the car does not have to be bought for it later. Heat in a tank does not count: heat runs at the same time in the idle schedule, so the tank ends the same.
- **A plan that stores sun is now carried out also when nothing is used within the horizon.** Before, its import was the same as with idling, so it needed the threshold.
- **Effect.** In 1000 random households with a threshold of 0.10 EUR, 80 more plans are idled and 8 fewer. The 80 imported 339 kWh less than idling, but took 373 kWh out of storage, and cost 1.33 EUR more with that energy at its value in `soc_credit_eur`.

**`idle_cost_eur` is published only when the comparison was made.** It is null when idling is not an option, for instance without a threshold or when the idle schedule breaks a grid limit. The cost of a schedule that mimirheim could never publish would invite the question why it was not chosen. It is null and not absent, as other optional values in a payload are, so an automation can always read it. A number of 0 would be a real cost.
