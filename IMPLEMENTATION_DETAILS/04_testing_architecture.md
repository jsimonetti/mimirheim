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

Scope: `build_and_solve()` end-to-end, no MQTT involved.

Each scenario is a directory under `tests/scenarios/<scenario_name>/`:

```
tests/scenarios/high_price_spread/
  input.json       # SolveBundle serialised to JSON
  config.yaml      # MimirheimConfig for this scenario
  golden.json      # expected SolveResult serialised to JSON
```

The test runner:
1. Loads `input.json` → `SolveBundle`
2. Loads `config.yaml` → `MimirheimConfig`
3. Calls `build_and_solve(bundle, config)` → `SolveResult`
4. Compares result to `golden.json` field-by-field with tolerance on floats (`pytest.approx`)

**Updating golden files** is an explicit workflow, not automatic:

```bash
uv run pytest tests/scenarios/ --update-golden
```

This flag causes the test to overwrite `golden.json` with the current output instead of asserting against it. The diff is then reviewed in code review like any other change. Golden files are committed to the repository.

**Compared fields and float tolerance**: `strategy`, `solve_status`, step indices, device names and device types are compared exactly. Grid import, grid export, device `kw` and device `soc_kwh` are compared with `abs=1e-4` (0.1 W), as is the objective value. The three cost figures (`naive_cost_eur`, `optimised_cost_eur`, `soc_credit_eur`) are compared with `abs=1e-6`. Other fields, such as the control flags and `solve_time_utc`, are not compared.

A second test per scenario checks that the schedule consumes the base load given in `input.json`.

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

`golden.json` is `SolveResult.model_dump_json(indent=2)`: the full schedule plus the solve metadata. See section 7 for the fields.

`input.json` uses the flat-array `SolveBundle` format (already resampled to the 15-minute grid). The wire-format step models (`PriceStep`, `PowerForecastStep`) do not appear in golden files; they are internal to `ReadinessState`.

---

## Test directory layout

```
tests/
  conftest.py                      # --update-golden, scenario_dir and mqtt_broker fixtures
  unit/                            # one module per unit under test
  scenarios/
    test_scenarios.py
    <scenario_name>/               # input.json, config.yaml, golden.json
  generated/                       # random households, see households.py and known_faults.py
  benchmarks/                      # pytest-benchmark performance scenarios
  integration/                     # amqtt in-process broker
```

The scenarios are `ev_not_plugged`, `flat_price`, `high_price_spread`, `pv_staged_negative_export_medium_battery`, `pv_staged_negative_export_near_full_battery`, `pv_staged_negative_export_near_full_zex` and `pv_staged_positive_export`.

---

## CI matrix

| Test layer | Requires broker | Requires solver | Run on |
|---|---|---|---|
| Unit | No | Partly (small models) | Every pull request, through `scripts/check.py` |
| Scenario / golden | No | Yes (full MILP) | Every pull request, through `scripts/check.py` |
| Generated households | No | Yes (small models) | Every pull request, in the full tier of `scripts/check.py` |
| Integration | In-process (`amqtt`) | Yes | Every pull request, in the full tier of `scripts/check.py` |

All layers run after `uv sync --all-extras`, with no system dependencies beyond Python 3.14.
