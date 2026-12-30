# One closed-loop enforcer per step

Status: accepted
Date: 2026-12-30 (recorded; the decision was taken earlier, in plans 29, 38 (zero-export), 42-44 and 55)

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
