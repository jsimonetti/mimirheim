# A state outside its range returns first

Status: accepted
Date: 2026-12-30 (recorded; taken over from IMPLEMENTATION_DETAILS)
Extended: 2026-12-31, with limits that cannot be kept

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

## A limit that cannot be kept

A device can also start inside its range and still be unable to keep a limit: a weak heat pump in severe frost, or a heat demand or departure target that the grid connection cannot carry. Three limits may then be missed: the comfort band of a room, the heat demand, and the departure target of a car.

- **The first attempt has only hard limits.** It is the same model as before, without a single extra variable. When it finds a schedule, every limit is kept, whatever the prices are. No price can change that, because nothing in the model has a price for missing a limit.
- **A second attempt follows only when the first finds no schedule.** It adds a variable for how far each of the three limits is missed. As for a recovery, a solve without prices finds the smallest total, and the later solves keep it. A limit that can be kept beside the others has a shortfall of zero there.
- **That solve looks for the exact optimum.** The usual gap of 0.5 percent is a share of the total. Beside a room that is far too cold, it would allow a car to leave a little short for no reason.
- **Heat never makes a room too warm.** The band may be exceeded only in steps without heat, so only by the weather. Otherwise the plan would overheat a room before a cold night, and give up a limit that can be kept.
- **The total is in kWh, and it decides which device falls short** when they do not fit together. A heat demand counts in heat and a car in charge. A room counts in the electricity that it takes to make up for the missing degrees, again for each step in which it is outside its band. Example: a house has 4 kW for two hours, for a heat pump of 2 kW with a COP of 4 that needs all that time, and for a car that needs 3 kW. A kWh of electricity gives the house 4 kWh of heat and the car 1 kWh of charge. So the heat demand is met, and the car leaves 2 kWh short. In general a heat pump goes before a car, and a room that stays cold for hours goes before both.
- **Without time there is no schedule.** When the first attempt uses up the time limit without a plan and without a proof that there is none, nothing is known about the limits. The second attempt then usually has no time either. When it has, its shortfall counts only with a proof that it is the smallest. After a proof that not every limit can be kept, a shortfall without such a proof is accepted, and the warning says so.

Each limit that is missed gives a warning with the device, the limit and the shortfall.

## Rejected options

- **A penalty in the objective.** It needs a weight above any price, and `minimize_consumption` has no prices in its first solve.
- **One model that always has the variables for a shortfall.** It would need an extra solve in every cycle, also in the many in which every limit can be kept.

## Known limitations

- Some limits still leave the house without a schedule when they cannot be kept: the range of a tank that starts inside it, the time window of an appliance that the connection cannot carry, a load above the import limit, and panels that cannot be limited above the export limit.
- It can take the solver longer than the time limit to find out that no schedule exists. That happens when the limits can be kept on average, but not with whole steps and minimum runs over a long horizon. The house then has no schedule either.
