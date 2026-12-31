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
- **The confidence counts for the value of stored energy too.** Energy that is stored in a step counts with the confidence of that step. See "Stored energy and confidence".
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

## Stored energy and confidence

Added: 2026-12-31. Until then the cost of import was multiplied by the confidence of its step, but the energy that it stored kept its full value. An uncertain price then looked cheap, and the solver bought energy that was not worth its price.

**The rule.** The value of stored energy is the average import price times the efficiency of taking it out, times the sum over the steps of confidence times change in charge. Energy taken out counts the same way. With one confidence for the whole horizon this is that confidence times the old value, and with 1.0 it is the old value.

**What it means.** Per step, cost and value are multiplied by the same number, so whether it pays to store or use a kWh in a step does not depend on the confidence of that step. The confidence decides only when a battery has to choose between steps, because it is full, empty or at its maximum power. Apart from losses the solver then expects a price between the published one and the average: at 0.40 EUR/kWh with a confidence of 0.5 and an average of 0.30, it expects 0.35.

**Example 1, certain and then uncertain.** The price is 0.30 EUR/kWh in four steps, with a confidence of 1.0, 1.0, 0.5 and 0.5. A battery has an efficiency of 0.95 each way, so a kWh of import becomes 0.9025 kWh for the house. All amounts are per kWh of import in the last two steps, where it counts as 0.5 x 0.30 = 0.150 EUR.

| Option | A kWh for the house is worth | Bought energy is worth | Result |
|---|---|---|---|
| Old rule: the average price | 0.300 | 0.271 | Buys at a loss |
| Average of price times confidence | 0.225 | 0.203 | Buys at a loss |
| Average price weighted by confidence | 0.300 | 0.271 | Buys at a loss |
| **Confidence per step (chosen)** | 0.150 in these steps | 0.135 | Does not buy |

**Example 2, the same prices, and export pays 0.20 EUR/kWh.** The confidence is 1.0 in the first step and 0.1 in the other three. The average of price times confidence is 0.0975, so in the first step the solver sells energy for 0.20 that costs 0.30 to buy back. No single value can prevent both faults: here it has to be above 0.20 to keep the charge, and below 0.1 x 0.30 / 0.9025 = 0.033 to prevent buying in the uncertain steps. The value per step does prevent both.

**What price helpers send.** Nordpool and Zonneplan always send 1.0. EpexPredictor by default sends 0.90 for the first 6 hours, 0.75 up to 24 hours, 0.55 up to 48 hours and 0.35 after that. So in practice the near steps are the more certain ones, as in the examples.

**Measurements.** Differences with the old rule, added up over all households, with a confidence of 1.0 and then lower ("day-ahead"), of EpexPredictor alone ("predicted"), or random between 0 and 1. The 400 generated households (seeds 1000 to 1399) last 2 to 4 hours, so their first half has the higher confidence and their second half 0.75. The 60 houses of 48 hours have a battery, panels and a load, and the confidence of the helpers at each hour. "Money" is the grid cost at the published prices, with the energy left in storage at the full average price, also that in tanks. "At the new value" values that energy by the chosen rule. Negative is cheaper. "At a loss" is the number of plans that cost more than idling, of those that may be idled.

| Houses | Strategy | Confidence | Option | Plans changed | Money, EUR | At the new value, EUR | Import, kWh | Charge at the end, kWh | At a loss, before and after |
|---|---|---|---|---|---|---|---|---|---|
| 400 of 2-4 h | `minimize_cost` | day-ahead | Average of price times confidence | 175 of 400 | -7.59 | -18.02 | -142 | -250 | 4, 2 |
| 400 of 2-4 h | `minimize_cost` | day-ahead | Average weighted by confidence | 64 of 400 | -0.17 | -0.33 | -2 | 0 | 4, 3 |
| 400 of 2-4 h | `minimize_cost` | day-ahead | **Per step (chosen)** | 241 of 400 | -11.76 | -37.96 | -196 | -293 | 4, 0 |
| 400 of 2-4 h | `minimize_cost` | predicted | Average of price times confidence | 189 of 400 | -11.00 | -27.76 | -198 | -338 | 0, 1 |
| 400 of 2-4 h | `minimize_cost` | predicted | Average weighted by confidence | 44 of 400 | -0.32 | -0.49 | -3 | -1 | 0, 0 |
| 400 of 2-4 h | `minimize_cost` | predicted | **Per step (chosen)** | 243 of 400 | -12.22 | -36.93 | -235 | -376 | 0, 0 |
| 400 of 2-4 h | `minimize_cost` | random | Average of price times confidence | 224 of 400 | -35.73 | -121.52 | -485 | -745 | 22, 14 |
| 400 of 2-4 h | `minimize_cost` | random | Average weighted by confidence | 79 of 400 | -0.09 | -0.92 | -11 | -8 | 22, 23 |
| 400 of 2-4 h | `minimize_cost` | random | **Per step (chosen)** | 299 of 400 | -79.02 | -274.45 | -711 | -876 | 22, 1 |
| 400 of 2-4 h | `balanced` | day-ahead | **Per step (chosen)** | 176 of 400 | 2.33 | -6.78 | -23 | -42 | - |
| 400 of 2-4 h | `balanced` | predicted | **Per step (chosen)** | 175 of 400 | 1.69 | -4.41 | -26 | -49 | - |
| 400 of 2-4 h | `balanced` | random | **Per step (chosen)** | 240 of 400 | 6.98 | -50.67 | -76 | -157 | - |
| 400 of 2-4 h | `minimize_consumption` | day-ahead | **Per step (chosen)** | 165 of 400 | -5.73 | -17.11 | -0 | -111 | - |
| 400 of 2-4 h | `minimize_consumption` | predicted | **Per step (chosen)** | 169 of 400 | -7.25 | -18.01 | -0 | -165 | - |
| 400 of 2-4 h | `minimize_consumption` | random | **Per step (chosen)** | 228 of 400 | -18.59 | -81.87 | -1 | -309 | - |
| 60 of 48 h | `minimize_cost` | day-ahead | Average of price times confidence | 9 of 60 | -2.64 | -5.14 | -22 | -26 | 0, 0 |
| 60 of 48 h | `minimize_cost` | day-ahead | Average weighted by confidence | 0 of 60 | 0.00 | 0.00 | 0 | 0 | 0, 0 |
| 60 of 48 h | `minimize_cost` | day-ahead | **Per step (chosen)** | 59 of 60 | -20.06 | -92.44 | -185 | -371 | 0, 0 |
| 60 of 48 h | `minimize_cost` | predicted | Average of price times confidence | 31 of 60 | -9.33 | -21.78 | -95 | -126 | 0, 0 |
| 60 of 48 h | `minimize_cost` | predicted | Average weighted by confidence | 0 of 60 | 0.00 | 0.00 | 0 | 0 | 0, 0 |
| 60 of 48 h | `minimize_cost` | predicted | **Per step (chosen)** | 60 of 60 | -14.16 | -59.10 | -240 | -379 | 0, 0 |
| 60 of 48 h | `minimize_cost` | random | Average of price times confidence | 51 of 60 | -2.90 | -20.68 | -132 | -233 | 55, 54 |
| 60 of 48 h | `minimize_cost` | random | Average weighted by confidence | 1 of 60 | 0.00 | 0.00 | 0 | 0 | 55, 55 |
| 60 of 48 h | `minimize_cost` | random | **Per step (chosen)** | 60 of 60 | -240.82 | -858.83 | -2211 | -336 | 55, 1 |
| 40 of 48 h | `balanced` | day-ahead | **Per step (chosen)** | 37 of 40 | -0.94 | -11.07 | 2 | -0 | - |
| 40 of 48 h | `balanced` | predicted | **Per step (chosen)** | 31 of 40 | 1.10 | -2.84 | 0 | -0 | - |

- With `minimize_cost`, the plans become cheaper in total, but not each of them: a certain small gain still goes before an uncertain larger one. That is what the confidence is for.
- Two plans still cost more than idling. Both have random confidences, some near 0. The solver may also buy at an uncertain 0.40 to use it at a certain 0.38, because it expects less than 0.40. The gain threshold can idle such a plan.
- With `balanced`, the plans of a few hours import less and cost a little more, which is what the strategy pays for. Over 48 hours the import stays the same, and the cost goes down 0.94 EUR or up 1.10 for 40 houses together. Its value of stored energy is not multiplied by the weight of the cost, unlike the prices. That was so before and did not change.
- The charge at the end is lower, because energy is no longer bought only for its value at the end.
- With a confidence of 1.0 in every step the model for the solver is the same as before, so no plan changes.

**The reported `soc_credit_eur` does not count the confidence.** All reported costs are money at the published prices, and the gain threshold and the saving add them up. With the confidence in only one of them, the sum would again compare a full price with a reduced value. The gain, `idle_cost_eur - optimised_cost_eur + soc_credit_eur`, would then no longer be money: in the 400 short households with predicted prices, `minimize_cost` and a threshold of 0.10 EUR, 3 more plans would be idled although they gain at least that.

**Known limits.**

- In a step with a confidence of 0 nothing counts, so the solver may do anything there, also use up stored energy. A wear cost prevents most of that.
- A car that can only charge, the heat of a house and an appliance have no stored value to weigh. Their work is moved to an uncertain step because it looks cheap: with 0.25 EUR/kWh now and 0.30 at a confidence of 0.5 later, the car charges later. That is a different fault, in the cost of import itself, and still open.

**Rejected.** The first two options in the table, and replacing every price by the expected price, `confidence x price + (1 - confidence) x average`. The last one is the same as the chosen rule apart from losses, and also solves the second known limit. But it changes what the confidence means for every device, and it was not clearly better for storage: over 48 hours it saved 5.52 EUR instead of 14.16 with predicted prices, 15.50 instead of 20.06 with day-ahead prices, and 269 instead of 241 with random confidences.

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

**The gain is in money at the published prices.** Wear and confidence do not count, as in the reported costs. So a plan can have a negative gain: the solver expects an uncertain price to lie closer to the average than it was published.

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
