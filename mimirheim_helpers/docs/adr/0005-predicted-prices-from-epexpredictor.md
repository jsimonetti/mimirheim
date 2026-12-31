# Predicted prices from EpexPredictor

Status: accepted
Date: 2026-12-30 (recorded; the decision was taken earlier, in plan 70)

## Context

Day-ahead prices reach at most until the end of tomorrow. EpexPredictor publishes a prediction for about a week. It gives no guarantee about availability or correctness. Its answer states until when the prices are real auction results (`knownUntil`).

mimirheim can combine several price topics (core ADR-0012), so predicted prices can extend the plan without replacing real ones.

## Decision

- **Confidence falls with the distance from the moment of fetching.** The steps and values are those of the Open-Meteo PV helper: 0.90, 0.75, 0.55 and 0.35, changing after 6, 24 and 48 hours. mimirheim uses the confidence only to choose between price sources, and calculates with the predicted price itself (core ADR-0003, "Uncertain prices"). So these values matter only beside another source, and for the report, which marks a price below 1.0 as a forecast.
- **The user can give the real part a fixed confidence.** `known_until_confidence` applies to every step up to and including `knownUntil`. It is off by default.
- **Surcharges and taxes are only in the formulas.** The interface can add them too. Using both would hide where a price comes from, so the helper always asks for zero.
- **The default horizon is 72 hours**, not the full week. Predictions for later days are less accurate.
- **The address can be changed**, because the project can be hosted by the user.
- **The full `/prices` answer is used.** `/prices_short` leaves out `knownUntil`.

## Rejected options

- **Letting confidence fall only after `knownUntil`.** It is more exact, but differs from the PV helper and depends on a field of this one source. The setting above covers the case.

## Known limitations

- By default, real prices from this source get a lower confidence than the same prices from Nordpool. So Nordpool supplies them when both are configured, and the report marks them as a forecast when it is not.
- All price helpers publish to the same topic by default. Whoever runs two must give one of them another `output_topic`, or they overwrite each other.
