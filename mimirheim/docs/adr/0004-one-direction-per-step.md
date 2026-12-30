# One direction per step

Status: accepted
Date: 2026-12-30 (recorded; the decision was taken earlier, in plans 02, 07, 19 and 38 (zero-export))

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
