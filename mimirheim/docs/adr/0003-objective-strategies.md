# Objective strategies

Status: accepted
Date: 2026-12-30 (recorded; the decision was taken earlier, in plans 12, 17 and 44)

## Context

A user chooses between lowest cost, lowest grid import, and a mix. Several details of the objective look arbitrary in the code but have a reason.

## Decision

- **Confidence scales the cost of energy, not the cost of wear.** A step with an uncertain forecast counts for less. Wear happens whatever the forecast was.
- **`minimize_consumption` solves twice.** The first solve finds the lowest possible import volume. The second keeps that volume, with a margin of 0.0001, and minimises the full cost objective. The margin prevents rounding differences between the two solves from making the second one infeasible.
- **The value of stored energy counts only in the second solve.** In the first it would reward charging from the grid, which is what that solve must avoid.
- **`balanced` uses total import as its self-sufficiency term**, with weights that are normalised to a sum of 1.
- **Power caps are constraints, not costs.** They hold under every strategy.
- **Energy left at the end of the horizon is worth the average import price, after the loss of taking it out of the battery.** That is the best estimate of the import that it will save. Without this value the solver empties every battery at the end of the horizon.
- **`exchange_shaping_weight` adds a small cost on all grid exchange**, off by default. With flat prices many schedules cost the same, and this prefers the one with the least exchange. Around 0.0001 EUR/kWh is low enough not to influence real price differences.

## Rejected options

- **A second solve that only maximises export revenue.** This was the first design for `minimize_consumption`. It did not look at import prices, so the import happened at arbitrary moments.
- **A separate `zero_exchange` strategy.** Under net metering, `minimize_cost` with a small `exchange_shaping_weight` and a realistic wear cost gives the same result. Another strategy would add a choice for the user without a real difference.
- **Penalties in the first solve of `minimize_consumption`.** That solve sees only constraints. Anything that must hold under every strategy has to be a constraint.
