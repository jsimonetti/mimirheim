# 4. Testing architecture

## Core requirement: `build_and_solve()` is a pure function

The solver entry point must have no I/O dependencies, and its result must depend only on its arguments:

```python
def build_and_solve(bundle: SolveBundle, config: MimirheimConfig) -> SolveResult: ...
```

`SolveBundle` carries all inputs (forecasts, device states, current time). `SolveResult` carries the full schedule and current strategy. Neither knows anything about MQTT or files. Publishing, writing files and changing the inputs are forbidden inside the solve. Logging is allowed, but must never affect the result. The clock may only be read for the solver's time budget. This makes the solver directly instantiable in tests with no infrastructure.

The MQTT layer and the test harness are both just different ways to build a `SolveBundle` and consume a `SolveResult`.

---

## Test layers

### Layer 1 — Unit tests (no I/O, no broker)

Scope: individual device constraint logic, objective builder, horizon calculation, config validation, input parsing.

- Run entirely in-process. No network, no files beyond the test itself.
- Each device is tested with a minimal horizon (T=4) by constructing the LP directly via `CBCSolverBackend` and `ModelContext`.
- Pydantic models are tested with valid and invalid dicts; `model_validate` must raise on bad input.
- MQTT IO classes are tested by injecting a **mock paho client** at construction. Assert that `client.publish()` is called with the correct topic, QoS, retain flag, and JSON payload.

```python
# Example: test that battery publish uses the right topic
def test_publish_battery_device_topic(mock_paho_client):
    publisher = MqttPublisher(client=mock_paho_client, config=config)
    publisher.publish_result(result)
    mock_paho_client.publish.assert_any_call(
        "mimir/device/battery_main/setpoint",
        payload=ANY,
        qos=1,
        retain=True,
    )
```

### Layer 2 — Solver regression tests with golden files

Scope: the solve steps of the real solve loop, without MQTT. `solve_steps` in `mimirheim/__main__.py` clips the horizon, solves, applies the gain threshold and assigns control authority. The solve loop and the scenarios both call it.

Each scenario is a directory under `tests/scenarios/<scenario_name>/`:

```
tests/scenarios/high_price_spread/
  input.json       # SolveBundle serialised to JSON
  config.yaml      # MimirheimConfig for this scenario
  golden.json      # what the schedule must achieve
```

The tests find new directories by themselves. For each scenario they check that:

1. The outcome matches `golden.json`, see "Golden file format" below.
2. The outcome still matches when CBC runs with other settings, so the golden does not depend on which of several equal schedules CBC happens to return.
3. The published schedule and its idle version obey every rule in `tests/validator`.
4. The schedule consumes the base load given in `input.json`.

**Adding a scenario:**

1. Write `config.yaml` and `input.json`. A debug dump can serve as input, see section 5. Start `config.yaml` with a line `# Protects: ` that says in one sentence what the scenario protects. Keep new inputs small and round, and write the expected costs below that line, so that a reviewer can follow them by hand. The feature must change the outcome by clearly more than the tolerance; break it in the code once to see the golden fail.
2. Run `uv run pytest tests/scenarios/ --update-golden`. It writes `golden.json`, but not for a schedule that breaks a validator rule.
3. Work out from the inputs what the costs and flags should be, and compare. The file is only a record of what the code does; this step is what makes it a test.
4. Run `uv run pytest tests/scenarios/`. If only `test_other_solver_settings_give_the_same_outcome` fails, the scenario is on an edge. Move its inputs or config away from the edge.

**Updating a golden** after an intended change in behaviour uses the same command. It leaves every golden that is still within tolerance as it is, so the diff shows only real changes and small deviations do not add up. Explain each changed value in the pull request. A reordered schedule needs no update. A failure after a change that should not affect behaviour is a fault, not a reason to update.

**Generated households** (`tests/generated/`) complement the scenarios. Each seed gives a small random household together with a plan that it can carry out, so it is valid without asking the solver. The solver must give it a schedule that obeys every rule in `tests/validator`. Two relation checks compare the optima of two related households. `households.py` explains how a household is made, and `known_faults.py` lists the faults that are accepted for now. The full tier runs a small fixed set; `uv run pytest tests/generated --seeds 1000:2000` runs others.

### Layer 3 — MQTT integration tests (in-process broker)

Scope: the full loop — MQTT message arrives → parsed → readiness state updates → solve triggered → strategy published to MQTT.

**Decision: `amqtt` (pure Python, in-process)**

`amqtt` (formerly `hbmqtt`) is a pure-Python MQTT 3.1.1 / 5.0 broker and client library. It runs inside the same Python process using `asyncio`. No Docker, no system packages, no external service. Install via `pip install amqtt`.

```python
# tests/conftest.py (shortened)
_BROKER_PORT = 11884

@pytest.fixture
async def mqtt_broker():
    broker = Broker({"listeners": {"default": {"type": "tcp", "bind": f"127.0.0.1:{_BROKER_PORT}"}}})
    await broker.start()
    yield f"mqtt://127.0.0.1:{_BROKER_PORT}"
    await broker.shutdown()
```

Integration tests publish real MQTT messages to the in-process broker and assert on messages received from it. This exercises retained message semantics, topic routing, and the readiness state machine under realistic conditions without any external dependency.

**Why not just mock paho for integration tests?**
Mocks verify call signatures, not behaviour. Retained message semantics, QoS, reconnection handling, and multi-topic subscription interactions are only testable against a real broker. The in-process broker gives that without infrastructure burden.

**Why not a containerised Mosquitto?**
Containers require Docker or Podman in the developer and CI environment. This is not a safe assumption for all contributors and makes `pytest` not runnable with a plain `pip install`. `amqtt` installs with pip and runs in-process — setup is zero.

---

## Golden file format

`input.json` is a serialised `SolveBundle` (arrays shortened to two steps):

```json
{
  "strategy": "minimize_cost",
  "solve_time_utc": "2026-03-30T00:00:00Z",
  "horizon_prices": [0.08, 0.0805],
  "horizon_export_prices": [0.04, 0.04],
  "horizon_confidence": [1.0, 1.0],
  "pv_forecast": [0.0, 0.0],
  "base_load_forecast": [0.5, 0.5],
  "battery_inputs": { "bat": { "soc_kwh": 5.0 } },
  "ev_inputs": { "ev": { "soc_kwh": 20.0, "available": true } },
  "deferrable_windows": { "washer": { "earliest": "2026-03-30T00:00:00Z", "latest": "2026-03-30T04:00:00Z" } }
}
```

`golden.json` holds the outcome, not the schedule, because different schedules can be equally good. `Outcome` in `tests/golden.py` defines it:

| Field | Compared |
|---|---|
| `strategy`, `strategy_degraded`, `solve_status`, `dispatch_suppressed` | Exactly |
| `objective_value` | Within 0.5 % |
| `naive_cost_eur`, `net_cost_eur` | Within twice 0.5 % of the objective, converted to EUR |
| `flags` | Exactly: the values that each device flag takes in any step |

The costs are recomputed from the inputs and the schedule by the validator. Rule ACC-01 checks that the reported costs equal them to 1e-6 EUR.

**Net cost** is the grid cost minus the credit for stored energy. The grid cost alone is not usable: energy can be stored or sold at almost the same objective. Within the solver gap, the grid cost of `pv_staged_negative_export_medium_battery` can be anything from 0.000 to 0.044 EUR.

**Tolerance.** CBC stops within 0.5 % of the best objective, so two correct solves can differ by that much. The objective is in EUR/h (section 8, "Units of the objective"), so 0.5 % of it times 0.25 h is the gap in EUR. The net cost can move further than the gap, because the objective also counts wear, and values stored energy before losses. The largest deviation within the gap over the seven scenarios was 1.14 times the gap. The factor 2 also leaves room for the `balanced` strategy, which by default counts costs for half. The smallest tolerance is 1e-4.

**What a golden can detect.** An error in the objective of more than 0.5 %. An error in the costs of more than 0.25 % of the objective's value, read as EUR. That is 0.2 cent in `high_price_spread` and 0.4 to 1.8 cent in the others. The objective includes the value of all stored energy, so a scenario with a full battery and few steps has a wide tolerance for its small costs. To protect a small cost term, such as wear, make a scenario in which it decides what the battery does. Smaller errors in the reported costs are found by ACC-01, and in the physics by the other validator rules.

**Flags** are the boolean fields of a setpoint, such as `zero_exchange_active`. They follow the schedule per step, so they are compared as the set of values that occur: `[false]` is never on, `[true]` always, `[false, true]` sometimes. This finds a flag that is stuck, missing, or never set. A count of steps would be stricter, but it is not stable: equally good schedules of `pv_staged_negative_export_near_full_zex` have an enforcer in two or in three of the four steps. A flag that is on in the wrong step is therefore not found by the golden. The ARB and PV rules of the validator check enforcers, load balancing, and on/off commands per step; `pv_is_curtailed` has only its unit tests for that.

`input.json` uses the flat-array `SolveBundle` format (already resampled to the 15-minute grid). The wire-format step models (`PriceStep`, `PowerForecastStep`) do not appear in golden files; they are internal to `ReadinessState`.

---

## Test directory layout

```
tests/
  conftest.py                      # --update-golden, scenario_dir and mqtt_broker fixtures
  golden.py                        # runs scenarios, defines and compares outcomes
  unit/                            # one module per unit under test
  scenarios/
    test_scenarios.py              # compares outcomes with golden.json
    test_validator.py              # checks the schedules against tests/validator
    test_coverage.py               # every device type and strategy has a scenario
    <scenario_name>/               # input.json, config.yaml, golden.json
  generated/                       # random households, see households.py and known_faults.py
  benchmarks/                      # pytest-benchmark performance scenarios
  integration/                     # amqtt in-process broker
```

Section 12 of the README lists the scenarios.

---

## CI matrix

| Test layer | Requires broker | Requires solver | Run on |
|---|---|---|---|
| Unit | No | Partly (small models) | Every pull request, through `scripts/check.py` |
| Scenario / golden | No | Yes (full MILP) | Every pull request, through `scripts/check.py` |
| Generated households | No | Yes (small models) | Every pull request, in the full tier of `scripts/check.py` |
| Integration | In-process (`amqtt`) | Yes | Every pull request, in the full tier of `scripts/check.py` |

All layers run after `uv sync --all-extras`, with no system dependencies beyond Python 3.14.
