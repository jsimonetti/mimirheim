# A state outside its range returns first

Status: accepted
Date: 2026-12-30 (recorded; taken over from IMPLEMENTATION_DETAILS)

## Context

A measured state can lie outside its configured range: a tank above its setpoint, a room colder than its comfort band, a battery below `min_soc_kwh`. No schedule can have it back at the end of the first step. With only the normal limits, the whole house would get no schedule.

## Decision

- **The device returns as fast as it can, whatever the prices are.** It is slower only where the rest of the house is in the way. This holds for tanks, rooms, batteries, hybrid inverters and connected cars. README, "Measured states outside their range", describes what the user sees.
- **A start inside the range changes nothing.** The model has no extra variables then, so the limits are hard and the solve takes as long as before.
- **A solve of its own settles the recovery, before any costs.** It finds the smallest total delay, in kWh, and the later solves keep it. Costs can therefore not trade recovery for money, and nobody had to choose the weight of a penalty. The delay is usually zero, and then the gap of the solver plays no part. It gets a tenth of the time budget.
- **A heat demand that is out of reach is lowered to what the heat pump can deliver**, with a warning. For a combined heat pump that is every step that hot water does not need, when the tank is heated as late as its minimum allows. No schedule leaves more steps for the house.
- **The minimum gain never replaces the schedule by an idle one** while a battery, hybrid inverter or car has to recover.

## How it is modelled

A device keeps its normal variables and limits, called `within` here. For a start below the range, the real state is:

```
real[t] = within[t] - unavoidable[t] - late[t]
```

For a start above the range both are added. The physics, the value at the end of the horizon and the published charge use the real state. The line for reduced power and the cost of a low charge use `within`, because outside the range that line would give a negative limit.

- `unavoidable` is a number: how far outside the range the state still is when the device does its best from the start. Its best is full power or, for a tank or room that is too warm, no power. It is zero from the step in which the device can be back, so from there the limit is hard.
- `late` is a variable: how much further outside the state is because of the rest of the house, such as a connection that cannot carry the device, or two batteries that share a direction and must recover in opposite ones. A heater that only has to stay off can always do that, so it has no `late`.

A tank that starts above its setpoint follows its unheated temperature until heat fits again. It counts as full, so it may end a run that is too short.

## Rejected options

- **A penalty in the objective.** It needs a weight above any price, and `minimize_consumption` has no prices in its first solve.

## Known limitations

- A demand that the heat pump could meet, but the grid connection cannot, still leaves the house without a schedule. So does the departure target of a car.
- A room that starts inside its band and cannot be kept there leaves the house without a schedule.
