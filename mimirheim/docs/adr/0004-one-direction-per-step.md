# One direction per step

Status: accepted
Date: 2026-12-30 (recorded; the decision was taken earlier, in plans 02, 07, 19 and 38 (zero-export))
Extended: 2026-12-30, with the model details that were in IMPLEMENTATION_DETAILS

## Context

A solver that may charge and discharge, or import and export, in the same step can find plans that no hardware can follow. Prices and losses usually make this unattractive, but not always: at negative prices, wasting energy pays, and among plans of equal cost the solver may return any of them.

## Decision

Direction is a hard rule, enforced with a yes/no variable per step:

- one per battery, EV charger and hybrid inverter, always present
- one for the grid connection, always present
- one shared by all batteries when there are two or more, and one shared by all EV chargers with V2H when there are two or more chargers, so that one battery does not charge another

A second yes/no variable allows a device to stay idle when both minimum powers are set, or when one is set and the direction is shared. Without it such a device would be forced to run.

Energy may still flow between a battery and an EV. They have different wear costs, limits and deadlines, so that can be worthwhile. For the same reason an EV without V2H may charge from another EV (decided by the maintainer on 2026-12-30).

## Rejected options

- **A config option to turn the rule on**, first `staged_control` for batteries and `prevent_simultaneous_import_export` for the grid. No household needs the impossible plan, so the option only allowed a wrong setting. Config options for the shared directions were considered and rejected for the same reason.
- **Two yes/no variables for the grid**, one per direction. One is enough.
- **Relying on losses and wear cost** to make a round trip unattractive. This fails when costs tie or prices are negative.

## Known limitations

- Two batteries cannot move in opposite directions in one step, even when that would be useful, for example when one is above its preferred level and the other has a deadline. The plan then uses neighbouring steps.
- The shared direction variable is created for chargers that cannot discharge as well. It has no effect there, which is what exempts them.

## How it is modelled

**One device or the grid.** Each direction has its own power, never below zero, and `mode` is 0 or 1 per step. One signed power would allow only one efficiency for both directions.

```
charge    <= max_charge_kw    * mode
discharge <= max_discharge_kw * (1 - mode)
```

The grid uses the same pair with import and export. Because each value of `mode` forces one of the two to zero, no third constraint is needed.

**A shared direction.** `build_and_solve` creates the `mode` before the devices create their variables, and gives it to each device of the type. A device that would make its own then uses the shared one. A chain through two devices always loses energy, so the costs usually prevent it, but not when several plans cost the same.

**The idle state** (`active`). With a minimum power in both directions, `mode` alone forces the device to run: there is no value for which it may rest. `active` adds that value. At 0 the device rests, at 1 it runs in the direction of `mode` with the minimum of that direction:

```
charge    <= max_charge_kw    * active
discharge <= max_discharge_kw * active
charge    >= min_charge_kw    * (mode + active - 1)
discharge >= min_discharge_kw * (active - mode)
```

The first two rows are needed as well. Without them the solver could set `active` to 0 and still charge below the minimum. In the last two rows the right side is above zero only in the combination where that minimum applies.

`active` exists only where it is needed:

- **Both minimums are set.** With one minimum, a device that owns its `mode` rests by choosing the other direction at zero power.
- **One minimum is set and the direction is shared.** A neighbour that charges sets the direction for all. A full battery with only `min_charge_kw` would then have to charge, so no battery could.
- **An EV charger without V2H has `min_charge_kw`.** It has no other direction to rest in.

A hybrid inverter never shares its direction, so it needs `active` only when both minimums are set.
