# Storage model choices

Status: accepted
Date: 2026-12-30 (recorded; the decision was taken earlier, in plans 21-24, 38 (zero-export), 54 and 55)
Extended: 2026-12-30, with the model details that were in IMPLEMENTATION_DETAILS

## Decision and reasons

**The preferred minimum charge is a cost, not a limit.** Below `optimal_lower_soc_kwh` each missing kWh costs money per hour. Users want a reserve for unexpected demand, but not at any price. `min_soc_kwh` remains the hard limit. Batteries and hybrid inverters have this setting; EV chargers do not, because no one has needed it.

**Power is reduced linearly near full and near empty.** Real inverters do this, and the straight line costs one constraint per step without a yes/no variable. Outside the reduced zone the line lies above the normal maximum and has no effect.

**There are two efficiency models.** Stacked segments suit a rough split into low and high power. A curve (`charge_efficiency_curve`, SOS2) suits measured efficiencies at several power levels, and interpolates between neighbouring points. A battery uses the same model in both directions, and the configuration rejects a mix (decided on 2026-12-30). EV chargers have segments only.

**Minimum power is a config field.** `min_charge_kw` and `min_discharge_kw` mean: off, or at least this much. An EV charger cannot go below 6 A per phase (IEC 61851), which is 1.38 kW on one phase and 4.14 kW on three. mimirheim cannot detect the number of phases. Using the first efficiency segment as the minimum was rejected, because segments can be very small.

**A hybrid inverter is a device of its own**, not a battery plus a PV array. Panels and battery share a DC bus, so solar energy reaches the battery without conversion to AC, and the unit takes one command. Use it for units such as the Huawei SUN2000, Sungrow SH, Fronius Gen24 and GoodWe ET/BT. Use a separate battery and PV array when each has its own inverter on the AC side.

**Wear of a hybrid inverter counts only what enters and leaves its battery**, on the DC side (decided by the maintainer on 2026-12-30). It was first counted on AC power, to make the same wear cost mean the same as for a battery. That also charged wear on panel power that never passes through the battery, so the inverter threw solar energy away when the export price was below the wear cost. It also made storing solar energy as cheap as using it at once. The difference that remains with a battery is the loss of the inverter, because the wear of a battery is counted on its AC side. The power limits and power reduction of a hybrid inverter apply on the DC side as well, where the hardware has them.

**Stored energy at the end of the horizon is read from the solved state of charge**, not by adding up AC power. For a hybrid inverter AC power mixes solar and battery energy, and losses make the sum wrong for any device.

## Left out on purpose

- PV control outputs for a hybrid inverter (power limit, on/off, zero export, stages). The solver can already curtail its panels internally. A command to the unit needs confirmed hardware support, and then its own design.
- An efficiency curve for the battery in a hybrid inverter. A single figure is enough for most hardware, and a curve would change the DC balance.

## Efficiency segments

Each direction has a list of segments, each with a power (`power_max_kw`) and an efficiency for that direction only. The round trip is the product of both. The total power is the sum over the segments, and there is no separate maximum: the sum of all `power_max_kw` values is the limit, also when that limit comes from the wiring. One segment is a power limit with one efficiency.

```
stored = sum of efficiency_i * charge_i * dt
drawn  = sum of discharge_i / efficiency_i * dt
soc[t] = soc[t-1] + stored - drawn
```

**Known limitation: the solver chooses which segment to fill.** No yes/no variable enforces an order, so the plan normally uses the most efficient segment first, and the least efficient one when wasting energy pays. A device that is least efficient at low power is therefore planned with too little loss at low power. Use `charge_efficiency_curve` where that matters. Two or three segments per direction are enough for most hardware.

## Reduced power near full and near empty

The charge limit is a straight line through two points: `max_charge_kw` at `reduce_charge_above_soc_kwh`, and `reduce_charge_min_kw` at `capacity_kwh`. The discharge limit is its mirror image, between `reduce_discharge_below_soc_kwh` and `min_soc_kwh`. The device, the departure target and the choice of enforcer use the same line from one module.

**Known limitation: the line is read at the start of the step.** That is what an inverter sees when it sets its power. The plan then keeps that power for 15 minutes, although the limit falls as the battery fills. A steep taper is planned too fast: the last part of a charge came out about a third too short for the Nissan Leaf sessions that led to this feature. Fit the settings with that in mind. The charge at the end of the step was not used, because it makes the power depend on its own result, which no inverter does.

The line ends at `capacity_kwh`. For a car, set that to the charge at which charging really stops, not to the nominal size of the battery.

## Minimum power of an EV charger near full

With a taper, the limit drops below `min_charge_kw` near the top. A real car goes on charging there, while the charger stays at its minimum current. Holding the plan to the minimum would leave no schedule. A yes/no variable per step therefore lifts the minimum from the charge at which the line crosses `min_charge_kw`. Below that charge the minimum holds, because lifting it everywhere would allow powers that no charger can deliver. The variable exists only when both settings are used and the line really goes below the minimum.

The plan holds what the car draws. The published setpoint is what is offered to the charger, so it is never below `min_charge_kw` during a charge.

## The departure target of a car

The target is a hard minimum for the charge at the last step before departure. A target that the charger cannot reach would leave the whole house without a schedule, so it is lowered first to the highest charge that the charger can reach.

With `min_charge_kw`, that is not always what charging at full power gives. Each step stores at least the minimum, and a step that would go past `capacity_kwh` cannot be made, so the last bit can be out of reach. Example: at exactly 8 kW, without losses, a car at 15 kWh reaches 17 and 19 kWh, but not its capacity of 20 kWh. The calculation therefore counts charging steps. A number of steps is possible when they fit below the capacity with each at its minimum. Each can then also be larger, so the highest charge after that number of steps is that of full power, up to the capacity. Where the taper lifts the minimum, a step of any size fits.

**Discharging first is not counted** (decided by the maintainer on 2026-12-30). A car with V2H could make room for one more step that way. That needs a load or export that takes the energy, and other cars must allow the direction. Where they do not, a target that counts on it cannot be met. Such a car may instead leave short, by at most one step at minimum power.

**Only the charger is considered here.** When the grid connection is too small for the target, the solve finds out, and the car leaves with as much as fits. See ADR 0013, "A limit that cannot be kept".

## A car that is not plugged in

All its power is fixed at zero. Without that rule the solver could plan a charge for a car that is not there, and a charger that trusts its setpoint could go into fault. The state of charge is left out of the model altogether: it means nothing while the car is away. The schedule therefore gives it as null (decided by the maintainer on 2026-12-31). Before, it was the lowest value that the solver may use, usually 0, which looked like an empty car.

## The DC bus of a hybrid inverter

At every step, what enters the DC bus equals what leaves it:

```
pv + battery_discharge + ac_to_dc * efficiency = battery_charge + dc_to_ac / efficiency
```

The inverter stage has a yes/no variable of its own for its direction, next to the one of the battery. One stage cannot convert both ways at once, but the two directions are independent: the battery can charge from the panels while the inverter is idle, delivers to the house, or draws from the grid.
