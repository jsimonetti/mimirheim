# One control mode per PV array

Status: accepted
Date: 2026-12-30 (recorded; the decision was taken earlier, in plans 18, 30 and 39)

## Context

Inverters differ in what they accept: nothing, a power limit in kW, an on/off command, or a fixed list of power levels.

## Decision

An array has exactly one mode: fixed, continuous (`power_limit`), on/off (`on_off`) or staged (`production_stages`). The schema rejects combinations. `zero_export` is separate and can be combined with any mode.

For staged arrays:

- **The published value is the chosen stage**, not the expected output. The automation writes it to the inverter register as it is. The output is the lower of the stage and the forecast.
- **The list starts at 0 and increases.** `max_power_kw` is at least the highest stage.
- **One stage is chosen with yes/no variables that add up to one.** The effective output per stage is known before the solve, so the model stays linear.
- **When stages are equally good, the highest wins**, so that a cloudy forecast does not switch the inverter down without a reason.

For on/off arrays a very small cost on switching off has the same purpose.

## Rejected options

- **`power_limit` together with `on_off`.** The first version allowed it. No inverter has both registers: a limit of 0 already means off. It cost an extra yes/no variable per step for nothing.
- **Conversion losses per stage.** The forecast is AC output, so these losses are already in it.
