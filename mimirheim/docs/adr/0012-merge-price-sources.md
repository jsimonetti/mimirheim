# Several price sources, the most certain one wins per step

Status: accepted
Date: 2026-12-30 (recorded; the decision was taken earlier, in plan 69)

## Context

mimirheim read prices from one topic. Two price helpers would overwrite each other. A predicted price for the days after tomorrow could not be added without the risk that it replaces a real one.

## Decision

- **`inputs.prices` is a list of topics.** For each step the source with the highest confidence supplies the prices. With equal confidence the topic that is first in the list wins.
- **A source only counts within its own data.** After its last timestamp it no longer takes part. Otherwise a source with confidence 1.0 and 24 hours of prices would hold its last price forever, and a longer prediction would never be used.
- **Before the first price of all sources, the earliest price is used.** This is the behaviour that a single source already had.
- **The longest source sets the price horizon.** PV and load forecasts still need to be complete, and the shortest of them limits the plan.
- **A price source that never published does not block the solve**, as long as the others cover enough hours.
- **The same topic twice is an error.** Its priority would be unclear.
- **mimirheim takes over the confidence of the chosen source.** It does not mix or lower it. A helper that makes predictions sets a falling confidence itself.
- **The confidence has no other use.** The plan counts every price as published, see ADR 0003, "Uncertain prices".

## Rejected options

- **The shortest source limits the horizon**, as for PV and load. The longer source would then add nothing.
- **A separate function for a single source.** It would be the same calculation twice.
