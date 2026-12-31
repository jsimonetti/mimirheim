# Spec: space heating and the building model

Status: binding once merged to `main` (ADR-0001). This is the pilot of rule IDs.

What a space heating heat pump (`space_heating_hps`) does in a plan: the SH rules. How a room with `building_thermal` behaves: the BTM rules, which also hold for a combined heat pump.

- **Not here:** rules that hold for every device, such as the power balance and the need for an entry with inputs; the hot water and the minimum run of a combined heat pump; topics and payloads, which are in `docs/contract/`.
- **Words:** a step is 15 minutes. "At its best" is the operating point that gives the most heat. "Decision" is a decision of the maintainer of 2026-12-30.
- **IDs** are shared with the validator in `tests/validator`. A test names the rule it protects with `@pytest.mark.rule("SH-01")`. `scripts/spec_rules.py` checks that every rule has a test. Never use an ID again for another rule.

## Rules with a source

| ID | Rule | Source |
|---|---|---|
| SH-01 | Without a building model, the heat over the horizon is at least `heat_needed_kwh`. The plan chooses when to heat, not whether to. | Decision: heat demand is a hard constraint. README, "Space heating heat pump (degree-days model)" |
| SH-02 | An on/off heat pump is off or runs at `elec_power_kw`. One with `stages` is off, or runs anywhere from its lowest stage above zero to its top stage. | README, "Space heating heat pump" |
| SH-03 | A run lasts at least `min_run_steps`, also when it starts in step 0. Only the end of the horizon cuts it short. | Decision: the end of the horizon may cut a run short. README, "Minimum run length" |
| SH-04 | Without a building model, a demand of zero keeps the heat pump off, also at negative prices. | README, "Space heating heat pump" |
| SH-05 | A demand that the heat pump cannot meet within the horizon still gives a schedule, with as much heat as possible. That is its best in every step, or less where the rest of the house needs the grid connection. | Decision: a demand out of reach must not cost the house its schedule. README, "Space heating heat pump (degree-days model)" |
| SH-06 | Such a demand logs one warning with the name of the heat pump, the heat asked for and the heat within reach. A demand within reach logs none. | Decision: log a warning |
| SH-07 | Between two stages the heat is on the straight line between the heat of those stages. The COP is not averaged. | ADR 0007 of mimirheim, "Decision and reasons" |
| SH-08 | Each kWh of electricity costs `wear_cost_eur_per_kwh` on top of its price. | Description of that field in `SpaceHeatingConfig` |
| SH-09 | The naive cost has the electricity of the plan, used from the first step at `elec_power_kw` or at the top stage. | README, on `naive_cost_eur` |
| SH-10 | The configuration has either `elec_power_kw` and `cop`, or `stages`. Anything else is rejected. | README, "Space heating heat pump" |
| SH-11 | The first stage has a power of 0, and each next stage has more power than the one before. Anything else is rejected. | Description of `HeatingStage.elec_kw` |
| SH-12 | The heat has no upper limit. With any demand above zero, the heat pump runs in every step in which that earns money. | Decision: confirmed as the code does it |
| SH-13 | A demand that the heat pump can meet, but not together with the rest of the house, counts as out of reach too. An example is a grid connection that is too small. The schedule gives as much of the heat as fits, and one warning names the heat pump, the demand and the heat that is missing. A demand that fits is met in full, whatever it costs. | Decision: a limit that cannot be kept must not cost the house its schedule |
| SH-14 | A saving below `min_dispatch_gain_eur` does not stop the heat pump, while it does stop a battery. | Decision: confirmed as the code does it |
| SH-15 | When the solver runs out of time without a schedule and without a proof that the demand cannot be met, the demand may be missed too, although it might fit. The house then still gets a schedule. The warning names the heat pump, the demand and the heat that is missing, and says that there is no proof. This is the exception to SH-13. | Decision of 2026-12-31: give a schedule when the proof takes too long |
| BTM-01 | A room that starts from `comfort_min_c` to `comfort_max_c` is in that band at the end of every step. | README, "Building thermal model (BTM)" |
| BTM-02 | A room that starts outside the band returns as fast as possible, whatever the prices: the heat pump runs at its best in a cold room and is off in a warm one. It is slower only where the rest of the house is in the way. Once back, the room stays in the band. | Decision: a state outside its range must recover. README, "Measured states outside their range" |
| BTM-03 | In a step, the room gains the heat of the heat pump and loses `heat_loss_coeff_kw_per_k` times the difference with outside at the start of the step, both divided by `thermal_capacity_kwh_per_k`. | README, "Building thermal model (BTM)" |
| BTM-04 | With a building model, `heat_needed_kwh` has no effect, whether it is zero or high. | ADR 0007 of mimirheim |
| BTM-05 | A room that starts outside the band and cannot return, or cannot stay there, does not cost the house its schedule. In frost the heat pump gives all it can, and in hot weather it stays off. | Decision: a state outside its range must recover. README, "Measured states outside their range" |
| BTM-06 | Heat that is in the room at the end of the horizon has no value. | ADR 0007 of mimirheim |
| BTM-07 | A building that would lose all its heat within one step (0.25 h x `heat_loss_coeff_kw_per_k` >= `thermal_capacity_kwh_per_k`) is rejected in the configuration. | README, "Building thermal model (BTM)" |
| BTM-08 | Only when no schedule keeps a room that starts inside the band there, it may leave the band. The number of degrees outside the band, added up over all steps, is then as small as possible, and a warning names the heat pump, the limit and the largest deviation. The heat pump never heats in a step that ends above `comfort_max_c`, also not to prepare for frost. This is the exception to BTM-01. | Decision: a limit that cannot be kept must not cost the house its schedule |
| BTM-09 | When the tank and the room of a combined heat pump are both too cold, hot water comes first. The room gets every step that the tank can spare. | Decision: confirmed as the code does it |
| BTM-10 | Without a measured indoor temperature, or with an outdoor forecast shorter than the horizon, the solve is refused with an error that names the heat pump. | Decision: confirmed as the code does it |
| BTM-11 | A comfort band whose `comfort_min_c` is not below its `comfort_max_c` is rejected. | Decision: confirmed as the code does it |
| BTM-12 | When the solver runs out of time without a schedule and without a proof that the band cannot be kept, the room may leave the band too, although a schedule that keeps it might exist, and by more than needed. The house then still gets a schedule. The warning names the heat pump, the limit and the largest deviation, and says that there is no proof. The rest of BTM-08 still holds: no heat in a step that ends above `comfort_max_c`. This is the exception to BTM-01 and BTM-08. | Decision of 2026-12-31: give a schedule when the proof takes too long |
