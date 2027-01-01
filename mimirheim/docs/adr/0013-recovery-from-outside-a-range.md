# A state outside its range returns first

Status: accepted
Date: 2026-12-30 (recorded; taken over from IMPLEMENTATION_DETAILS)
Extended: 2026-12-31, with limits that cannot be kept, what happens when the time runs out, a start for the solver, appliances that do not fit, and power that cannot change above a limit
Extended: 2027-01-01, with a check after a recovery that is not finished, and excesses that are fixed per step only after the shortfalls

## Context

A measured state can lie outside its configured range: a tank above its setpoint, a room colder than its comfort band, a battery below `min_soc_kwh`. No schedule can have it back at the end of the first step. With only the normal limits, the whole house would get no schedule.

## Decision

- **The device returns as fast as it can, whatever the prices are.** It is slower only where the rest of the house is in the way. This holds for tanks, rooms, batteries, hybrid inverters and connected cars. README, "Measured states outside their range", describes what the user sees.
- **A start inside the range changes nothing.** The model has no extra variables then, so the limits are hard and the solve takes as long as before.
- **A solve of its own settles the recovery, before any costs.** It finds the smallest total delay, in kWh, and the later solves keep it. Costs can therefore not trade recovery for money, and nobody had to choose the weight of a penalty. The delay is usually zero, and then the gap of the solver plays no part. It gets a tenth of the time budget. See "A recovery that is not finished" for when that is too short.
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

**Hot water that is needed later counts for a combined heat pump.** A tank that cools faster than it is heated can never catch up, so it gets its heat in time for the steps that follow. The house may then get nothing, although the tank is still warm.

## A limit that cannot be kept

A device can also start inside its range and still be unable to keep a limit: a weak heat pump in severe frost, or a heat demand or departure target that the grid connection cannot carry. Four limits may then be missed: the comfort band of a room, the lowest temperature of a tank, the heat demand, and the departure target of a car.

- **The first attempt has only hard limits.** It is the same model as before, without a single extra variable. When it finds a schedule, every limit is kept, whatever the prices are. No price can change that, because nothing in the model has a price for missing a limit.
- **A second attempt follows only when the first finds no schedule.** It adds a variable for how far each of the limits is missed. As for a recovery, a solve without prices finds the smallest total, and the later solves keep it. A limit that can be kept beside the others has a shortfall of zero there.
- **That solve looks for the exact optimum.** The usual gap of 0.5 percent is a share of the total. Beside a room that is far too cold, it would allow a car to leave a little short for no reason.
- **Heat never makes a room too warm.** The band may be exceeded only in steps without heat, so only by the weather. Otherwise the plan would overheat a room before a cold night, and give up a limit that can be kept.
- **The total is in kWh, and it decides which device falls short** when they do not fit together. A heat demand counts in heat and a car in charge. A room counts in the electricity that it takes to make up for the missing degrees, again for each step in which it is outside its band. A tank counts in the same way. Example: a house has 4 kW for two hours, for a heat pump of 2 kW with a COP of 4 that needs all that time, and for a car that needs 3 kW. A kWh of electricity gives the house 4 kWh of heat and the car 1 kWh of charge. So the heat demand is met, and the car leaves 2 kWh short. In general a heat pump goes before a car, and a room that stays cold for hours goes before both.
- **A limit that can be kept may be missed in one case**: when the first attempt runs out of time without a plan and without a proof that there is none. See "When the time runs out".

Each limit that is missed gives a warning with the device, the limit and the shortfall.

## When the time runs out

The solver can need longer than the time limit to find a schedule, or to prove that there is none. The first attempt therefore gets two thirds of `solver.time_limit_seconds`, and the second one the rest, plus what the first did not use. The maintainer accepts the price: a limit that could be kept is then sometimes missed.

- **The second attempt runs only when the first has no plan.** A plan of the first attempt keeps every limit, so it is used, also when it is not proven to be the best.
- **The warning says what is known.** "Cannot be kept" needs a proof: from the first attempt, or from the solve for the smallest shortfall when that is proven to be the smallest. Without either, the warning says that the limit "is not kept" and that the time limit left no proof that it cannot be. The same holds for the window of an appliance.
- **The shortfall can be larger than needed**, when the solver does not find the smallest one in time. The solves for an appliance and for the shortfall together get at most 40 percent of the second attempt when there is no proof, and a quarter when there is one.
- **Finding nothing is no proof.** When the second attempt finds nothing in that time, and has no proof that there is nothing, it looks once more. It then also gets the third of the time that a due full charge could use, and the full charge gets what is left of that. No cycle becomes longer than one that finds a plan at once and needs every solve. With a proof the second attempt ends at once.

Example: the 72-hour benchmark `worst_case_72h`, with a room of 10 kWh/K that loses 0.25 kW/K, a band of 19 to 22 C, and a heat pump of 8 kW with a minimum run of 4 steps. One run warms the room by 2.8 C, almost the whole band. The first attempt finds no schedule in 59 seconds, and nor in 500. Yet a simple thermostat keeps this room in its band, and the rest of the house has a schedule beside it. So here the search fails, and not the house. That is why the second attempt gets a start, see the next section.

The share was chosen from these measurements, with one thread and six solves at a time. "Slow households" are the 33 of 342 random households of 24, 48 and 72 hours that take longer than 12 seconds. "Rooms" are eight variants of the example: 5 weather and heat pump combinations, two of them also with `minimize_consumption` and one with `balanced`. None of the eight had a schedule before. A limit of 20 seconds stands for a computer that is three times as slow. These measurements were made before the solver got a start, so the deviations of the rooms are no longer what a house gets.

| Share for the second attempt | 15 % | 25 % | 33 % | 50 % |
|---|---|---|---|---|
| Slow households without a schedule | 0 | 0 | 0 | - |
| Slow households with other costs | 2 | 6 | 7 | - |
| Of these more than 1 % worse, more than 1 % better | 1 and 0 | 3 and 0 | 3 and 1 | - |
| Slow households no longer proven to be optimal | 0 | 3 | 3 | - |
| Rooms with a schedule, limit of 59 s | 8 | 8 | 8 | - |
| Largest deviation of the room, limit of 59 s | 1.8 to 6.2 C | 1.8 to 19.5 C | 1.0 to 6.2 C | - |
| Longest solve, limit of 59 s | 59.5 s | 60.0 s | 59.5 s | - |
| Rooms with a schedule, limit of 20 s | - | 2 | 8 | 8 |
| Largest deviation of the room, limit of 20 s | - | 7.7 to 11.9 C | 7.7 to 25.9 C | 1.8 to 25.9 C |

These numbers were measured with the earlier solver, CBC. A third is the smallest share tried that gives a schedule on a slow computer too, and it costs ordinary households hardly more than a quarter. The excess of up to 1 second is the time to build the second model, and CBC stopping a little late; both also occurred before. The households that finish in the time of the first attempt get the same model. With a share of a third, 21 of the 22 that take 5 to 44 seconds got the same plan, each in a process of its own. The other one needed 35 seconds before, which is more than the search without preprocessing now gets (31.5 seconds). CBC can choose another plan when the computer is busy, or after other solves in the same process, also without this change.

## A recovery that is not finished

The solve for the smallest delay can run out of time with a plan that is far from the smallest. Its delay then became the limit for the later solves, for no reason. In the benchmark `cold_combi_tank_winter_48h` a tank was back above 42 C, and then cooled to 38.2 C because that was cheaper. HiGHS had stopped with a delay of up to 52 kWh, where zero is possible. So after an unfinished solve, one more solve checks which devices can do their best.

- **Each device falls short either not at all, or by no more than in that plan.** The check looks for the devices that can do without, those with the largest delay first. The plan that was found stays allowed, so the check never leaves a house without a schedule.
- **Without an answer in time, the limits are those of the unfinished plan,** as before. The next solve goes on from it.
- **It only concerns a delay against the best that the device can do on its own.** For a limit that cannot be kept, such as a comfort band, the best is not known, so its shortfall stays as it was found. The check never makes it larger.
- **It gets another tenth of the time of the attempt,** from the time for the costs. When the second attempt has a start, it is a twentieth, because `minimize_consumption` needs the rest. A full charge that is due gives up the same time, so a cycle does not become longer. With a proof from the first solve there is no check.

The check takes 1.5 to 2.5 seconds in that benchmark, of the 3.9 that it may use, with one thread. As a harder test, 304 random households of each generated kind got the slowest recovery there is in place of the fastest. Without the check 192 schedules broke a rule, and with it one did, see "Known limitations". Every household kept its schedule.

## A start for the solver

The solver begins with fractions of a step and rounds them. When one run warms a room by almost its whole band, nearly every rounding leaves the band. A thermostat has no such trouble. So when the first attempt ends without a schedule, the devices make a simple plan, and the second attempt gives that to the solver as a start.

- **The plan ignores prices.** A tank, a room or a heat demand is heated as soon as a whole run fits, and a combined heat pump takes the water before the house. An appliance starts as soon as it fits in its window. A car charges with what is left until it has its target.
- **The devices plan one after the other**, each with what the ones before it leave of the connection. So the plan also fits a small connection with several heat pumps. The car comes last, because it can use any power.
- **It is a suggestion.** The solver may change every part of it, and drops it when it leads to no schedule. The smallest shortfall is still the best that the solver finds, and the costs are still settled after it. ADR 0001, "A start", says what the solver does with it.
- **Every second attempt gets it, and no other solve.** A house with a schedule from the first attempt therefore keeps that plan. The first attempt could use the start too, but would then have to give up time that other households need for their search.
- **It also helps after a proof.** Until 2027-01-01 a second attempt got no start when the first had proven that a limit must give way. But that proof does not make it easy to find a plan. Two of eight large benchmark homes with too much load got no schedule at a limit of 59 seconds: the first solve found nothing in 3.7 seconds. With a start the same solve is proven in that time.
- **Without a proof, the solver gets 40 percent of the second attempt for the shortfall instead of a quarter.** With the start it usually needs a second, but at a limit of 20 seconds a quarter is hardly more than that. What it does not use goes to the solve for the costs.

The eight variants of the example, before and after, with one thread and six solves at a time:

| | 59 s, no start | 59 s, start | 20 s, no start | 20 s, start |
|---|---|---|---|---|
| With a schedule | 8 | 8 | 5 | 8 |
| That keep every limit | 0 | 8 | 0 | 8 |
| Largest deviation of a room | 1.8 to 6.2 C | none | 7.7 to 25.9 C | none |
| Largest deviation of a tank | 3.0 C | none | 5.5 to 11.6 C | none |
| Longest solve | 59.9 s | 59.6 s | 21.5 s | 22.0 s |

Without a start the results at 20 seconds differ per run: an earlier run gave all eight a schedule.

**The price is cost.** These schedules keep the limits, but they are far from the cheapest. For the variant of 5 C the last solve ends at -8.46 EUR over 72 hours with a limit of 59 seconds. With 160 seconds for that one solve it reaches -23.67 EUR. The house was not better off without a start: at 59 seconds that schedule cost 5 EUR more, with a room that was 2 C too cold.

**A start does no harm elsewhere.** As a test, 1140 random households went straight to the second attempt, with and without a start: 1080 generated ones and 60 of 24 and 48 hours. None lost its schedule or missed a limit by more. Four ended at other costs, all in solves that ran out of time: three lower and one higher (4.18 EUR more over 48 hours). In practice the first attempt finds a schedule for that last house, so it never gets a start.

## A tank that cannot stay warm

A boiler or the tank of a combined heat pump can start warm enough and still not stay so: it cools faster than it is heated, the connection is too small, or a step of heat does not fit. Then `min_temp_c` may be missed in the second attempt, as above. Three things are special.

- **Heat never takes a tank above `setpoint_c`.** Nothing else limits the temperature: `setpoint_c` is the only upper limit that the configuration has, and a real thermostat stops there. Example: a tank of 100 litres at 50.2 C has a range of 50 to 50.5 C, and a step at 4 kW adds 8.6 C. Heating at once would give almost 59 C. The plan instead lets the tank cool to about 42 C, where a whole step fits. ADR 0007 has rejected heating above the setpoint before.
- **For a combined heat pump, hot water comes first.** The house gets no heat in a step that leaves the tank too cold while a step of heat would fit. The smallest total alone would let the water get too cold in frost, also when the heat pump can keep it warm, because a cold house can use the same electricity.
- **One extra row per step shortens the slow solves.** The heater runs for whole steps, so a tank that is too cold lacks at least a certain number of degrees, and one more step of heat then takes away all of them. The row says so. Without it, the solver counts on a part of a step, as in ADR 0007, "Which temperatures a tank can reach". It removes no schedule. At 72 hours, a boiler with a minimum run took 6 seconds with the row and 18 without it, and cases that take a few seconds became up to 2 seconds slower.

## An appliance that does not fit

An appliance (`deferrable_loads`) can need more power than the connection has left in its window, or two can have to run at the same time. In the second attempt it may therefore start after its window, or be left out. The rules are in `mimirheim/docs/specs/deferrable-loads.md`.

- **A window gives way last.** A solve of its own comes before the one for the smallest total. It lets every other limit give way first, so a window is missed only if the run does not fit even with the heat pump off and the car waiting. A house that already got a schedule in the second attempt therefore keeps every appliance in its window.
- **Why the window is not in the total.** The total compares kWh, and a late run lacks none. Any number for the delay would be the weight of a penalty that somebody has to choose. The price of this order is that a room can get colder, or a car can leave with less, where a dishwasher that waits an hour would have prevented it.
- **Starting late comes before leaving out.** That solve first leaves out as few appliances as possible, and then makes the total delay in steps as small as possible. Costs play no part in either. Without a proof from the solver, the warning says so, see "When the time runs out". Within the window the later solves still choose the cheapest start.
- **An appliance with a published start does not move.** It draws its power whatever the plan says, and the automation has already programmed a later start. It counts as a load.
- **It never uses more of the connection than there is.** Only devices without a choice may exceed a limit, see "Power that cannot change above a limit".
- **The recommended start of an appliance without a run is cleared**, with an empty retained message. Otherwise an automation could act on the start of an earlier schedule, when there is no room. One rule covers every reason for having no run: left out, a window that has passed or has no room, or no window. The topic then never holds a start that the present schedule does not contain.
- **Not for an appliance that is running or has a published start**, because its automation has acted on the recommendation. That is judged with the starts known after the solve, so one that arrived during the solve counts. A failed solve clears nothing: the last schedule stays, and its starts with it.
- **The empty message is sent once.** A new process does not know what an earlier one left on the topic, so it clears it once. After a reconnect the broker may have an older message, so the next solve clears it again. The reconnect itself does not, because the appliance can have started since the last solve.

## Power that cannot change above a limit

Loads, panels that cannot be limited and appliances with a published start can need more than the connection carries, or more than a cap of `constraints`. Without a schedule, the house would keep an old one, also in the steps in which nothing is wrong. So the second attempt lets these devices exceed the limit.

- **Only where they need it.** `above_kw[t]` is the power above the limit in step `t`. It exists only in a step in which those devices together need more than the limit, and it is at most what they need above it. In every other step the limit is as hard as before. No other device can therefore add to an excess, whatever it would earn. A heat pump can still run in such a step when that makes the excess smaller: panels with only a switch may be on because it takes what may not be exported.
- **As small as possible, before anything else.** A solve of its own finds the smallest sum over the steps, before the one for the windows of appliances. The later solves keep that sum. Several divisions over the steps can have the same sum, so the solves for the windows and the shortfalls choose the one that suits them. After those, each step is fixed, so the solves for the costs cannot move an excess for money. A battery that can cover a load does so. A comfort band, a departure target and a window give way first, as they did when the limit was hard.
- **The connection goes before a cap.** When a house has both, the power above the limits of the connection is settled first, in a solve of its own. That limit can be a fuse, and a cap is a wish.
- **A house with a schedule from the first attempt is not touched.** Its model has no extra variable. The same holds for the second attempt of a house whose loads and panels stay below every limit.
- **An excess is never idled.** The gain threshold (ADR 0003) keeps the solved schedule when the idle one is above a limit.

## Rejected options

- **A higher limit in the whole horizon, or for the whole house.** Other devices would use the room, for example to export for money.
- **A penalty in the objective.** It needs a weight above any price, and `minimize_consumption` has no prices in its first solve.
- **One model that always has the variables for a shortfall.** It would need an extra solve in every cycle, also in the many in which every limit can be kept.

- **A third attempt for the windows of appliances.** It would keep them out of the second model, but it needs a proof that the second attempt has no schedule, and that proof can take all the time.

## Known limitations

- After an unfinished recovery, a device that the rest of the house holds up for one step may fall short by all that the unfinished plan did. The check knows only "its best" and "as in the plan".
- The smallest total of power above a limit decides, not the highest peak. Two steps of 2 kW above it count the same as one of 4 kW. An earlier appliance or a warmer tank can therefore come with a higher peak.
- Everything else gives way to a limit on grid power. A tank can therefore cool below its minimum to have room for sun later, or an appliance can run after its window, when that lowers the export above a limit.
- A late start is not remembered. Once the window has no room left for a run, the next solve no longer plans the appliance, unless the automation has published the start on `topic_committed_start_time`. mimirheim cannot tell a late run from a window that was never cleared.
- mimirheim knows that an appliance runs only from `topic_committed_start_time`. Without that, the recommended start is cleared during the run, once the window has no room left.
- A tank that could stay warm can still be too cold, when keeping it warm would cost another device a larger shortfall. In 900 random households that were asked too much, this happened in four. The smallest total decides, as between a room and a car. A combined heat pump can also skip heating its tank ahead of a time without room on the connection, when its house is too cold.
- The cooling rate of a tank is constant, so a plan can show water colder than its surroundings when a tank gets no heat for days.
- When the first attempt runs out of time, a limit that could be kept can still be missed. The simple plan does not look ahead: it does not heat early for a time without room on the connection, and it does not count on batteries or on panels that can be limited. It keeps batteries with an efficiency curve on the first part of that curve, and panels with production stages without production.
- A schedule that comes from the start keeps the limits, but can cost more than needed. The solver has little time left to improve it, see "A start for the solver".
- A household without any limit that may be missed gains nothing from the time that is reserved for the second attempt.
