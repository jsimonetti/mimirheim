# Spec: combined heat pump

Status: binding once merged to `main` (ADR-0001).

What a combined heat pump (`combi_heat_pumps`) does in a plan: hot water, the heat demand of the house, and the two beside each other.

- **Not here:** the room with `building_thermal`, which is in `space-heating.md` (the BTM rules); rules that hold for every device; the naive cost and the value of a warm tank; topics and payloads, which are in `docs/contract/`.
- **Words:** a step is 15 minutes. The tank is warm when it ends a step at `min_temp_c` or above.
- **IDs** are shared with the validator in `tests/validator`. A test names the rule it protects with `@pytest.mark.rule("CHP-01")`.

| ID | Rule | Source |
|---|---|---|
| CHP-01 | In each step the heat pump is off, or runs at `elec_power_kw` for one use: hot water or the house. | README, "Combi heat pump" |
| CHP-02 | A tank that starts from `min_temp_c` to `setpoint_c` is in that range at the end of every step. Without a building model, the heat for the house over the horizon is at least `heat_needed_kwh`, and a demand of zero means no heat for the house, also at negative prices. What happens when a limit cannot be kept, or a tank starts outside its range, is in the README and in ADR 0013 of mimirheim. | README, "Combi heat pump", "Space heating heat pump (degree-days model)", "Measured states outside their range" and "Limits that cannot be kept" |
| CHP-03 | A run lasts at least `min_run_steps`, whatever the use is in each step. Only the end of the horizon cuts it short, or a full tank while the house has no use for heat either. | README, "Minimum run length" |
| CHP-04 | The published `mode` is `dhw`, `sh` or `off`, as the heat pump is used in that step. | README, "Combi heat pump mode" |
| CHP-05 | Hot water comes before the heat demand. When the tank can stay warm, the demand gets at most the steps that the tank can spare until the end of the horizon. A tank that cools faster than it is heated needs its heat before it is too cold, so it can take every step while it is still warm. A demand above that is out of reach: the house gets all the steps that the tank can spare, or fewer where the rest of the house is in the way. One warning names the heat pump, the demand and the heat within reach. | README, "Space heating heat pump (degree-days model)". ADR 0013 of mimirheim, "Decision". The warning: as SH-06 |
