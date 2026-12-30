# Test layers

Status: accepted
Date: 2026-12-30 (recorded; taken over from IMPLEMENTATION_DETAILS)

## Decision

- **Unit tests need no broker.** Tests of a device build a small model with the real solver. Tests of MQTT code pass in a fake client and check topic, payload, QoS and retain.
- **Golden scenarios run the solve steps of the real solve loop** and record the outcome, not the schedule, because different schedules can be equally good. `tests/golden.py` explains the tolerances and what a golden cannot detect. `tests/scenarios/test_scenarios.py` explains how to add or update one.
- **Generated households** are valid by construction, without asking the solver. `tests/generated/households.py` explains how.
- **Integration tests use a real broker in the same process** (`amqtt`). They cover the whole path from a message to a published schedule.

All layers run on every pull request, and need nothing besides Python and `uv sync --all-extras`.

## Rejected options

- **A fake client for the integration tests.** It shows that a function was called, not what a broker does with retained messages, QoS, reconnects and several subscriptions.
- **Mosquitto in a container.** Not every contributor has Docker or Podman.
