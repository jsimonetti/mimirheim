# Readiness by presence and coverage, not by age

Status: accepted
Date: 2026-12-30 (recorded; the decision was taken earlier, in plans 03, 14, 16 and 28)

## Context

The first design refused a solve when an input was older than five minutes, or when the horizon was shorter than 96 steps. Neither matches how the inputs arrive. Day-ahead prices are published once a day and stay valid for hours. A battery at rest may not report a new state of charge for a long time. The number of known price steps varies during the day.

## Decision

- **Sensor values need to be present, not recent.** The retained message on the broker is the current state, however old it is.
- **Forecasts need to cover the future.** The solve is blocked only when the series cover less than `readiness.min_horizon_hours` from now. The horizon has a variable length.
- **A missing strategy never blocks.** It defaults to `minimize_cost`.
- **Only the trigger topic starts a solve.** Data messages update stored values.

## Rejected options

- **A time limit per topic.** It blocked valid inputs, and a value that does not change cannot be told apart from a sensor that stopped.
- **A fixed 24-hour horizon.** It fails every day until the new prices are published.

## Known limitations

- A sensor that stops reporting is not noticed. mimirheim keeps planning with its last value.
- The outdoor temperature forecast is a plain list, one value per step, without timestamps. It is therefore checked for presence only. An old retained list is read as if its first value applies to the current solve. The publisher must refresh it.
