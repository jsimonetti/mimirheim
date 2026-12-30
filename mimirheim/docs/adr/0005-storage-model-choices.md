# Storage model choices

Status: accepted
Date: 2026-12-30 (recorded; the decision was taken earlier, in plans 21-24, 38 (zero-export), 54 and 55)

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
