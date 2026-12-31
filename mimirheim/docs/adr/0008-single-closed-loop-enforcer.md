# One closed-loop enforcer per step

Status: accepted
Date: 2026-12-30 (recorded; the decision was taken earlier, in plans 29, 38 (zero-export), 42-44 and 55)
Extended: 2026-12-30, with the model details that were in IMPLEMENTATION_DETAILS

## Context

Some batteries, EV chargers and PV inverters can hold the grid exchange at zero by themselves, using their own current measurement. The first version switched this on for every device that supports it. Two such controllers work against each other: the battery takes up a surplus while the inverter curtails it, the meter shows import, both back off, and the surplus returns. This causes wear, inverter faults and short export peaks.

## Decision

- **At most one device controls the grid exchange per step.** The others follow their planned power. The choice is made after the solve, only for steps with a planned exchange near zero.
- **The capability flag is also the permission.** A user who does not want mimirheim to use a mode leaves the flag off. There is no separate policy setting.
- **The most efficient device wins.** Ties are decided by remaining headroom, then wear cost, then device type, then name, so the result never depends on ordering in the config. PV scores zero on purpose: curtailing wastes free energy, so it is the last resort.
- **The role does not move for small differences** (`switch_delta`) and stays for a minimum number of steps (`min_enforcer_dwell_steps`). This holds within one solve; nothing is remembered between solves.
- **EV load balancing is always on while plugged in**, except when that charger or a battery is the enforcer, because both measure the same grid current.
- **The solver still plans the power of the controlled device.** The device will charge or discharge during that step. Leaving it out of the plan would make the state of charge wrong in every step around it. Differences are corrected by the next solve, which starts from the measured state of charge.

`zero_exchange` works in both directions and therefore requires `v2h` on an EV charger. `zero_export` on PV only prevents export.

## Rejected options

- **Switching the mode on for all capable devices.** See the context.
- **Choosing by headroom only.** This was the second version. It ignored conversion losses.
- **A policy setting per device** next to the capability flag. Two settings can contradict each other and add nothing.
- **Setting the planned power to zero in controlled steps.** This makes the plan wrong, as described above.

## Known limitations

- A hybrid inverter that is the enforcer does not switch off EV load balancing. The plan argued that the two regulate different quantities. That does not fit the reason given for batteries, and it has not been tested on hardware.
- An EV charger that balances the load by itself still gets a power setpoint. The original design was that it gets none, because the charger ignores or fights it. Publishing the setpoint is the accepted behaviour.

## Why the rules are as they are

The rules themselves are in the spec, `mimirheim/docs/specs/closed-loop-enforcer.md`.

**Rounding does not decide.** A plan often lies exactly on a limit: a house that draws a constant 50 W with an idle battery imports exactly the default `exchange_epsilon_kw`, and the solver returns 0.05 or 0.05000000000000001. Two equal batteries that both charge at 1 kW are returned as 1 and 1.000000001. Without a tolerance that last bit moves the role, or switches the mode on and off, between two solves of the same plan. The tolerance applies to the comparison only and does not change a configured value.

**How equal devices are compared.** Going down from the best score, a device is equal when it is within the tolerance of the one before it. Nothing can then lie between two equal devices and separate them, and their order has no influence. Three simpler ways do not have these properties: comparing with the best score only, rounding the scores, and comparing pairs. A chain of small differences counts as equal, which is negligible for the few devices in a house. Two devices that really differ by exactly the tolerance can still be decided by rounding.

**Both efficiencies in a comparison are of the same step.** On an efficiency curve the value changes with the exchange. Comparing with the value from the step in which the enforcer was chosen could move the role between two identical batteries.

**A battery must be able to move both ways.** The enforcer corrects forecast errors, and nobody knows their sign. A battery that is full cannot take up a surplus, and an empty one cannot cover a shortage. The charge at the end of the step counts too, because a planned discharge that ends at the minimum has already used the room that a shortage would need. A battery that discharges from full can still take up a surplus by discharging less.

**Near full or empty is measured in energy**: what the margin takes in one step. The minimum of 0.1 % of the capacity prevents that rounding makes a full battery eligible when `headroom_margin_kw` is 0.

**Planned power below 0.05 kW is noise of the solver.** It must not give a full battery the headroom of one that discharges. It is a constant, not a setting. An automation that protects held steps should use the same value, or it refuses steps that mimirheim marked.

**The raised minimum of a full-charge policy counts as empty.** A closed loop that covers the house would discharge below it and undo the policy.

**A hold for a full charge is protected.** A closed loop drops the planned target, so the house would drain the hold. An automation that protects the hold would refuse the command, and then nobody enforces while load balancing is off. The hold includes its last step, also when the battery was already full at the start and the plan held it one step less. The published fields do not distinguish the two, and one step without the battery costs less than a step that the automation refuses.

**A hybrid inverter near full or empty is always excluded.** Its power includes its panels, so what its battery can still do cannot be read from the plan.

**A schedule may have no state of charge per step.** Idle schedules (`min_dispatch_gain_eur`) had none until 2026-12-31, and a dump file can still hold one. For a battery the charge then follows from the power. For a hybrid inverter it does not, because panels may give that power. An estimate would let a full one drift away from full, so its measured charge is kept.

## Known limitations of the choice

- A full hybrid inverter that could reduce its panels, or an empty one that exports solar power, is excluded although it could enforce. Away from full and empty, its room to supply more is not checked, so one that already discharges at its limit can be chosen.
- `hybrid_inverters.*.outputs.exchange_mode` has no derived topic. Without a topic in the configuration, a hybrid inverter can be chosen that never receives the command.
- Without a known state of charge, only the room to take up power is checked.
