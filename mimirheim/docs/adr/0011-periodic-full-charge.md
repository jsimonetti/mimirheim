# Periodic full charge of a battery

Status: accepted
Date: 2026-12-30 (recorded; the decision was taken earlier, in plans 66 and 67)
Extended: 2026-12-30, with the model details that were in IMPLEMENTATION_DETAILS
Extended: 2026-12-31, with the margin for rounding

## Context

A lithium battery that is never charged to the top stops balancing its cells and slowly loses capacity. Victron's BatteryLife raises the minimum charge when a battery is often empty. Its source (`dbus-systemcalc-py`, `delegates/batterylife.py`) shows what it does and does not do:

- The minimum rises by 5 percentage points when the battery reaches it, at most once a day and to at most 80 %. It does not react to a missed full charge.
- Reaching 85 % and 95 % lowers it again by 5 points each. It is a gradual decline, not a reset.
- Nothing commands a full charge, and nothing keeps the battery full. The time at the top comes from the charger, about two hours.

A rising minimum alone therefore never guarantees a full charge.

## Decision

- **The trigger is the time since the last measured full charge.** That is what damages the cells. Being empty often is only related to it.
- **The minimum rises one step per missed interval and drops to zero after a full charge.** Victron needs a gradual decline because its trigger is a discharge; here the goal is simply met.
- **When the deadline is within the horizon, the battery must reach the target.** This is a requirement on the state at a moment, not an instruction to charge then. The solver still picks the cheapest hours.
- **The battery stays there for `hold_hours`** (2 by default, Victron's absorption time). Balancing needs time at the top; one moment is not enough.
- **Plan for 100 %, accept 97 %.** Cells balance only at the top, but a battery management system does not always report exactly 100.
- **Only measurements count**, including the hold. A plan that intended a full charge does not.
- **An extra solve finds the step where the target can be reached**, only when a charge is due. It looks for a schedule that closes the gap to the target as early as possible, without prices. The target is then set where that schedule reached it, so the real solve is always feasible. If the target is never reached, the best level found is required, but only when the extra solve was proven optimal. It uses at most a third of the time budget.
- **The state is kept in a retained topic**, which is read again at startup. A battery that was never seen full starts its first interval at the first observation.
- **Such a cycle is never skipped** for having too little financial gain.

## Rejected options

- **A price on not being full.** It was built and removed. `minimize_consumption` cannot see it in its first solve, and `balanced` can outbid it. The right amount depends on the prices of the household, so it cannot be checked.
- **Calculating the reachable step without the solver.** About 200 lines reproduced the charge limits. Five review rounds each found a case where the result was wrong, in both directions.
- **Maximising total stored energy in the extra solve.** With two batteries it fills the efficient one beyond its target before charging the other.
- **Searching for the best period to hold.** That needs a yes/no variable per step.
- **A maximum charge below 100 % in normal use.** No configuration should lose capacity to a rule it did not ask for. A `max_soc_pct` can be added later.

## Known limitations

- When the raised minimum is above the current charge, the current charge becomes the limit for the whole horizon. The plan may charge above it and return.
- The extra solve does not prove that a lower level is the hardware maximum, or that the step is the earliest possible. The next solve tries again.
- When the target is not reached, the best level is required for one step, without a hold. Set `target_pct` to what the battery does reach.
- A battery that never reports `full_threshold_pct` never resets, and the target returns in every solve. An alarm for a difference between planned and measured charge would be the solution.
- One measurement below the threshold restarts the hold.
- A restart during a hold costs one extra hold, because only the completion time is stored.

## Details of the extra solve

**Why the solver is asked.** Whether a battery can reach a charge by a certain step depends on the reduced power near full, the minimum power, the efficiency curve, the load, the import limit and every other device on the connection, all at once.

**Why the gaps are added per battery.** A kWh counts only while that battery is below its own target, so filling another one past its target gains nothing.

**Two cases in which a reachable target is missed.** A battery that stays just below the target for many steps can score better than one that touches it once and must then go down. And with two batteries, refilling one that was already full can reduce the total more than lifting the other to its target. The target is then lowered to what the extra solve reached. That is safe but too low, and the next solve tries again. Asking "is there any step in which it reaches the target" would avoid this, but needs a yes/no variable per battery and step.

**A target of 0** means that the extra solve was proven and no charge is possible. An empty target means that it did not settle the question. A target of 0 adds no constraint, and arbitration and the minimum gain ignore it. A battery with `min_soc_kwh` above 0 gets at least that value.

**The margin for rounding.** The target is read from a plan, and a plan may hold slightly more than is possible, because the solver keeps each constraint only to about 1e-7 (ADR 0001, "The tolerance of CBC"). A target that is too high by the last digits leaves the house without a schedule. That happened in household 700273: the plan had 0.5709692 kWh, the most possible was 0.5709666, and the margin was a fixed 1e-6 kWh.

The charge adds up the errors of all steps, so the margin grows with the horizon: 3.5e-7 kWh per step. That is an error of 1e-7 kWh in the row that tracks the charge, plus 1e-7 kW in each of about ten bounds and rows that limit the power in a step, for a quarter of an hour. For 72 hours it is 1e-4 kWh, or 0.1 Wh. The constraint asks this much less than the target. The status reports the target itself. The same margin is used to decide whether a plan reaches the target. A target that equals the capacity would otherwise count as missed in every solve.

## The raised minimum

The rule is `soc >= min(raised minimum, measured charge)`. The minimum rises exactly when a battery has been low for a long time, so it is often above the current charge. Without the `min` there would be no schedule. An inverter does the same: it stops discharging, and does not lift the battery.

The limit is one number for the whole horizon, which is the first of the limitations above. "Once above, stay above" would need a yes/no variable per step, or a forced charge that ignores prices. The battery never ends up lower than it started, and the full charge still comes in time.
