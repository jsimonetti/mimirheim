# Thermal device models

Status: accepted
Date: 2026-12-30 (recorded; the decision was taken earlier, in plans 25-28)

## Decision and reasons

**One boiler model.** An immersion heater and a hot water heat pump differ only in `cop`: 1 for a heating element, typically 2.5 to 4 for a heat pump. A minimum run time protects a compressor; a heating element does not need one.

**A combined heat pump is a device of its own.** It heats either the tank or the building, never both, and two separate devices cannot express that. It also has a COP per use, because tap water needs a higher temperature than a floor. The minimum run time applies to the compressor, so the unit may switch between the two uses during a run.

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

**Heat left in the tank has a value**, converted to the electricity needed to make it again. For a combined heat pump that uses the hot water COP. Indoor temperature has no such value: the next solve starts from the measured temperature. If the last steps of the horizon turn out to be heated too little, adding one is the first thing to try.

## Known limitations

- The building is one zone with one temperature.
- A combined heat pump supports on/off control only, not power stages.
- The setpoint topics of boilers and heat pumps contain only the power. An automation cannot see from them whether a combined heat pump should heat water or the building.
- The comfort range is a hard limit. A tank or room that is measured outside its range returns to it as fast as possible first. A room that starts inside and cannot be kept there still leaves the house without a schedule.
