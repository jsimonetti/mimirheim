# 12. Fault resilience

## Infeasible solve

If `build_and_solve()` returns `solve_status: "infeasible"`, mimirheim must **not** publish a new schedule. The previous retained topics remain on the broker unchanged, so downstream consumers continue operating on the last good schedule. The failure is reported on the `last_solve` status topic and logged at ERROR with the time the bundle was triggered. Debug dump files are named after the same time, so the operator can find the matching dump.

Infeasibility usually means a config error (such as an import limit too low to cover the static load) or a demand that cannot be met (such as a comfort band that the heat pump cannot hold) rather than a transient condition. It should not be silently retried. A measured state outside its range, and a heat demand that is out of reach, do not make a solve infeasible: see section 8, "Recovery from outside a range".

## Solver exception

Any exception raised inside `build_and_solve()` is caught in the main thread's solve loop, logged at ERROR with a full traceback, and the loop continues waiting for the next bundle. The retained MQTT schedule is not touched. The process does not exit. The only solve that ends the process is one that hangs, see below.

## Solve that hangs

CBC can ignore its time limit. In one generated household, a solve with a limit of 23.6 s was still running after 20 minutes, in a search for cuts that never looks at the clock. Nothing in the process can stop it, so the solve loop has a watchdog (`_solve_watchdog` in `mimirheim/__main__.py`). When a solve cycle takes far too long, the watchdog ends the process with exit code 70, and whatever supervises the process starts it again.

- **A thread can do this.** python-mip releases Python's interpreter lock while CBC works. With the saved model of that household, another thread kept running normally, with one thread for CBC and with all cores.
- **It ends the process with `os._exit`.** A normal exit, a signal handler and an exception all need the main thread, which is stuck in CBC. For the same reason mimirheim does not react to SIGTERM during a hang.
- **How long is too long.** Twice `solver.time_limit_seconds` plus 5 minutes: about 7 minutes by default. The limit covers the whole cycle, but not the time to build the model, and each run of CBC can wait 10 seconds for nothing (section 2, "CBC tuning parameters"). A cycle has at most 8 runs: two for each of the recovery, the full-charge probe and the two phases of `minimize_consumption`. A restart during a healthy solve is worse than one that comes some minutes late, so the margin is wide. It is not configurable.
- **What is reported.** An ERROR in the log, an error status on the `last_solve` topic, the battery care state (a full charge seen during the hang is only in memory), and `offline` on the availability topic. The watchdog waits until the broker has confirmed the last message. All of this gets at most 10 seconds, after which the process ends anyway. The retained schedule is not touched.
- **After the restart.** The error status stays until the next solve. The retained inputs come back, but a restart does not start a solve: only a trigger does, and triggers are not retained. If the next solve hangs too, the process ends again after the same time. So there is at most one restart in 7 minutes, and no limit on restarts is needed. Meanwhile time has passed and the inputs have changed, so the next model is a different one.

A crash inside CBC also ends the process, without a log line of mimirheim. The broker then publishes `offline` by itself. See `container/README.md` for what restarts mimirheim.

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

After every solve attempt, successful or not, the main thread publishes a **retained** status message to `mimir/status/last_solve` (configurable). This is published even when the schedule is not updated (infeasible, exception). The MQTT client also publishes an error status when a trigger arrives while required inputs are missing, and the watchdog does so when a solve hangs.

The status is published after any schedule publish and before the debug dump and the reporting step. Each of these three steps (status, debug dump, reporting) catches and logs its own failure, so that a broker problem or a full disk affects neither the other steps nor the next solve.

The `detail` field on error payloads must be informative enough for an operator to act without reading logs, but must not include raw exception tracebacks (those go to the log only). A one-sentence diagnosis is sufficient.
