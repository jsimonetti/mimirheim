# A state outside its range returns first

Status: accepted
Date: 2026-12-30 (recorded; taken over from IMPLEMENTATION_DETAILS)
Extended: 2026-12-31, with limits that cannot be kept and appliances that do not fit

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

A device can also start inside its range and still be unable to keep a limit: a weak heat pump in severe frost, or a heat demand or departure target that the grid connection cannot carry. Four limits may then be missed: the comfort band of a room, the lowest temperature of a tank, the heat demand, and the departure target of a car.

- **The first attempt has only hard limits.** It is the same model as before, without a single extra variable. When it finds a schedule, every limit is kept, whatever the prices are. No price can change that, because nothing in the model has a price for missing a limit.
- **A second attempt follows only when the first finds no schedule.** It adds a variable for how far each of the limits is missed. As for a recovery, a solve without prices finds the smallest total, and the later solves keep it. A limit that can be kept beside the others has a shortfall of zero there.
- **That solve looks for the exact optimum.** The usual gap of 0.5 percent is a share of the total. Beside a room that is far too cold, it would allow a car to leave a little short for no reason.
- **Heat never makes a room too warm.** The band may be exceeded only in steps without heat, so only by the weather. Otherwise the plan would overheat a room before a cold night, and give up a limit that can be kept.
- **The total is in kWh, and it decides which device falls short** when they do not fit together. A heat demand counts in heat and a car in charge. A room counts in the electricity that it takes to make up for the missing degrees, again for each step in which it is outside its band. A tank counts in the same way. Example: a house has 4 kW for two hours, for a heat pump of 2 kW with a COP of 4 that needs all that time, and for a car that needs 3 kW. A kWh of electricity gives the house 4 kWh of heat and the car 1 kWh of charge. So the heat demand is met, and the car leaves 2 kWh short. In general a heat pump goes before a car, and a room that stays cold for hours goes before both.
- **Without time there is no schedule.** When the first attempt uses up the time limit without a plan and without a proof that there is none, nothing is known about the limits. The second attempt then usually has no time either. When it has, its shortfall counts only with a proof that it is the smallest. After a proof that not every limit can be kept, a shortfall without such a proof is accepted, and the warning says so.

Each limit that is missed gives a warning with the device, the limit and the shortfall.

## A tank that cannot stay warm

A boiler or the tank of a combined heat pump can start warm enough and still not stay so: it cools faster than it is heated, the connection is too small, or a step of heat does not fit. Then `min_temp_c` may be missed in the second attempt, as above. Three things are special.

- **Heat never takes a tank above `setpoint_c`.** Nothing else limits the temperature: `setpoint_c` is the only upper limit that the configuration has, and a real thermostat stops there. Example: a tank of 100 litres at 50.2 C has a range of 50 to 50.5 C, and a step at 4 kW adds 8.6 C. Heating at once would give almost 59 C. The plan instead lets the tank cool to about 42 C, where a whole step fits. ADR 0007 has rejected heating above the setpoint before.
- **For a combined heat pump, hot water comes first.** The house gets no heat in a step that leaves the tank too cold while a step of heat would fit. The smallest total alone would let the water get too cold in frost, also when the heat pump can keep it warm, because a cold house can use the same electricity.
- **One extra row per step shortens the slow solves.** The heater runs for whole steps, so a tank that is too cold lacks at least a certain number of degrees, and one more step of heat then takes away all of them. The row says so. Without it, the solver counts on a part of a step, as in ADR 0007, "Which temperatures a tank can reach". It removes no schedule. At 72 hours, a boiler with a minimum run took 6 seconds with the row and 18 without it, and cases that take a few seconds became up to 2 seconds slower.

## An appliance that does not fit

An appliance (`deferrable_loads`) can need more power than the connection has left in its window, or two can have to run at the same time. In the second attempt it may therefore start after its window, or be left out. The rules are in `mimirheim/docs/specs/deferrable-loads.md`.

- **A window gives way last.** A solve of its own comes before the one for the smallest total. It lets every other limit give way first, so a window is missed only if the run does not fit even with the heat pump off and the car waiting. A house that already got a schedule in the second attempt therefore keeps every appliance in its window.
- **Why the window is not in the total.** The total compares kWh, and a late run lacks none. Any number for the delay would be the weight of a penalty that somebody has to choose. The price of this order is that a room can get colder, or a car can leave with less, where a dishwasher that waits an hour would have prevented it.
- **Starting late comes before leaving out.** That solve first leaves out as few appliances as possible, and then makes the total delay in steps as small as possible. Costs play no part in either. Within the window the later solves still choose the cheapest start.
- **An appliance with a published start does not move.** It draws its power whatever the plan says, and the automation has already programmed a later start. It counts as a load.
- **The connection stays hard.** Loads, panels that cannot be limited and appliances with a published start can need more than it carries. A plan that ignores this would trip a fuse. There is no schedule then, and a warning names the devices, the limit and the time at which it is exceeded the most.
- **The recommended start of an appliance without a run is cleared**, with an empty retained message. Otherwise an automation could act on the start of an earlier schedule, when there is no room. One rule covers every reason for having no run: left out, a window that has passed or has no room, or no window. The topic then never holds a start that the present schedule does not contain.
- **Not for an appliance that is running or has a published start**, because its automation has acted on the recommendation. That is judged with the starts known after the solve, so one that arrived during the solve counts. A failed solve clears nothing: the last schedule stays, and its starts with it.
- **The empty message is sent once.** A new process does not know what an earlier one left on the topic, so it clears it once. After a reconnect the broker may have an older message, so the next solve clears it again. The reconnect itself does not, because the appliance can have started since the last solve.

## Rejected options

- **A penalty in the objective.** It needs a weight above any price, and `minimize_consumption` has no prices in its first solve.
- **One model that always has the variables for a shortfall.** It would need an extra solve in every cycle, also in the many in which every limit can be kept.

- **A third attempt for the windows of appliances.** It would keep them out of the second model, but it needs a proof that the second attempt has no schedule, and that proof can take all the time.

## Known limitations

- A load above the import limit, and panels that cannot be limited above the export limit, still leave the house without a schedule.
- A late start is not remembered. Once the window has no room left for a run, the next solve no longer plans the appliance, unless the automation has published the start on `topic_committed_start_time`. mimirheim cannot tell a late run from a window that was never cleared.
- mimirheim knows that an appliance runs only from `topic_committed_start_time`. Without that, the recommended start is cleared during the run, once the window has no room left.
- A tank that could stay warm can still be too cold, when keeping it warm would cost another device a larger shortfall. In 900 random households that were asked too much, this happened in four. The smallest total decides, as between a room and a car. A combined heat pump can also skip heating its tank ahead of a time without room on the connection, when its house is too cold.
- The cooling rate of a tank is constant, so a plan can show water colder than its surroundings when a tank gets no heat for days.
- It can take the solver longer than the time limit to find out that no schedule exists. That happens when the limits can be kept on average, but not with whole steps and minimum runs over a long horizon. The house then has no schedule either.
