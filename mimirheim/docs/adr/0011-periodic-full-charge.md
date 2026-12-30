# Periodic full charge of a battery

Status: accepted
Date: 2026-12-30 (recorded; the decision was taken earlier, in plans 66 and 67)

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
