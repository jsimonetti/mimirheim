# Spec: deferrable loads

Status: binding once merged to `main` (ADR-0001).

What an appliance (`deferrable_loads`) does in a plan, also when it does not fit on the grid connection.

- **Not here:** rules that hold for every device, such as the power balance; topics and payloads, which are in `docs/contract/`; the naive cost.
- **Words:** a step is 15 minutes. A run is one pass through `power_profile`. The connection is the lower of `grid.import_limit_kw` and `constraints.max_import_kw`, and the same for export. An appliance fits if some schedule for the whole house has room for its run, without more power above the limits of the connection than the house needs without it.
- **IDs** are shared with the validator in `tests/validator`. A test names the rule it protects with `@pytest.mark.rule("DL-01")`. "Decision" is a decision of the maintainer of 2026-12-31. "Proposal" is a choice made while building ticket 77, which the maintainer decides on by merging this spec.

| ID | Rule | Source |
|---|---|---|
| DL-01 | An appliance with a window makes one complete, unbroken run with the power of its profile. It makes none when it has no window, or when the window has no room for a run within the horizon. | README, "Deferrable load" |
| DL-02 | The run lies inside the window whenever it fits there, whatever it costs. | Decision: an appliance that fits in its window runs in its window |
| DL-03 | An appliance that does not fit in its window starts after it, as soon as it fits, whatever the prices are. A warning names the appliance, the end of the window and the delay. With several appliances, the total delay is as small as possible. | Decision: an appliance that does not fit must not cost the house its schedule |
| DL-04 | An appliance is left out only if it does not fit after its window either, within the horizon. As few appliances as possible are left out, also when the others then start later. A warning names the appliance, the schedule has no recommended start for it, and an earlier one is cleared from its topic. | Decision, as for DL-03. Decision: the topic is cleared with an empty message. Proposal: the number of appliances counts, not their energy |
| DL-05 | Every other limit that may be missed gives way before the window of an appliance: the comfort band, the lowest temperature of a tank, the heat demand and the departure target. | Proposal. ADR 0013 of mimirheim, "An appliance that does not fit" |
| DL-06 | An appliance that is running, or whose start is published for a later time, follows that start. It is never moved or left out, also when it does not fit. Its recommended start is not cleared. | README, "Deferrable start time" and "Deferrable recommended start" |
| DL-07 | An appliance that has not started never adds to the power above a limit of the connection. Such an excess exists only when loads, panels that cannot be limited and appliances with a published start need more than the limit, and nothing in the house can make up for it. It is then as small as possible, and a warning names those devices with their power, the limit, the time and the excess. | Decision of 2026-12-31: a house with such an excess gets a schedule (ticket 116). It replaces the decision that there is none |
| DL-08 | When the solver runs out of time without a schedule and without a proof that the run does not fit, the appliance may start after its window or be left out too, although it might fit, and it may start later than needed. The house then still gets a schedule. The warning names the appliance, and says that there is no proof. This is the exception to DL-02, DL-03 and DL-04. | Decision of 2026-12-31: give a schedule when the proof takes too long |
| DL-09 | The recommended start of an appliance is the start of its run in the schedule. Without a run there is none. DL-06 covers an appliance that is running or has a published start. | README, "Deferrable recommended start" |
