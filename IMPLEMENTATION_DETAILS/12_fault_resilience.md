# 12. Fault resilience

## Infeasible solve

If `build_and_solve()` returns `solve_status: "infeasible"`, mimirheim must **not** publish a new schedule. The previous retained topics remain on the broker unchanged, so downstream consumers continue operating on the last good schedule. The failure is reported on the `last_solve` status topic and logged at ERROR with the time the bundle was triggered. Debug dump files are named after the same time, so the operator can find the matching dump.

Infeasibility usually means a config error (such as an import limit too low to cover the static load) or a demand that cannot be met (such as a comfort band that the heat pump cannot hold) rather than a transient condition. It should not be silently retried. A measured state outside its range, and a heat demand that is out of reach, do not make a solve infeasible: see section 8, "Recovery from outside a range".

## Solver exception

Any exception raised inside `build_and_solve()` is caught in the main thread's solve loop, logged at ERROR with a full traceback, and the loop continues waiting for the next bundle. The retained MQTT schedule is not touched. The process does not exit.

## Stale inputs

Sensor inputs (battery SOC, EV state) use a presence-only readiness model. mimirheim checks only that a value has been received at least once since startup; there is no configurable staleness window. The most recently retained message on the broker is the authoritative current value.

Retain is required on all sensor topics. This ensures mimirheim receives the last known value immediately on (re)connect and is never blocked waiting for the next state change after a restart.

## MQTT disconnection

paho's `loop_start()` reconnects automatically with exponential backoff. Retained topics on the broker are preserved across disconnections — downstream consumers see no interruption. On reconnect, paho's `on_connect` callback calls `publisher.republish_last_result()`, which republishes the latest schedule if there is one. This ensures the retained topics are current even if the broker restarted and lost its retained state.

## Config load failure

Startup validates the `mqtt` section first, then the rest of the config:

- **Invalid `mqtt` section:** the process exits with code 1 and a clear error message. Without broker settings mimirheim cannot be reached, so there is nothing to recover to.
- **Anything else** (the rest of the config is invalid, or the file is missing or cannot be parsed): mimirheim enters the awaiting-configuration state. It connects to the broker, publishes the validation errors, and serves only the config service, so that the config editor can repair the file. It does not solve and publishes no schedule. It leaves this state only by a restart.

Awaiting configuration is intended behaviour. It is not a partial startup: a misconfigured mimirheim never plans with a fallback config. See ADR-0009 and ADR-0011 in `mimirheim_shared/docs/adr/`.

## `mimir/status/last_solve` topic

After every solve attempt, successful or not, the main thread publishes a **retained** status message to `mimir/status/last_solve` (configurable). This is published even when the schedule is not updated (infeasible, exception). The MQTT client also publishes an error status when a trigger arrives while required inputs are missing.

The status is published after any schedule publish and before the debug dump and the reporting step. Each of these three steps (status, debug dump, reporting) catches and logs its own failure, so that a broker problem or a full disk affects neither the other steps nor the next solve.

The `detail` field on error payloads must be informative enough for an operator to act without reading logs, but must not include raw exception tracebacks (those go to the log only). A one-sentence diagnosis is sufficient.
