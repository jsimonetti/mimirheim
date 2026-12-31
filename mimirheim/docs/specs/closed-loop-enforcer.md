# Spec: the closed-loop enforcer

Status: binding once merged to `main` (ADR-0001).

Which device holds the grid exchange at zero by itself in a step (`zero_exchange_active`), and when a car charger balances the load (`loadbalance_active`). Both are decided after the solve, per step. The rules were in section 9 of the former IMPLEMENTATION_DETAILS. ADR 0008 of mimirheim has the reasons.

- **Not here:** the planned power, which this choice never changes; topics and payloads, which are in `docs/contract/`.
- **Words:** a step is 15 minutes. "Room to take up" is how much more power a device can take from the house: by charging more, discharging less or, for panels, producing less. "Room to supply" is the opposite. "The margin" is `headroom_margin_kw`. "The exchange" is the larger of the planned import and export of the step.
- **IDs** are shared with the validator in `tests/validator`, which checks ARB-01 and ARB-02 on every schedule. See the spec of space heating for how IDs work.

## The role

| ID | Rule | Source |
|---|---|---|
| ARB-01 | At most one device enforces in a step. It has the capability (`zero_exchange`, or `zero_export` for panels), and the planned import and export are both at most `exchange_epsilon_kw`. | ADR 0008, "Decision" |
| ARB-02 | A car charger does not balance the load while a battery or the charger itself enforces. | ADR 0008, "Decision" |
| ARB-03 | In every other step, a charger with `loadbalance` balances the load as long as a car is plugged in, also while panels or a hybrid inverter enforce. Without a car it never does. | ADR 0008, "Decision" and "Known limitations" |
| ARB-04 | Of the devices that may enforce, the one with the highest charge efficiency at the exchange wins. Panels count as 0. Ties go to the most room to take up, then the lowest wear cost, then the type (battery, then car and hybrid inverter, then panels), then the name that is last in the alphabet. | ADR 0008, "Decision" |
| ARB-05 | Differences that rounding in the solver can cause do not decide: 0.1 W, 0.1 Wh, or 0.01 percentage point of efficiency. Two devices within that distance are equal, whatever other devices there are and in whatever order. A value that lies on a limit within that distance counts as on the limit. | ADR 0008, "Why the rules are as they are" |

## Who may enforce

| ID | Rule | Source |
|---|---|---|
| ARB-06 | A device has at least the margin as room to take up. | Description of `headroom_margin_kw` in `ControlConfig` |
| ARB-07 | A car charger has a car plugged in. | ADR 0008, "Decision": the enforcer can regulate |
| ARB-08 | A battery has at least the margin as room to take up and as room to supply, and both are above zero. Its limits for reduced power near full and near empty count. | ADR 0008, "Why the rules are as they are" |
| ARB-09 | A battery that is near full at the start or the end of the step can take up power only by discharging less. Near empty, it can supply only by charging less. Near is what the margin takes in one step, and at least 0.1 % of the capacity. | ADR 0008, "Why the rules are as they are" |
| ARB-10 | Planned battery power of at most 0.05 kW counts as zero. | ADR 0008, "Why the rules are as they are" |
| ARB-11 | For a battery with `soc_ratchet`, empty is the raised minimum, or the measured charge when that is lower. It is never below `min_soc_kwh`. | ADR 0008, "Why the rules are as they are" |
| ARB-12 | A battery does not enforce during the hold of a periodic full charge, from the step of the target up to and including the last step of the hold. A target of 0 is not a hold. | ADR 0008, "Why the rules are as they are" |
| ARB-13 | A hybrid inverter whose battery is near full or near empty at the start or the end of the step does not enforce, whatever its power is. | ADR 0008, "Why the rules are as they are" |
| ARB-14 | In a schedule without a state of charge per step, the charge of a battery follows from its planned power, and that of a hybrid inverter stays as measured. | ADR 0008, "Why the rules are as they are" |

## Keeping the role

| ID | Rule | Source |
|---|---|---|
| ARB-15 | Another device takes over only when its efficiency is more than `switch_delta` higher, both at the exchange of that step. | Description of `switch_delta` in `ControlConfig` |
| ARB-16 | An enforcer keeps the role for at least `min_enforcer_dwell_steps` steps in a row, also when a better device comes. A step with a planned exchange ends the role. | ADR 0008, "Decision" |
| ARB-17 | An enforcer that may no longer enforce loses the role in that step, whatever `switch_delta` and `min_enforcer_dwell_steps` are. | Description of `min_enforcer_dwell_steps` in `ControlConfig` |
