# Helpers report every run on their own topic

Status: accepted
Date: 2026-12-30 (recorded; the decision was taken earlier, in plan 46)

## Context

A helper fetches data and publishes it when a trigger message arrives. It said nothing about its own runs. Without reading log files nobody could see when it last succeeded, how long it took, or how much data it produced.

## Decision

- **The daemon base class measures and publishes.** It wraps every run, so a helper cannot forget it. The helper only adds the horizon in hours, if it knows it.
- **The topic does not depend on Home Assistant.** `stats_topic` is a field of its own, because any MQTT client can use the figures. Without it nothing is published.
- **Failure is stated, not derived.** When a run raises an exception, the base class publishes `success: false`. An empty horizon does not mean failure: some helpers do not track it.
- **A run returns a `CycleResult`.** It also carries the time until which triggers are ignored after a rate limit.

## Rejected options

- **Keeping the old return type (a time or nothing) next to the new one.** All helpers are in this repository. A compatibility layer would keep two interfaces alive for no user.

## Known limitations

- `success: true` means that the run raised no exception. Several helpers catch a failed fetch themselves, log it and return. That run counts as successful.
- `exit_code` and `exit_message` are in the payload for later use and are always null.
