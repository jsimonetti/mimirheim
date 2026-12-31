# Thermal device models

Status: accepted
Date: 2026-12-30 (recorded; the decision was taken earlier, in plans 25-28)
Extended: 2026-12-30, with the model details that were in IMPLEMENTATION_DETAILS; 2026-12-31, with the published mode

## Decision and reasons

**One boiler model.** An immersion heater and a hot water heat pump differ only in `cop`: 1 for a heating element, typically 2.5 to 4 for a heat pump. A minimum run time protects a compressor; a heating element does not need one.

**A combined heat pump is a device of its own.** It heats either the tank or the building, never both, and two separate devices cannot express that. It also has a COP per use, because tap water needs a higher temperature than a floor. The minimum run time applies to the compressor, so the unit may switch between the two uses during a run.

**A combined heat pump publishes its use as `mode`: `dhw`, `sh` or `off`.** The power is the same for both uses, so an automation cannot derive the use from it. The mode is a field of the setpoint and of each schedule step, not a topic of its own. An automation then never combines a new power with an old mode. It comes from the mode variables of the solver.

**A full tank may end a minimum run.** A minimum run can hold more heat than the tank. The minimum run gives way then, because a real unit stops at its setpoint too, and because the alternative was no schedule for the whole house. A combined heat pump first continues by heating the house, as long as the house can use the heat. Letting the tank go above its setpoint, and rejecting such a configuration, were rejected.

**Two models for heating a building:**

| Situation | Model |
|---|---|
| Radiators, little thermal mass | Daily heat demand (`heat_needed_kwh`) |
| Underfloor heating, high thermal mass | Building model (`building_thermal`) |
| Building properties unknown | Daily heat demand, until they are calibrated |
| Modulating heat pump, precise control | Building model |
| Old on/off heat pump | Either; the building model adds little |

The daily demand moves heating to cheap hours. Only the building model can heat in advance and then coast through expensive hours. With the building model, `heat_needed_kwh` is ignored.

**mimirheim does not fetch weather.** Home automation publishes the heat demand or the outdoor temperature. This keeps mimirheim a consumer of MQTT messages only.

**Between two stages of a heat pump, the heat is on the straight line between the heat of those stages.** The COP itself is not averaged, because a mix of two operating points delivers the mix of their heat, not of their ratios.

**Heat left in the tank has a value**, converted to the electricity needed to make it again. For a combined heat pump that uses the hot water COP. Indoor temperature has no such value: the next solve starts from the measured temperature. If the last steps of the horizon turn out to be heated too little, adding one is the first thing to try.

## Known limitations

- The building is one zone with one temperature.
- A combined heat pump supports on/off control only, not power stages.
- The setpoints of boilers and space heating heat pumps contain only the power, and no on/off value.
- The comfort range is a hard limit. A tank or room that is measured outside its range returns to it as fast as possible first. A room that starts inside and cannot be kept there leaves its band by as little as possible (ADR 0013). A tank that cannot be kept warm is too cold by as little as possible (ADR 0013, "A tank that cannot stay warm").

## The tank

```
T[t] = T[t-1] - cooling_rate * dt + heat * dt / (volume * 0.001163) * on[t]
```

0.001163 kWh warms one litre of water by one degree. Cooling is a constant rate that covers standing losses and normal use of hot water. It does not depend on the temperature of the tank or the room.

## Which temperatures a tank can reach

The heater is on or off for whole steps. At the end of a step the tank is therefore at its measured temperature, minus the cooling so far, plus a whole number of steps of heat. Only a few temperatures between `min_temp_c` and `setpoint_c` are left. The limits in the model are the lowest and the highest of those, per step. A temperature between the configured and the rounded limit cannot occur, so exactly the same schedules are allowed. When a tank may be too cold (ADR 0013), the shortfall counts from `min_temp_c` itself, and not from the rounded limit.

The solver needs this. It starts by letting the heater run at any fraction of its power. With the configured limits that plan keeps the tank just above `min_temp_c` with a little heat in every cheap step, and nothing tells the solver that a real plan needs a whole step of heat by a certain time. With many almost equal prices and 288 steps it then searched for a minute without finding any schedule. With the rounded limits it finds the best schedule for a boiler of 200 litres in about a second.

## The minimum run

**The end of the horizon may cut a run short.** That part of the plan is never executed, because a later solve plans it again. Forbidding late starts would only take choices away, and could put a demand out of reach that needs those steps.

**A full tank may end a run**, because one minimum run can hold more heat than the tank: an hour at 5 kW of heat warms 200 litres by about 21 degrees. Full means that one more step of heat would take the tank above the highest temperature it is allowed at that step. For a combined heat pump the house must have no use for the heat either: `heat_needed_kwh` has been delivered, or one more step would take the room above `comfort_max_c`. Two simpler rules were rejected:

- A full tank alone ends the run. The unit would then make short cycles in winter, when it does not have to.
- Any heat demand keeps the run going. A demand of 1 kWh would then make the unit heat the house for the rest of every hot water run.

A space heating heat pump always completes its run. A run that does not fit in a warm room has to start later.

**How it is modelled.** `short_stop[t]` lies between 0 and 1, and must be 1 when a run that is too short ends at step t:

```
on[t-1] - on[t] - on[t-k] <= short_stop[t]     for k in 2..min_run_steps, where t-k >= 0
on[t-1] - on[t]           <= short_stop[t]     for t < min_run_steps
value[t] >= least + (when_full[t] - least) * short_stop[t]     for each condition
```

`value` is the temperature of the tank, the number of steps in which the house was heated, or the room temperature that is left after one step. `least` is the lowest value it can have, so the last row asks nothing when `short_stop` is 0. It need not be a yes/no variable: the first rows make it 1 when it matters. Without conditions it is the constant 0, so that no run can end early.

**Known limitation: a run in progress is not protected.** mimirheim has no input that says that a device is running. Every solve treats step 0 as if the device was off before it. It can stop a device that has not reached its minimum, and a device that keeps running is again planned for the full minimum. Protecting it needs a new input, which changes the MQTT contract. Until then, a compressor needs its own protection against short cycles.

## The building

The building is one mass with capacity C (kWh/K) that loses L (kW/K) to outside:

```
T[t] = T[t-1] + dt / C * (heat[t] - L * (T[t-1] - T_out[t]))
     = a * T[t-1] + dt / C * heat[t] + (1 - a) * T_out[t]          with a = 1 - dt * L / C
```

All factors are known before the solve, so the model stays linear. It costs one variable and one constraint per step.

The outdoor forecast already has one value per step and is not resampled. When it is shorter than the horizon, the solve stops with an error that names the device.
