![image](https://github.com/user-attachments/assets/e994f8bf-316b-49d1-a754-0834062c8a97)



# Mimirheim — Home Energy Optimiser

**mimirheim** is an open-source Python service that computes an optimal energy dispatch schedule for a residential home. Given forecasts of electricity prices, PV generation, and household load, it determines the best schedule for every controllable device — battery, EV, deferrable loads — over a rolling planning horizon. The horizon is as long as the available forecasts, up to 72 hours by default.

mimirheim is a **pure strategist**. It never controls hardware. It reads all inputs from MQTT and publishes its schedule back to MQTT. Home Assistant, Node-RED, or any other automation platform is responsible for executing that schedule on actual devices.

**New here?** See the [Quick Start guide](https://github.com/jsimonetti/mimirheim/wiki/Quick-Start) for a step-by-step setup walkthrough.

---

## Contents

1. [Core Principle](#1-core-principle)
2. [Mathematical Model](#2-mathematical-model)
3. [Devices](#3-devices)
4. [Objectives and Strategy](#4-objectives-and-strategy)
5. [Confidence Model](#5-confidence-model)
6. [Input Schema](#6-input-schema)
7. [Output Schema](#7-output-schema)
8. [Running mimirheim](#8-running-mimirheim)
9. [Configuration](#9-configuration)
10. [Readiness and Staleness](#10-readiness-and-staleness)
11. [Home Assistant Integration](#11-home-assistant-integration)
12. [Testing](#12-testing)

---

## 1. Core Principle

```
[HA / Node-RED / scripts]
  │
  ├── publishes:  {prefix}/input/prices          (retained)
  ├── publishes:  {topic_forecast} for each PV   (retained)
  ├── publishes:  {topic_forecast} for each load (retained)
  ├── publishes:  {soc.topic} for each battery   (retained)
  └── publishes:  {prefix}/input/trigger         (not retained; fires each solve cycle)
                        │
                   MQTT broker
                        │
              ┌─────────────────┐
              │   mimirheim service   │
              │                 │
              │  validate       │
              │  → solve MILP   │
              │  → publish      │
              └─────────────────┘
                        │
                   MQTT broker
                        │
  [HA reads schedule, runs automations, controls battery / EV charger / etc.]
```

**mimirheim has no knowledge of any device API, vendor protocol, or home automation platform.** It only speaks MQTT.

### Separation of concerns

| Layer | Owner | Responsibility |
|---|---|---|
| Data provision | HA / Node-RED / scripts | Fetch prices, PV forecasts, device state; publish to MQTT |
| Optimisation | **mimirheim** | Compute optimal schedule; publish to MQTT |
| Execution | HA / Node-RED / scripts | Read schedule from MQTT; control physical devices |

These layers are fully independent. mimirheim can be tested, replaced, or upgraded without touching HA.

---

## 2. Mathematical Model

mimirheim solves a **Mixed-Integer Linear Programme (MILP)** over a discrete time horizon $T = \{0, 1, \ldots, H-1\}$ where each step is one quarter-hour ($\Delta t = 0.25\text{ h}$). The horizon length $H$ is variable and determined at each solve by the available forecast coverage — it equals the number of 15-minute steps between now and the latest timestamp that all forecast series share (see [Section 10](#10-readiness-and-staleness)).

### Power balance (core constraint)

At every time step $t$, total supply equals total demand:

$$p^{import}[t] + \sum_d p^{discharge}_d[t] + p^{pv}[t] = p^{export}[t] + \sum_d p^{charge}_d[t] + p^{base\_load}[t]$$

### Battery state of charge

$$\text{soc}[t] = \text{soc}[t-1] + \Delta t \cdot \left( \sum_i \eta^c_i \cdot p^{charge}_i[t] - \sum_j \frac{1}{\eta^d_j} \cdot p^{discharge}_j[t] \right)$$

Where $i$ and $j$ index the piecewise efficiency segments for charge and discharge respectively. Power (kW) × time (h) = energy (kWh). All SOC quantities are in kWh.

### Piecewise efficiency

Efficiency varies with power level. Each device direction (charge / discharge) is modelled as a list of segments, each with its own efficiency coefficient and power cap. This keeps the model fully linear while approximating the real curve.

### Deferrable load

A deferrable load follows a fixed power profile $P[0..K-1]$ over $K$ consecutive steps. It must run completely within a window $[t_{earliest}, t_{latest}]$ supplied at runtime via MQTT. The optimiser chooses start time $s$:

$$p^{load}[t] = \sum_{s: s \le t < s+K} P[t-s] \cdot u[s], \quad \sum_s u[s] = 1, \quad u[s] \in \{0,1\}$$

If a window bound is missing, or the window has no room left for a complete run, the load is excluded from the current solve. A load that is running or has a committed start follows its profile without a decision variable.

### Space heating heat pump (degree-days model)

When no building thermal model is configured, the space heating heat pump uses a simple degree-days constraint. A heat demand $Q^{sh}$ (kWh) is supplied at runtime via MQTT. The solver must deliver at least that energy over the horizon:

$$\sum_{t=0}^{H-1} p^{hp}[t] \cdot \text{COP}_{sh} \cdot \Delta t \ge Q^{sh}$$

where $p^{hp}[t]$ is the electrical input power of the heat pump at step $t$. The solver is free to choose which steps the heat pump runs, subject to any minimum run-time constraints. This is a hard constraint: the optimiser chooses when to heat, not whether to. It moves operation to the cheapest steps that still meet the total demand. A demand above what the heat pump can deliver within the horizon makes the solve infeasible.

### Building thermal model (BTM)

When `building_thermal` is configured on a heat pump device, the degree-days constraint is replaced by a first-order thermal dynamics model. The building is modelled as a lumped thermal mass with heat loss to the outdoor environment:

$$T_{in}[t] = \alpha \cdot T_{prev} + \frac{\Delta t}{C} \cdot P_{heat}[t] + \beta_{out} \cdot T_{out}[t]$$

where:
- $T_{in}[t]$ — indoor temperature (°C) at step $t$ (decision variable, bounded by comfort limits)
- $T_{prev}$ — indoor temperature at the previous step ($T_{in}[t-1]$ for $t > 0$; measured value for $t = 0$)
- $C$ — building thermal capacity (kWh/K, from config)
- $L$ — heat loss coefficient (kW/K, from config)
- $P_{heat}[t]$ — thermal power delivered to the building at step $t$ (kW)
- $T_{out}[t]$ — outdoor temperature forecast at step $t$ (°C, from MQTT)
- $\alpha = 1 - \Delta t \cdot L / C$ — thermal decay factor
- $\beta_{out} = \Delta t \cdot L / C$ — outdoor coupling factor

$\alpha$ is the share of the indoor-to-outdoor temperature difference the building still holds after one step, so it must lie strictly between 0 and 1. That makes $C$ and $L$ jointly constrained: configuration is rejected when $\Delta t \cdot L / C \ge 1$, which would model the building as shedding all of its stored heat within a single 15-minute step.

The comfort band imposes hard bounds on $T_{in}[t]$:

$$T_{min} \le T_{in}[t] \le T_{max} \quad \forall\, t$$

The solver optimises the HP schedule to minimise energy cost while keeping indoor temperature within the configured comfort range. The BTM enables pre-heating: running the HP when electricity is cheap to store heat in the building fabric for later hours.

### Objective

$$\max \sum_{t=0}^{H-1} c[t] \cdot \left( p^{ex}[t] \cdot x^{ex}[t] - p^{im}[t] \cdot x^{im}[t] \right) - \sum_{t,d} \delta_d \cdot \bigl(p^{charge}_d[t] + p^{discharge}_d[t]\bigr)$$

Where:
- $c[t]$ — per-step price confidence (1.0 for certain prices, <1.0 for forecasts)
- $x^{ex}[t], x^{im}[t]$ — export/import prices in EUR/kWh
- $\delta_d$ — battery/EV wear cost per kWh throughput

Confidence is applied to revenue/cost terms only, never to constraints. Physical feasibility always holds regardless of forecast confidence.

### Solver

**CBC** (COIN-OR Branch and Cut, free, EPL 2.0, embedded via `python-mip`). The solver interface is abstracted behind a `SolverBackend` protocol; any compliant backend can be substituted. A wall-clock time limit prevents blocking, configurable via `solver.time_limit_seconds` (default 59 seconds). The `minimize_consumption` strategy solves twice and splits that budget across both phases, so the total never exceeds it. CBC is approximately 100× faster than HiGHS on this problem class due to aggressive Gomory cut generation on temperature-coupled binary variables.

---

## 3. Devices

> **Maturity note** — Battery, PV and deferrable loads are the most
> thoroughly tested and deployed device types.
> EV chargers, hybrid inverters and all thermal devices (boiler, space
> heating HP, combi heat pump) are implemented and unit-tested but have seen limited
> real-world deployment. If you run mimirheim with any of these devices, feedback and bug reports
> are very welcome. Pull requests with additional integration tests or golden scenarios are
> especially appreciated.

| Device | Config section | Variables |
|---|---|---|
| Battery | `batteries` | `charge[t]`, `discharge[t]`, `soc[t]` |
| PV array | `pv_arrays` | Depends on the control mode: none for a fixed array (forecast), `pv_kw[t]` with `power_limit`, `pv_curtailed[t]` (binary) with `on_off`, `stage_active[t,s]` (binary) with `production_stages` |
| EV charger | `ev_chargers` | `ev_charge_seg[t,i]`, `ev_discharge_seg[t,i]` (V2H if segments provided) |
| Deferrable load | `deferrable_loads` | `u[s]` — binary start time selector |
| Static load | `static_loads` | Fixed parameter (forecast, no decision variable) |
| Grid | `grid` | `import[t]`, `export[t]` |
| Hybrid inverter | `hybrid_inverters` | `bat_charge_dc[t]`, `bat_discharge_dc[t]`, `ac_to_dc[t]`, `dc_to_ac[t]`, `soc[t]`, `pv_dc[t]` (may be curtailed) |
| Thermal boiler | `thermal_boilers` | `T_tank[t]`, `heater_on[t]` (binary) |
| Space heating HP | `space_heating_hps` | `hp_on[t]` (binary), and `w[t,s]` stage weights (SOS2) with `stages`; optional `T_indoor[t]` (BTM) |
| Combi heat pump | `combi_heat_pumps` | `T_tank[t]`, `dhw_mode[t]`, `sh_mode[t]`, `hp_on[t]`; optional `T_indoor[t]` (BTM) |

Multiple instances of each device type are supported. Each named instance in its config section is independent.

### Static load

Static loads are optional, but recommended in most setups. Without one, mimirheim plans as if the household uses no electricity besides the configured devices, so it plans too much export and too little import. Leave them out only when there is no other consumption behind the grid connection.

### EV charger

The EV charger uses the same piecewise segment structure as the battery. Discharge (V2H) is enabled by providing non-empty `discharge_segments`; leave it empty if the hardware does not support it.

### Hybrid inverter

A hybrid inverter combines battery storage with a directly coupled PV input. The PV forecast is provided via MQTT in the same timestamped format as `pv_arrays`. Unlike the standalone battery, it has no efficiency segments: charge and discharge each have one power limit and one efficiency, and the inverter stage has an efficiency of its own.

### Thermal boiler

A hot-water tank heated by a resistive element (`cop: 1.0`) or a hot water heat pump (`cop` above 1). Tank temperature is tracked as a decision variable across the horizon. The solver may heat at any step (`heater_on[t] = 1`) as long as the tank stays between `min_temp_c` and `setpoint_c`. An optional minimum run length avoids short cycling. See [Minimum run length](#minimum-run-length).

### Space heating heat pump

A heat pump that delivers space heating only (no DHW). The configured fields select one of two control modes:

- **On/off** (`elec_power_kw` and `cop`): a binary `hp_on[t]` variable; full power and full heat output when on.
- **Power stages** (`stages`): a list of operating points, for inverter-driven compressors. The heat pump is off, or runs at a stage or at any point between two adjacent stages. This uses a Special Ordered Set of Type 2 (SOS2).

When the published heat demand is zero and `building_thermal` is not configured, the heat pump stays off, also at negative prices.

If `building_thermal` is configured, indoor temperature is tracked as a decision variable and the degree-days heat demand constraint is replaced by the BTM thermal dynamics model (see [§2](#2-mathematical-model)).

### Combi heat pump

A heat pump that covers both domestic hot water (DHW) and space heating (SH) using a single compressor. DHW and SH are mutually exclusive at each time step — the heat pump can operate in exactly one mode per step (or be idle). The DHW mode maintains the hot-water tank temperature; the SH mode delivers space heating. When the published heat demand is zero and `building_thermal` is not configured, the heat pump does not heat the house, also at negative prices, but it still heats water.

If `building_thermal` is configured, indoor temperature tracking follows the same BTM model as the space heating HP. The DHW tank dynamics are unaffected by the BTM configuration.

### Minimum run length

Thermal boilers, space heating heat pumps and combi heat pumps have `min_run_steps`. Once such a device starts, the plan keeps it on for at least that many steps. Only the end of the horizon may cut a run short, because that part of the plan is never executed.

Known limitation: mimirheim does not know whether a device is already running, so each solve plans as if the device was off before the first step. A new solve can stop a run that an earlier solve started, before it reaches the minimum. If a compressor must not make short cycles, make sure that the device or your automation prevents them too.

---

## 4. Objectives and Strategy

The active optimisation strategy is read from the MQTT topic `{prefix}/input/strategy`. Publish a retained value to change strategy without restarting mimirheim. The default when the topic has not been received is `minimize_cost`.

`strategy_degraded` appears on the `schedule`, `current` and `last_solve` topics — beside `strategy` on the first two, and on its own in the last-solve summary, which does not carry the strategy name. It is set when the requested strategy could not be carried out and a weaker one produced the schedule, which only `minimize_consumption` can do: its first phase establishes the minimum import volume that the second phase is then held to, and that phase can either find no solution at all (no volume is locked and the second phase solves for cost alone) or return a time-limited incumbent (locked, but an achievable volume rather than a proven minimum). Either way `strategy` still names what was asked for, so this flag is the only thing that distinguishes the result from a genuine one. An error `last_solve` payload carries no strategy information and omits it.

| Strategy | Behaviour |
|---|---|
| `minimize_cost` | Maximise revenue and minimise import cost. Default. |
| `minimize_consumption` | Minimise grid import first, maximise revenue within that envelope (two solves). |
| `balanced` | Equal weighting of cost and grid import minimisation; user-configurable weights. |

### Balanced weights

When strategy is `balanced`, relative weights can be tuned in config:

```yaml
objectives:
  balanced_weights:
    cost_weight: 1.0
    self_sufficiency_weight: 1.0
```

Both default to 1.0. Only the ratio matters.

### Exchange-shaping secondary term

Under a net-of-meter (NoM) tariff, import and export prices are symmetric and the `minimize_cost` objective already naturally produces near-zero exchange. When prices are perfectly flat, the solver is indifferent among solutions with equal net cost but different exchange magnitudes.

Setting `exchange_shaping_weight` to a small positive value adds the term `lambda × Σ_t(import_t + export_t)` to the objective. This breaks indifference in favour of lower total exchange without distorting dispatch on any step where there is a real price signal.

```yaml
objectives:
  exchange_shaping_weight: 1e-4   # 0.0 (default) = disabled
```

Choose a value orders of magnitude smaller than typical energy prices so it cannot reverse an economically justified decision. A value of `1e-4` EUR/kWh is appropriate for typical European retail tariffs (0.20–0.35 EUR/kWh).

### Hard constraints

Independent of strategy, hard limits on grid power can be enforced across the full horizon:

```yaml
constraints:
  max_import_kw: 10.0   # null = no cap (default)
  max_export_kw: 0.0    # 0.0 enforces zero export
```

---

## 5. Confidence Model

Confidence is a per-step floating-point value in `[0.0, 1.0]` supplied externally in the prices payload. mimirheim does not compute or decay confidence internally.

| Value | Meaning |
|---|---|
| `1.0` | Guaranteed. Published day-ahead prices. |
| `0.7` | Reasonably likely. Near-term PV forecast. |
| `0.3` | Speculative. ML-predicted prices 36 h ahead. |

A step with `confidence: 0.3` contributes 30% of its face-value revenue signal to the objective. The solver still plans that step — it will still charge the battery if the discounted value justifies it — but makes more conservative decisions.

`inputs.prices` accepts a list of topics, in priority order, instead of a single topic (a bare string is coerced to a one-element list). Each topic is resampled independently to the 15-minute solver grid; the results are then merged step by step, taking whichever source reports the highest confidence for that step, with earlier list entries winning ties. A source only competes for a given step if that step falls within the source's own real timestamp range — a shorter-horizon source is never held forward past its last known timestamp to outrank a longer-horizon one. This lets a lower-confidence predictive source extend the usable horizon beyond a shorter, higher-confidence source (e.g. day-ahead prices) without ever being able to override it while it has real data.

---

## 6. Input Schema

### Prices — `{prefix}/input/prices`

Published retained. Required — at least one configured price topic must be
covering the current time (see §5, Confidence Model, for the multi-topic
merge rule). Payload on each price topic is a JSON array of timestamped price
steps:

```json
[
  {
    "ts": "2026-03-30T13:00:00+00:00",
    "import_eur_per_kwh": 0.22,
    "export_eur_per_kwh": 0.18,
    "confidence": 1.0
  },
  {
    "ts": "2026-03-30T14:00:00+00:00",
    "import_eur_per_kwh": 0.21,
    "export_eur_per_kwh": 0.17
  }
]
```

- At least one step covering the current time is required.
- `ts` is an ISO 8601 UTC datetime marking the start of that price period.
- `confidence` is optional per step; defaults to 1.0.
- Steps can be at any resolution (typically hourly from day-ahead markets). mimirheim resamples them to the 15-minute solver grid using a step function: the price for a given `ts` applies until the next timestamp in the array.
- The planning horizon ends at the last `ts` in the array. Steps with `ts` before `solve_start` (now, floored to the nearest 15-minute boundary) are ignored.

### PV forecast — topic from `pv_arrays.*.topic_forecast`

Published retained. Required for each configured PV array. Payload is a JSON array of timestamped power steps:

```json
[
  {"ts": "2026-03-30T13:00:00+00:00", "kw": 0.0, "confidence": 1.0},
  {"ts": "2026-03-30T14:00:00+00:00", "kw": 2.4, "confidence": 0.9},
  {"ts": "2026-03-30T15:00:00+00:00", "kw": 4.1, "confidence": 0.85}
]
```

- `kw` is the forecast output power in kilowatts. Must be non-negative.
- `confidence` is optional per step; defaults to 1.0.
- mimirheim resamples to the 15-minute solver grid using a step (hold-previous) function: `kw` is the average power over the interval starting at `ts`, so every 15-minute slot inside that interval takes the same value.

### Static load forecast — topic from `static_loads.*.topic_forecast`

Published retained. Required for each configured static load. Same timestamped format as PV forecast.

```json
[
  {"ts": "2026-03-30T13:00:00+00:00", "kw": 0.45},
  {"ts": "2026-03-30T14:00:00+00:00", "kw": 0.42}
]
```

### Trigger — `{prefix}/input/trigger`

Not retained. Sending any message (including an empty payload) to this topic instructs mimirheim to attempt a solve immediately. mimirheim checks whether all required inputs are present and whether forecast coverage reaches the minimum horizon, then either runs the solve, or logs a warning and publishes an error status on `outputs.last_solve` that says which requirement is not met. Retained messages on this topic are ignored, as is a trigger within 5 seconds of the previous one.

Data topics (prices, forecasts, battery SOC) do not trigger solves. Publish to the trigger topic only after all forecast and sensor data have been refreshed for the current cycle.

### Battery SOC — topic from `batteries.*.inputs.soc.topic`

Published retained. Required for each configured battery that has `inputs.soc` configured. Payload is a plain numeric string:

```
5.2
```

Set `unit: percent` in config to publish a percentage (0–100); mimirheim converts using `capacity_kwh`.

### EV state — topic from `ev_chargers.*.inputs.soc.topic`

Published retained. Required for each configured EV charger that has `inputs` configured. Payload is a plain numeric string:

```
20.0
```

or a JSON object that also carries the departure target:

```json
{
  "soc": 55.0,
  "target_soc_kwh": 51.8,
  "window_latest": "2026-08-30T05:00:00Z"
}
```

Set `unit: percent` in config to publish a percentage (0–100); mimirheim converts using `capacity_kwh`. The conversion applies to `soc` only — `target_soc_kwh` is always in kWh.

When both `target_soc_kwh` and `window_latest` are present, the SOC must reach the target by the deadline (hard constraint). A target beyond what the charger can physically deliver within the window is clamped to the deliverable energy with a warning, which forces flat-out charging instead of failing the whole solve.

The window bounds dispatch as well as the target: no charging is scheduled in a step starting before `window_earliest`, and no charging or V2H discharge is scheduled after `window_latest` — the vehicle has left. Because these topics are retained, a `window_latest` that has already passed is treated as an expired window rather than a permanent departure, so a stale value cannot disable the charger; publish a fresh window for the next trip.

The plug state is published separately on `inputs.plugged_in_topic` as a boolean-like string: `true`/`false`, `on`/`off`, or `1`/`0`. When `false`, the EV device is excluded from the solve.

- `window_earliest` and `window_latest` (ISO 8601 UTC, optional) constrain the charging window.

### Strategy — `{prefix}/input/strategy`

Published retained. Optional. Two payload formats are accepted:

Plain text (for manual publishing with `mosquitto_pub` etc.):

```
minimize_cost
```

JSON object (published by the Home Assistant MQTT select entity via autodiscovery):

```json
{"strategy": "minimize_cost"}
```

Valid values: `minimize_cost`, `minimize_consumption`, `balanced`. Defaults to `minimize_cost` when absent.

### Deferrable window topics — from `deferrable_loads.*.topic_window_*`

Set via the HA MQTT `datetime` entity that mimirheim registers in the autodiscovery payload, or published to the topic by an automation.

Payload must be a plain ISO 8601 datetime string. The timezone offset is optional: a string without an
offset is interpreted as UTC. All three forms below are equivalent:

```
2026-03-30T15:00:00
2026-03-30T15:00:00Z
2026-03-30T15:00:00+00:00
```

A non-UTC offset is preserved as supplied. Use UTC (or no offset) unless the automation explicitly works
in a fixed local timezone.

Both `topic_window_earliest` and `topic_window_latest` must be present for the deferrable load to be included in the binary scheduling problem.

A run starts at the beginning of a 15-minute step, never before `topic_window_earliest`, and ends no later than `topic_window_latest`. A window that opens within a step therefore allows a start from the next step on. A window that is exactly as long as the run and opens within a step has no room for it, and the load is not planned.

### Deferrable start time — from `deferrable_loads.*.topic_committed_start_time`

Published retained by the HA automation that physically starts the device. Payload must be a plain ISO
8601 datetime string using the same format rules as the window topics: a string without an offset is
interpreted as UTC. Examples:

```
2026-03-30T15:00:00
2026-03-30T15:00:00Z
2026-03-30T15:00:00+00:00
```

This topic is optional. When present and the timestamp indicates the load is currently running (i.e. between `start_time` and `start_time + duration`), mimirheim discards the window and treats the remaining steps as a **fixed power draw** in the power balance. No binary variable is used. This prevents the load from disappearing from the model mid-run as its window becomes invalid.

The four states mimirheim infers from this topic:

| `topic_committed_start_time` value | Condition | mimirheim behaviour |
|---|---|---|
| absent or not configured | — | Binary optimisation within window |
| present | `start_time` in the future | Committed: the run is planned at `start_time` and not re-optimised; the window is ignored |
| present | `solve_start ∈ [start_time, start_time + duration)` | Fixed draw for remaining steps |
| present | `solve_start ≥ start_time + duration` | Run complete; a new run is planned if a window is set, otherwise the device is excluded |

mimirheim never publishes to or clears `topic_committed_start_time`. That is the automation's responsibility.

### Deferrable recommended start — to `deferrable_loads.*.topic_recommended_start_time`

Published retained by mimirheim after each successful solve. Payload is a bare ISO 8601 UTC datetime string:

```
2026-03-30T15:00:00Z
```

The value is the UTC datetime of the first nonzero-power step in the schedule for this load. It represents the solver's optimal start time given current prices and the configured window.

This topic is only published when the load is in binary scheduling state (i.e. a window is active and the load has not yet physically started). When the load is running or has a committed start time in the future, nothing is published — the previous retained value remains.

An HA automation can subscribe to this topic and act on it, for example by pre-programming a smart plug to switch on at the recommended time.

### Hybrid inverter SOC — topic from `hybrid_inverters.*.inputs.soc.topic`

Published retained. Required for each configured hybrid inverter that has `inputs.soc` configured. Payload is a plain numeric string:

```
25.6
```

Set `unit: percent` in config to publish a percentage (0–100); mimirheim converts using `capacity_kwh`.

### Hybrid inverter PV forecast — topic from `hybrid_inverters.*.topic_pv_forecast`

Published retained. Required for each configured hybrid inverter. Same timestamped format as `pv_arrays.*.topic_forecast`.

```json
[
  {"ts": "2026-03-30T13:00:00+00:00", "kw": 0.0},
  {"ts": "2026-03-30T14:00:00+00:00", "kw": 1.8}
]
```

### Thermal boiler temperature — topic from `thermal_boilers.*.inputs.topic_current_temp`

Published retained. Required for each configured thermal boiler that has `inputs` configured. Payload is a plain numeric string representing the current tank temperature in degrees Celsius:

```
58.3
```

### Space heating demand — topic from `space_heating_hps.*.inputs.topic_heat_needed_kwh`

Published retained. Required for each configured space heating HP that has `inputs` configured. Payload is a plain numeric string representing the heat energy demand for the horizon in kWh:

```
12.4
```

When `building_thermal` is configured the solver tracks indoor temperature directly and ignores this value, but a value must still have been received before mimirheim solves. Publish `0`.

### Combi heat pump DHW temperature — topic from `combi_heat_pumps.*.inputs.topic_current_temp`

Published retained. Required for each configured combi heat pump that has `inputs` configured. Payload is a plain numeric string representing the current DHW tank temperature in degrees Celsius:

```
51.7
```

### Combi heat pump SH demand — topic from `combi_heat_pumps.*.inputs.topic_heat_needed_kwh`

Published retained. Required for each configured combi heat pump that has `inputs` configured. Payload is a plain numeric string representing the space heating demand for the horizon in kWh:

```
8.2
```

When `building_thermal` is configured on the combi heat pump the solver ignores this value, but a value must still have been received before mimirheim solves. Publish `0`.

### BTM indoor temperature — topic from `*.building_thermal.inputs.topic_current_indoor_temp_c`

Published retained. Required when `building_thermal.inputs` is configured on a space heating HP or combi heat pump. Payload is a plain numeric string (degrees Celsius) or a JSON object:

```
20.5
```

```json
{"temp_c": 20.5}
```

### BTM outdoor temperature forecast — topic from `*.building_thermal.inputs.topic_outdoor_temp_forecast_c`

Published retained. Required when `building_thermal.inputs` is configured. Payload is a JSON array of outdoor temperature values in degrees Celsius, one value per 15-minute step starting from the current solve time:

```json
[5.2, 5.0, 4.8, 4.7, 4.5, 4.3, 4.1, 4.0]
```

The array must contain at least as many values as the active horizon length. mimirheim raises an error at solve time if the forecast is too short.

---

## 7. Output Schema

### `outputs.schedule`

Published retained after every successful solve. Contains the complete dispatch schedule for the solved horizon:

```json
{
  "strategy": "minimize_cost",
  "strategy_degraded": false,
  "solve_time_utc": "2026-06-01T09:00:00Z",
  "objective_value": 1.24,
  "solve_status": "optimal",
  "schedule": [
    {
      "t": 0,
      "ts": "2026-06-01T09:00:00Z",
      "grid_import_kw": 0.0,
      "grid_export_kw": 0.0,
      "devices": {
        "home_battery": {"kw": -2.4, "type": "battery", "soc_kwh": 6.1},
        "roof_pv":      {"kw":  3.1, "type": "pv"},
        "base_load":    {"kw": -0.7, "type": "static_load"}
      }
    }
  ]
}
```

The example is shortened. Every device entry also carries the control flags that apply to its type, with `null` for the others, and the payload carries the cost figures that `outputs.last_solve` summarises.

`solve_time_utc` is the 15-minute slot boundary that step `t=0` refers to, and `ts` is the wall-clock start of each step derived from it. Both are anchored to the solve, not to the moment of publication. mimirheim re-publishes the retained schedule whenever the broker connection is restored, so a consumer should compare `solve_time_utc` against its own clock rather than assuming the first step is current.

`solve_status` is one of `"optimal"` (proven optimal), `"feasible"` (time-limited incumbent), or `"infeasible"` (no feasible solution; schedule is empty and previous retained schedule remains unchanged).

Device `kw` sign convention: **positive = producing / discharging**, **negative = consuming / charging**.

### `outputs.current`

Published retained alongside the schedule. Contains the current-step summary for HA automations that don't need the full schedule:

```json
{
  "t": "2026-06-01T09:00:00Z",
  "grid_import_kw": 0.0,
  "grid_export_kw": 0.0,
  "devices": {
    "home_battery": {"kw": -2.4, "type": "battery", "soc_kwh": 6.1},
    "roof_pv":      {"kw":  3.1, "type": "pv"},
    "base_load":    {"kw": -0.7, "type": "static_load"}
  },
  "strategy": "minimize_cost",
  "strategy_degraded": false,
  "solve_status": "optimal"
}
```

`t` carries the wall-clock start of the schedule's first step, taken from the solve rather than from the publish time. After a broker reconnect the retained payload is re-published unchanged, so `t` may be in the past.

### Per-device setpoint — `{prefix}/device/{device_name}/setpoint`

Published retained for each device in the current step (`t=0`):

```json
{"kw": -2.4, "type": "battery"}
```

HA automations can subscribe directly to `mimir/device/home_battery/setpoint` rather than parsing the full schedule JSON.

### `outputs.last_solve`

Published retained after every solve attempt, including failures. Allows monitoring tools to detect problems without reading logs.

On success:
```json
{
  "status": "ok",
  "solve_status": "optimal",
  "strategy_degraded": false,
  "dispatch_suppressed": false,
  "naive_cost_eur": 2.8305,
  "optimised_cost_eur": 0.9758,
  "soc_credit_eur": -0.2948,
  "grid_import_kwh": 14.2,
  "grid_export_kwh": 0.0,
  "self_sufficiency_pct": 38.5,
  "generated_at": "2026-03-30T14:15:00+00:00"
}
```

On failure (infeasible, exception, or a trigger while required inputs are missing):
```json
{
  "status": "error",
  "detail": "Solve returned infeasible — check device configuration.",
  "generated_at": "2026-03-30T14:15:00+00:00"
}
```

### `outputs.availability`

Published retained. `"online"` on broker connect (birth message). `"offline"` on clean shutdown and as MQTT last-will on unclean disconnect. Used by HA `availability_topic` to mark all mimirheim entities unavailable when the service is down.

---

## 8. Running mimirheim

### Requirements

- Python 3.14 (pinned in `.python-version`; `uv` will fetch it automatically)
- `uv` (dependency management)

### Setup

```bash
uv sync           # create .venv, install all dependencies
```

### Run

```bash
uv run python -m mimirheim --config config.yaml
```

Or directly:

```bash
uv run mimirheim/__main__.py --config config.yaml
```

mimirheim logs to stdout. It connects to the configured MQTT broker and subscribes to all required input topics. It does not solve on a timer — a solve is triggered by a message on `{prefix}/input/trigger`. It runs until SIGTERM or SIGINT.

### Debug dumps

When `debug.enabled` is true and `debug.dump_dir` is set, mimirheim writes a pair of JSON files (`<timestamp>_input.json` and `<timestamp>_output.json`) after each solve that returns a result. The input file has the fields of a golden scenario's `input.json` plus a `config` section, without the `mqtt` settings. The output file is meant for reading and is not a `golden.json`, which has another format. Up to `debug.max_dumps` pairs are kept; the oldest are removed automatically.

---

## 9. Configuration

mimirheim is configured from a single YAML file passed via `--config`. All fields are validated by Pydantic at startup, in two steps:

- An invalid `mqtt` section prints an error and exits with code 1. Without a broker connection mimirheim cannot be reached.
- If the rest of the file is invalid, unreadable or missing, mimirheim keeps running in the awaiting-configuration state. This is intended. It connects to the broker, reports what is wrong, and accepts a corrected configuration from the config editor, but it does not solve and publishes no schedule. A restart is needed to use the new configuration.

### Minimal example

All MQTT topics are derived from `mqtt.topic_prefix` automatically. The only
required fields are the broker host, the grid limits and the physical device
parameters. The `outputs:` block may be omitted entirely.

```yaml
mqtt:
  host: localhost
  port: 1883
  client_id: mimir
  topic_prefix: mimir

grid:
  import_limit_kw: 20.0
  export_limit_kw: 20.0

batteries:
  home_battery:
    capacity_kwh: 13.5
    min_soc_kwh: 1.0
    charge_segments:
      - power_max_kw: 5.0
        efficiency: 0.95
    discharge_segments:
      - power_max_kw: 5.0
        efficiency: 0.95
    wear_cost_eur_per_kwh: 0.005
    inputs:
      soc:
        unit: kwh          # topic derived to mimir/input/battery/home_battery/soc

pv_arrays:
  roof_pv:
    max_power_kw: 8.0    # topic derived to mimir/input/pv/roof_pv/forecast

static_loads:
  base_load: {}          # topic derived to mimir/input/baseload/base_load/forecast
```

### Full reference

In the tables below, "derived" means that the topic is built from `mqtt.topic_prefix`, shown as `{prefix}`, and the device name when the field is absent.

#### `mqtt`

| Field | Type | Default | Description |
|---|---|---|---|
| `host` | string | - | Broker hostname or IP. |
| `port` | int | 1883 | Broker port. |
| `client_id` | string or null | `mimir` | MQTT client identifier. Must be unique on the broker. |
| `topic_prefix` | string | `mimir` | Prefix for all mimirheim topics (`{prefix}/input/prices`, etc.) |
| `username` | string or null | null | Broker username. Omit for anonymous access. |
| `password` | string or null | null | Broker password. |
| `tls` | bool | false | Use TLS for the broker connection. |
| `tls_allow_insecure` | bool | false | Skip certificate verification when `tls` is true, for example for a self-signed certificate on a private network. |

#### `inputs` (optional)

| Field | Type | Default | Description |
|---|---|---|---|
| `prices` | string or list of strings | derived | Price topics in priority order. Derived as `{prefix}/input/prices`. See [Section 5](#5-confidence-model) for how several topics are merged. |

#### `outputs` (optional)

All four fields are optional. When a field is absent (or the entire `outputs:` block
is omitted), the topic is derived from `mqtt.topic_prefix`. Explicit values override
the derived default.

| Field | Derived topic (prefix = `mimir`) | Description |
|---|---|---|
| `schedule` | `mimir/strategy/schedule` | Full horizon schedule JSON (retained). |
| `current` | `mimir/strategy/current` | Current-step summary (retained). |
| `last_solve` | `mimir/status/last_solve` | Solve status after each attempt (retained). |
| `availability` | `mimir/status/availability` | Birth (`"online"`) and last-will (`"offline"`) (retained). |

#### `grid`

| Field | Type | Description |
|---|---|---|
| `import_limit_kw` | float ≥ 0 | Maximum grid import, kW. Physical connection limit. |
| `export_limit_kw` | float ≥ 0 | Maximum grid export, kW. |

#### `batteries` (dict, keyed by device name)

| Field | Type | Default | Description |
|---|---|---|---|
| `capacity_kwh` | float > 0 | — | Usable capacity in kWh. |
| `min_soc_kwh` | float ≥ 0 | 0.0 | Minimum SOC the solver will discharge to. |
| `charge_segments` | list (min 1) | - | Efficiency segments for charging. Set either this or `charge_efficiency_curve`. |
| `discharge_segments` | list (min 1) | - | Efficiency segments for discharging. Set either this or `discharge_efficiency_curve`. |
| `charge_efficiency_curve` | list (min 2) | null | Efficiency curve for charging, as an alternative to `charge_segments`. The solver interpolates between breakpoints. The first breakpoint must be at 0 kW. |
| `discharge_efficiency_curve` | list (min 2) | null | Efficiency curve for discharging, as an alternative to `discharge_segments`. |
| `wear_cost_eur_per_kwh` | float ≥ 0 | 0.0 | Degradation cost per kWh throughput. |
| `optimal_lower_soc_kwh` | float ≥ 0 | 0.0 | Preferred minimum SOC. The solver may go below it, at the cost of `soc_low_penalty_eur_per_kwh_h`. When set, at least `min_soc_kwh` and at most `capacity_kwh`. |
| `soc_low_penalty_eur_per_kwh_h` | float ≥ 0 | 0.0 | Penalty in EUR per kWh below `optimal_lower_soc_kwh`, per hour. 0.0 disables it. |
| `reduce_charge_above_soc_kwh` | float or null | null | SOC in kWh above which the maximum charge power decreases linearly to `reduce_charge_min_kw` at `capacity_kwh`. Set both or neither. |
| `reduce_charge_min_kw` | float or null | null | Maximum charge power in kW at `capacity_kwh`. |
| `reduce_discharge_below_soc_kwh` | float or null | null | SOC in kWh below which the maximum discharge power decreases linearly to `reduce_discharge_min_kw` at `min_soc_kwh`. Set both or neither. |
| `reduce_discharge_min_kw` | float or null | null | Maximum discharge power in kW at `min_soc_kwh`. |
| `min_charge_kw` | float ≥ 0 or null | null | Minimum power in kW while charging. The device charges at this power or more, or does not charge. |
| `min_discharge_kw` | float ≥ 0 or null | null | Minimum power in kW while discharging. |
| `capabilities.staged_power` | bool | false | The hardware only accepts discrete power stages. Currently has no effect: setpoints are published as planned, without rounding. |
| `capabilities.zero_exchange` | bool | false | The inverter has a closed-loop mode that holds grid exchange near zero using its own current measurements. mimirheim publishes true/false once per solve cycle; the hardware enforces it in real time. |
| `outputs.exchange_mode` | string or null | derived | MQTT topic for the zero-exchange flag. Only published when `capabilities.zero_exchange` is true. Derived as `{prefix}/output/battery/{name}/exchange_mode`. |
| `inputs.soc.topic` | string or null | derived | MQTT topic for SOC readings. Derived as `{prefix}/input/battery/{name}/soc` when absent. |
| `inputs.soc.unit` | `kwh` or `percent` | `percent` | Unit of the published SOC value. |
| `outputs.soc_ratchet` | string or null | derived | MQTT topic for the full-charge policy status. Derived as `{prefix}/status/battery/{name}/soc_ratchet` when absent. Published retained and read back on startup. |
| `soc_ratchet.enabled` | bool | false | Enable the periodic full-charge policy. When false nothing about the solve changes. |
| `soc_ratchet.target_interval_days` | float > 0 | 7.0 | How long the battery may go without a measured full charge. The default is a convention; use the pack manufacturer's interval where one is specified. |
| `soc_ratchet.full_threshold_pct` | float (0, 100] | 97.0 | Measured SOC, in percent of capacity, that counts as a full charge and resets the policy. |
| `soc_ratchet.step_pct` | float (0, 100] | 5.0 | Percentage points of capacity added to the minimum SOC per missed interval. The default is a convention. |
| `soc_ratchet.cap_pct` | float (0, 100] | 80.0 | Ceiling on the dynamic floor. Must be at least `step_pct` and strictly below `full_threshold_pct`; a floor that reaches the full-charge threshold would leave the battery pinned at the top with almost nothing to discharge. Configurable rather than fixed because a site knows better than a device how much reserve it needs. |
| `soc_ratchet.target_pct` | float (0, 100] | 100.0 | SOC the plan is asked to reach and hold. Must be at least `full_threshold_pct`. Separate from the threshold on purpose: this is what to plan for, the threshold is what a BMS reading has to show for the plan to have worked. |
| `soc_ratchet.hold_hours` | float 0–24 | 2.0 | How long the SOC must stay at or above `target_pct` once reached, in hours; rounded up to whole steps. Also the measured hold the reset requires. 0 restores a single-step touch. |

##### `charge_segments` and `discharge_segments` entries

| Field | Type | Description |
|---|---|---|
| `power_max_kw` | float > 0 | Power cap for this segment in kW. The sum over all segments is the maximum power for that direction. |
| `efficiency` | float (0, 1] | One-way efficiency for the direction the list belongs to, not a round-trip figure. A battery with 0.95 in both directions has a round-trip efficiency of about 0.90. |

##### `charge_efficiency_curve` and `discharge_efficiency_curve` entries

| Field | Type | Description |
|---|---|---|
| `power_kw` | float ≥ 0 | AC power at this breakpoint in kW. Must increase from one entry to the next. |
| `efficiency` | float (0, 1] | One-way efficiency at this power. |

#### Periodic full charge (`soc_ratchet`)

A lithium pack that is never charged to the top stops balancing its cells, and
the capacity is lost quietly. A floor enforced by the inverter on its own is
invisible to a planner: a schedule that targets below it is not refused, only
under-delivered. This policy puts the mechanism inside the solve instead.

Three things happen once it is enabled. Each `target_interval_days` without a
measured full charge raises a dynamic minimum SOC by `step_pct` of capacity, up
to `cap_pct`, which narrows the usable window at no cost in the objective. Once
the due time falls inside the solve horizon, the SOC is constrained to reach
`target_pct`, so the charge actually completes. And it is then held there for
`hold_hours`, because reaching the top once is a touch, not a balance charge.
The constraint is on state at a time, not an instruction to charge at a time:
the solver still picks the cheapest quarter-hours to buy the energy in.

The hold is where the balancing happens. A passive BMS bleeds the highest cells
through resistors at tens of milliamps, and only while they sit in the upper
voltage knee; it also recalibrates its SOC estimate only once the charge
current has tapered at the voltage limit. Both need time at the top, and that
dwell does not happen by itself when a planner dictates the SOC trajectory, so
the plan asks for it explicitly. Two hours is the default: what a balancer at
tens of milliamps can correct scales with dwell time, the charge current needs
time of the same order to taper at the limit, and both are pack-specific, so
set `hold_hours` from the pack's documentation where it gives a figure.

`target_pct` and `full_threshold_pct` are two numbers because they answer two
questions. The plan aims for 100%, because only at the top of the configured
capacity are the cells in the knee where the balancer works. The reset accepts
97%, because a BMS reports an estimate and is not guaranteed to show a round
100 even after a completed charge. Planning for the threshold instead would
stop at the edge of the knee.

The target is a hard constraint, like the EV departure target, because a
partially completed balance charge is not a balance charge. That also makes it
the only shape that works under every strategy: `minimize_consumption` fixes
the total import volume in a first phase that sees only constraints, so a
priced preference would be invisible to it at any magnitude, and under
`balanced` a price competes with the configured weights. It needs no tuning
knob whose correct value would depend on your price curve.

Which step the target is pinned to is decided by the solver rather than
configured. On the few cycles where a charge is due, the model is solved once
with the objective "close the gap to each due battery's target" - a question
with no economics in it, and one whose only additions are gap variables that do
not restrict the feasible set, so it is feasible whenever the model itself is.
The resulting trajectory is a witness: the target is pinned to the first step
at or after the deadline where that trajectory reached `target_pct`, so the
constraint is one the witness already satisfies and the policy cannot make the
solve infeasible.

If the witness never reaches the target, the highest SOC it did reach is
required instead - but only when the probe ran to optimality. A probe that
merely ran out of time says nothing at all, so nothing is imposed and the
status reports the target as unenforced rather than quietly rewriting it
downward.

Read a reduced `enforced_target_kwh` as a floor rather than a verdict on the
hardware: usually it means the load, the import limit or the charge power is
outrunning the policy, but it can also be a reachable full charge the probe's
objective did not steer towards, in which case the next cycle retries. Both
outcomes are visible on the status topic - `enforced_target_kwh` below
`full_target_kwh` means a reduced floor was imposed, and `enforced_target_kwh`
absent while `full_target_kwh` is set means the probe could not settle it at
all.

Pinning to the first reachable step at or after the deadline is what handles
an overdue battery, or one whose charge falls due before the first step ends:
its deadline is step 0, and the target lands on an early
quarter-hour it can genuinely be full by, rather than on a step that is
infeasible now or on a horizon end that recedes by one step on every rolling
solve. It is the first such step in the witness, not a proven earliest.

The hold is read off the same witness: from the pinned step, the run of
consecutive step boundaries the witness stayed at the target, up to
`hold_hours` worth of intervals (one boundary more than intervals, since the
SOC is measured at the end of each step). A run cut short - by the end of the horizon, or by a load the battery has to carry
with no grid to serve it - is enforced as far as it goes and reported as
`enforced_hold_steps` below `hold_steps`. The next rolling solve continues it,
because the reset needs a measured hold, not a planned one.

The hold only applies when the witness actually reaches `target_pct`. If it
never does - charge derating near the top on a short horizon is the usual
cause - the reduced target is enforced for a single step, as before. A pack in
that situation should have `target_pct` set to what it can reach, so the run
applies; that is what the field is for.

The policy resets only on a **measured** SOC that has stayed at or above
`full_threshold_pct` for `hold_hours` without dipping. Deliberately the
threshold, not `target_pct`: the plan asks for 100% because only at the top of
the configured capacity are the cells in the voltage knee, but the proof accepts
97% because a BMS cannot be relied
on to report a round 100, and a reset it can never see would pin the pack full
forever. A plan that intended a full charge and fell short does not count, and
neither does a reading that touched the top and fell away.

The timestamp recorded is when the hold completed, and it keeps advancing for
as long as the battery stays at the top, so the next interval counts from when
the pack last *left* the top rather than from when it first arrived there. A
pack that sits full for a day was balancing for that day. It is published
retained to `outputs.soc_ratchet` and read back from there on startup, so a
restart does not reset the policy. The run itself is not persisted: a restart
mid-hold costs one extra hold at the top.

When enabling this policy, switch off any dynamic SOC floor on the inverter
side and keep only its static safety floor. Two ratchets working the same pack
make both unpredictable, and a floor mimirheim cannot see is under-delivered
silently; the intended end state is that mimirheim owns both the SOC band and
the climb to full.

#### `pv_arrays` (dict, keyed by device name)

| Field | Type | Default | Description |
|---|---|---|---|
| `max_power_kw` | float > 0 | — | Peak array output in kW (used to clip implausible forecast values). |
| `topic_forecast` | string or null | derived | MQTT topic for the timestamped power forecast (`list[{ts, kw, confidence}]`). Derived as `{prefix}/input/pv/{name}/forecast` when absent. |
| `production_stages` | list of float or null | null | Discrete power levels in kW that the inverter accepts, in ascending order, starting with 0.0. The solver selects one per step, and the level is published on `outputs.power_limit_kw`. Cannot be combined with `capabilities.power_limit` or `capabilities.on_off`. |
| `capabilities.power_limit` | bool | false | Inverter accepts a continuous production limit setpoint in kW. When True, mimirheim adds a decision variable per step and may curtail below the forecast. |
| `capabilities.on_off` | bool | false | Inverter supports discrete on/off control. When True, mimirheim treats PV as a binary per step: either the full forecast or zero. Mutually exclusive with `power_limit`. |
| `capabilities.zero_export` | bool | false | Inverter has a discrete zero-export mode register. When true, mimirheim publishes a boolean command on `outputs.zero_export_mode`. Can be combined with any control mode. |
| `outputs.power_limit_kw` | string or null | derived | MQTT topic for the production limit setpoint in kW. Only published when `capabilities.power_limit` is true or `production_stages` is set. Derived as `{prefix}/output/pv/{name}/power_limit_kw`. |
| `outputs.zero_export_mode` | string or null | derived | MQTT topic for the zero-export mode boolean command. Only published when `capabilities.zero_export` is true. Derived as `{prefix}/output/pv/{name}/zero_export_mode`. |
| `outputs.on_off_mode` | string or null | derived | MQTT topic for the on/off command. `"true"` = inverter on (producing); `"false"` = inverter off (curtailed by mimirheim). Only published when `capabilities.on_off` is true. Derived as `{prefix}/output/pv/{name}/on_off_mode`. |
| `outputs.is_curtailed` | string or null | derived | MQTT topic that says whether mimirheim holds the output below the forecast (`"true"` or `"false"`). Published for arrays with `power_limit`, `on_off` or `production_stages`. Derived as `{prefix}/output/pv/{name}/is_curtailed`. |

#### `ev_chargers` (dict, keyed by device name)

| Field | Type | Default | Description |
|---|---|---|---|
| `capacity_kwh` | float > 0 | — | Vehicle battery capacity in kWh. |
| `min_soc_kwh` | float ≥ 0 | 0.0 | Minimum SOC. |
| `charge_segments` | list (min 1) | — | Efficiency segments for charging. |
| `discharge_segments` | list | `[]` | Efficiency segments for V2H discharge. Empty = no V2H. |
| `wear_cost_eur_per_kwh` | float ≥ 0 | 0.0 | Degradation cost per kWh throughput. |
| `reduce_charge_above_soc_kwh` | float or null | null | SOC in kWh above which the maximum charge power decreases linearly to `reduce_charge_min_kw` at `capacity_kwh`. Strictly between `min_soc_kwh` and `capacity_kwh`. Set together with `reduce_charge_min_kw`. Mirrors the battery field of the same name. |
| `reduce_charge_min_kw` | float or null | null | Maximum charge power in kW at `capacity_kwh`. Strictly greater than 0 and strictly less than the sum of the `charge_segments` `power_max_kw` values. Set together with `reduce_charge_above_soc_kwh`. Mirrors the battery field of the same name. |
| `min_charge_kw` | float ≥ 0 or null | null | Minimum power in kW while charging. The charger charges at this power or more, or does not charge. IEC 61851 requires at least 6 A per phase: 1.38 kW on one phase, 4.14 kW on three. |
| `min_discharge_kw` | float ≥ 0 or null | null | Minimum power in kW while discharging (V2H). No effect without `discharge_segments`. |
| `capabilities.staged_power` | bool | false | The hardware only accepts discrete power stages. Currently has no effect: setpoints are published as planned, without rounding. |
| `capabilities.v2h` | bool | false | The hardware can discharge the vehicle into the house. Required for `capabilities.zero_exchange`. Discharging is planned only when `discharge_segments` is also set. |
| `capabilities.zero_exchange` | bool | false | The charger has a closed-loop mode that holds grid exchange near zero using its own current measurements. Requires `capabilities.v2h`. mimirheim publishes true/false once per solve cycle. |
| `capabilities.loadbalance` | bool | false | The charger can follow the solar surplus by itself, charging only. mimirheim publishes true/false once per solve cycle, and keeps publishing the planned power setpoint while the mode is on. |
| `outputs.exchange_mode` | string or null | derived | MQTT topic for the zero-exchange flag. Only published when `capabilities.zero_exchange` is true. Derived as `{prefix}/output/ev/{name}/exchange_mode`. |
| `outputs.loadbalance_cmd` | string or null | derived | MQTT topic for the load-balance flag. Only published when `capabilities.loadbalance` is true. Derived as `{prefix}/output/ev/{name}/loadbalance`. |
| `inputs.soc.topic` | string or null | derived | MQTT topic for EV SOC/state payload. Derived as `{prefix}/input/ev/{name}/soc`. |
| `inputs.soc.unit` | `kwh` or `percent` | `percent` | Unit of the SOC value. |
| `inputs.plugged_in_topic` | string or null | derived | MQTT topic for plug state (boolean-like payload). Derived as `{prefix}/input/ev/{name}/plugged_in`. |

##### `charge_segments` and `discharge_segments` entries (EV)

| Field | Type | Description |
|---|---|---|
| `power_max_kw` | float > 0 | Power cap for this segment in kW. |
| `efficiency` | float (0, 1] | One-way efficiency for the direction the list belongs to. |

##### Departure target

The departure target is supplied at runtime via the EV state MQTT payload (not config):

| MQTT field | Type | Description |
|---|---|---|
| `target_soc_kwh` | float ≥ 0 or null | Required SOC at departure (hard constraint). Omit or set null when no trip is planned. |
| `window_latest` | ISO 8601 UTC datetime or null | Departure deadline by which `target_soc_kwh` must be reached. |

A target that the charger cannot reach by the deadline is lowered to the highest SOC that it can reach, with a warning in the log. A target that can be reached is met in full.

With `min_charge_kw` set, this also applies to the last bit before full. A step lasts 15 minutes, so a charging step stores at least a quarter hour at that power. When that no longer fits below `capacity_kwh`, the vehicle keeps the charge it has. With `min_charge_kw: 4.14` it can leave with up to about 1 kWh less than its capacity. When the minimum lies close to the maximum power, whole steps can also stop short of the target by more, but never by more than one step. A taper that ends below `min_charge_kw` prevents this, because the minimum does not apply there. A V2H vehicle can discharge a little first and then charge to the target, if there is time.

##### EV charge derating

Many vehicles reduce their charge power as the pack nears full. Setting `reduce_charge_above_soc_kwh` and `reduce_charge_min_kw` models this as a linear taper, in the same way as for batteries: full charge power up to the threshold, then a straight line down to `reduce_charge_min_kw` at `capacity_kwh`. The departure target is clamped to what the taper allows the vehicle to reach before the deadline.

With a taper configured, the planned charge power is what the vehicle actually draws, and it can fall below `min_charge_kw` near the top. The published setpoint is what is offered to the charger: when a charge is active it is floored at `min_charge_kw`, so the EVSE stays at its minimum current while the vehicle tapers on its own.

Two limitations apply when fitting the parameters:

- The power limit is evaluated at the SOC at the start of each 15-minute step. A steep taper is therefore modelled somewhat optimistically; for a Nissan Leaf the modelled final stretch comes out roughly a third shorter than measured. Fit the parameters with that in mind.
- The taper ends at `capacity_kwh`. Set `capacity_kwh` to the SOC at which charging actually stops, not the nominal pack size. A car that stops at 95.1% on its own scale should have `capacity_kwh` set to that SOC.

#### `deferrable_loads` (dict, keyed by device name)

| Field | Type | Default | Description |
|---|---|---|---|
| `power_profile` | list of float > 0 | — | Per-step power draw in kW, one entry per 15-minute step of the run cycle. The array length determines the run duration. Example: `[2.0, 0.8, 0.8, 2.5]` models a 4-step cycle. |
| `topic_window_earliest` | string or null | derived | MQTT topic publishing earliest permitted start (ISO 8601 UTC). Derived as `{prefix}/input/deferrable/{name}/window_earliest`. |
| `topic_window_latest` | string or null | derived | MQTT topic publishing latest permitted end (ISO 8601 UTC). Derived as `{prefix}/input/deferrable/{name}/window_latest`. |
| `topic_committed_start_time` | string or null | derived | Optional MQTT topic where the automation publishes the actual start datetime when the load physically begins (retained, ISO 8601 UTC). Derived as `{prefix}/input/deferrable/{name}/committed_start`. |
| `topic_recommended_start_time` | string or null | derived | MQTT topic to which mimirheim publishes the solver-recommended start datetime (ISO 8601 UTC, retained) after each solve. Only published when the load is in binary scheduling state (not running or committed). Derived as `{prefix}/output/deferrable/{name}/recommended_start`. |

#### `static_loads` (dict, keyed by device name)

| Field | Type | Description |
|---|---|---|
| `topic_forecast` | string or null | MQTT topic for the timestamped load forecast (`list[{ts, kw, confidence}]`). Derived as `{prefix}/input/baseload/{name}/forecast` when absent. |

Several static loads may be configured, for example the heat pump forecast from its own meter next to the rest of the house. Each enters the power balance with its own forecast; their sum is the household load.

#### `hybrid_inverters` (dict, keyed by device name)

| Field | Type | Default | Description |
|---|---|---|---|
| `capacity_kwh` | float > 0 | — | Battery capacity in kWh. |
| `min_soc_kwh` | float ≥ 0 | 0.0 | Minimum SOC the solver will discharge to. |
| `max_charge_kw` | float > 0 | - | Maximum DC charge power into the battery in kW. |
| `max_discharge_kw` | float > 0 | - | Maximum DC discharge power from the battery in kW. |
| `battery_charge_efficiency` | float (0, 1] | 0.95 | Efficiency from the DC bus into the battery. |
| `battery_discharge_efficiency` | float (0, 1] | 0.95 | Efficiency from the battery to the DC bus. |
| `inverter_efficiency` | float (0, 1] | 0.97 | Efficiency of the inverter stage, applied in each direction (AC to DC and DC to AC). |
| `wear_cost_eur_per_kwh` | float ≥ 0 | 0.0 | Degradation cost per kWh of DC throughput. |
| `optimal_lower_soc_kwh` | float ≥ 0 | 0.0 | Preferred minimum SOC. The solver may go below it, at the cost of `soc_low_penalty_eur_per_kwh_h`. When set, at least `min_soc_kwh` and at most `capacity_kwh`. |
| `soc_low_penalty_eur_per_kwh_h` | float ≥ 0 | 0.0 | Penalty in EUR per kWh below `optimal_lower_soc_kwh`, per hour. 0.0 disables it. |
| `reduce_charge_above_soc_kwh` | float or null | null | SOC in kWh above which the maximum charge power decreases linearly to `reduce_charge_min_kw` at `capacity_kwh`. Set both or neither. |
| `reduce_charge_min_kw` | float or null | null | Maximum charge power in kW at `capacity_kwh`. |
| `reduce_discharge_below_soc_kwh` | float or null | null | SOC in kWh below which the maximum discharge power decreases linearly to `reduce_discharge_min_kw` at `min_soc_kwh`. Set both or neither. |
| `reduce_discharge_min_kw` | float or null | null | Maximum discharge power in kW at `min_soc_kwh`. |
| `min_charge_kw` | float ≥ 0 or null | null | Minimum DC power in kW while charging. The device charges at this power or more, or does not charge. |
| `min_discharge_kw` | float ≥ 0 or null | null | Minimum DC power in kW while discharging. |
| `max_pv_kw` | float > 0 | — | Peak PV input power in kW (used to clip the forecast). |
| `topic_pv_forecast` | string or null | derived | MQTT topic for the PV power forecast. Derived as `{prefix}/input/hybrid/{name}/pv_forecast`. |
| `inputs.soc.topic` | string or null | derived | MQTT topic for SOC readings. Derived as `{prefix}/input/hybrid/{name}/soc`. |
| `inputs.soc.unit` | `kwh` or `percent` | `percent` | Unit of the published SOC value. |
| `capabilities.zero_exchange` | bool | false | The inverter has a closed-loop mode that holds grid exchange near zero. |
| `outputs.exchange_mode` | string or null | null | MQTT topic for the zero-exchange flag. This topic is currently not derived: when `capabilities.zero_exchange` is true, set it explicitly, otherwise the inverter can be selected to hold grid exchange near zero while no command is published. |

#### `thermal_boilers` (dict, keyed by device name)

| Field | Type | Default | Description |
|---|---|---|---|
| `volume_liters` | float > 0 | - | Tank volume in litres. |
| `setpoint_c` | float | - | Highest tank temperature (°C). The solver never plans above it. |
| `min_temp_c` | float | 40.0 | Lowest tank temperature (°C). Hard constraint. |
| `cooling_rate_k_per_hour` | float ≥ 0 | - | Temperature drop per hour when not heating (K/h), including typical hot water use. |
| `elec_power_kw` | float > 0 | - | Electrical power of the heating element or heat pump (kW). |
| `cop` | float > 0 | 1.0 | Coefficient of performance: 1.0 for a resistive element, higher for a heat pump. |
| `min_run_steps` | int ≥ 0 | 0 | Minimum consecutive steps the element must run once switched on (avoids short cycling). See [Minimum run length](#minimum-run-length). |
| `wear_cost_eur_per_kwh` | float ≥ 0 | 0.0 | Cost per kWh of electricity used, to discourage needless cycling. |
| `inputs.topic_current_temp` | string or null | derived | MQTT topic for the current tank temperature (plain float, °C). Derived as `{prefix}/input/thermal_boiler/{name}/temp_c`. |

#### `space_heating_hps` (dict, keyed by device name)

| Field | Type | Default | Description |
|---|---|---|---|
| `elec_power_kw` | float > 0 or null | null | Electrical input power in on/off mode (kW). Set together with `cop`. |
| `cop` | float > 0 or null | null | Coefficient of performance in on/off mode. |
| `stages` | list (min 2) or null | null | Operating points for power-stage mode. Set either this or `elec_power_kw` with `cop`. |
| `min_run_steps` | int ≥ 0 | 4 | Minimum consecutive running steps. See [Minimum run length](#minimum-run-length). |
| `wear_cost_eur_per_kwh` | float ≥ 0 | 0.0 | Cost per kWh of electricity used, to discourage needless cycling. |
| `inputs.topic_heat_needed_kwh` | string or null | derived | MQTT topic for the heat demand over the horizon (plain float, kWh). A value must have been received before mimirheim solves; it is ignored when `building_thermal` is configured. Derived as `{prefix}/input/space_heating/{name}/heat_needed_kwh`. |
| `inputs.topic_heat_produced_today_kwh` | string or null | derived | MQTT topic for the cumulative heat produced today (plain float, kWh). Informational only; the solver does not read this topic. Derived as `{prefix}/input/space_heating/{name}/heat_produced_today_kwh`. |
| `building_thermal` | object or null | null | Optional building thermal model (BTM). When set, replaces the degree-days demand constraint with first-order temperature dynamics. |

##### `stages` entries

| Field | Type | Description |
|---|---|---|
| `elec_kw` | float ≥ 0 | Electrical power at this stage in kW. The first stage must be 0.0 (off), and values must increase. |
| `cop` | float ≥ 0 | Coefficient of performance at this stage. Use 0.0 for the off stage. |

##### `building_thermal` fields

| Field | Type | Default | Description |
|---|---|---|---|
| `thermal_capacity_kwh_per_k` | float > 0 | — | Building thermal mass (kWh/K). |
| `heat_loss_coeff_kw_per_k` | float > 0 | — | Building heat loss coefficient (kW/K). |
| `comfort_min_c` | float | 19.0 | Minimum required indoor temperature (°C). |
| `comfort_max_c` | float | 24.0 | Maximum allowed indoor temperature (°C). |
| `inputs.topic_current_indoor_temp_c` | string or null | derived | MQTT topic for the current indoor temperature (plain float or JSON `{temp_c: float}`, °C). Derived as `{prefix}/input/space_heating/{name}/btm/indoor_temp_c`. |
| `inputs.topic_outdoor_temp_forecast_c` | string or null | derived | MQTT topic for the outdoor temperature forecast (JSON array of floats, °C, one per 15-minute step). Derived as `{prefix}/input/space_heating/{name}/btm/outdoor_forecast_c`. |

#### `combi_heat_pumps` (dict, keyed by device name)

| Field | Type | Default | Description |
|---|---|---|---|
| `volume_liters` | float > 0 | - | DHW tank volume in litres. |
| `setpoint_c` | float | - | Highest DHW tank temperature (°C). The solver never plans above it. |
| `min_temp_c` | float | 40.0 | Lowest DHW tank temperature (°C). Hard constraint. |
| `cooling_rate_k_per_hour` | float ≥ 0 | - | Temperature drop per hour when not heating (K/h), including typical hot water use. |
| `elec_power_kw` | float > 0 | — | Electrical input power at full operation (kW). |
| `cop_dhw` | float > 0 | — | COP when operating in DHW mode. |
| `cop_sh` | float > 0 | — | COP when operating in SH mode. |
| `min_run_steps` | int ≥ 0 | 4 | Minimum consecutive running steps. A switch between DHW and SH counts as one continuous run. See [Minimum run length](#minimum-run-length). |
| `wear_cost_eur_per_kwh` | float ≥ 0 | 0.0 | Cost per kWh of electricity used, to discourage needless cycling. |
| `inputs.topic_current_temp` | string or null | derived | MQTT topic for the current DHW tank temperature (plain float, °C). Derived as `{prefix}/input/combi_hp/{name}/temp_c`. |
| `inputs.topic_heat_needed_kwh` | string or null | derived | MQTT topic for the SH heat demand over the horizon (plain float, kWh). A value must have been received before mimirheim solves; it is ignored when `building_thermal` is configured. Derived as `{prefix}/input/combi_hp/{name}/sh_heat_needed_kwh`. |
| `building_thermal` | object or null | null | Optional building thermal model. Same structure and semantics as for `space_heating_hps`. Only SH mode is affected; DHW tank dynamics are independent. |

##### `building_thermal` fields (combi heat pump)

| Field | Type | Default | Description |
|---|---|---|---|
| `thermal_capacity_kwh_per_k` | float > 0 | — | Building thermal mass (kWh/K). |
| `heat_loss_coeff_kw_per_k` | float > 0 | — | Building heat loss coefficient (kW/K). |
| `comfort_min_c` | float | 19.0 | Minimum required indoor temperature (°C). |
| `comfort_max_c` | float | 24.0 | Maximum allowed indoor temperature (°C). |
| `inputs.topic_current_indoor_temp_c` | string or null | derived | MQTT topic for the current indoor temperature (plain float or JSON `{temp_c: float}`, °C). Derived as `{prefix}/input/combi_hp/{name}/btm/indoor_temp_c`. |
| `inputs.topic_outdoor_temp_forecast_c` | string or null | derived | MQTT topic for the outdoor temperature forecast (JSON array of floats, °C, one per 15-minute step). Derived as `{prefix}/input/combi_hp/{name}/btm/outdoor_forecast_c`. |

#### `readiness` (optional)

| Field | Type | Default | Description |
|---|---|---|---|
| `min_horizon_hours` | float ≥ 0 | 1.0 | Minimum forecast coverage in hours required before a solve is permitted. A trigger received with less coverage is ignored. |
| `warn_below_hours` | float ≥ 0 | 8.0 | Log a warning when forecast coverage is below this threshold, but proceed with the solve. |
| `max_gap_hours` | float ≥ 0 | 2.0 | Log a warning when any forecast series has a gap wider than this threshold within the active horizon. |

#### `objectives` (optional)

| Field | Type | Default | Description |
|---|---|---|---|
| `balanced_weights.cost_weight` | float ≥ 0 | 1.0 | Weight on revenue/cost terms when strategy is `balanced`. |
| `balanced_weights.self_sufficiency_weight` | float ≥ 0 | 1.0 | Weight on grid import penalty. |
| `min_dispatch_gain_eur` | float ≥ 0 | 0.0 | Minimum projected saving in EUR required to dispatch storage. Below this threshold mimirheim publishes an idle schedule: batteries, EV chargers and deferrable loads at 0 kW, and a hybrid inverter at what its panels deliver, with its battery at rest. 0.0 disables. The saving is measured against the naive baseline (`naive_cost_eur`): storage idle, a plugged-in charge-only EV charged at full power (capped by any charge derating) from the first step with the energy the plan gives it, and a scheduled deferrable load started at the start of its window. Not applied while an EV charge deadline is active or a deferrable load has a window, is running, or has a committed start. Not applied either when the idle schedule would exceed `grid.import_limit_kw`, `grid.export_limit_kw`, `constraints.max_import_kw` or `constraints.max_export_kw` in any step: the solved schedule is then published and the log says which limit. |
| `exchange_shaping_weight` | float ≥ 0 | 0.0 | Weight for the optional secondary term `lambda × Σ_t(import_t + export_t)`. Breaks solver indifference on flat or near-symmetric tariffs by favouring lower total exchange. Must be orders of magnitude smaller than typical prices (e.g. `1e-4`). 0.0 disables. |

#### `constraints` (optional)

| Field | Type | Default | Description |
|---|---|---|---|
| `max_import_kw` | float or null | null | Hard cap on grid import across the horizon. |
| `max_export_kw` | float or null | null | Hard cap on grid export. `0.0` enforces zero export. |

#### `solver` (optional)

| Field | Type | Default | Description |
|---|---|---|---|
| `max_horizon_steps` | int ≥ 96 | 288 | Longest horizon in 15-minute steps (288 = 72 hours). Longer forecasts are cut off. |
| `threads` | int ≥ -1 | -1 | Solver threads. -1 uses all CPU cores. |
| `time_limit_seconds` | float > 0 | 59.0 | Time budget for one solve cycle. When it runs out, the best schedule found so far is used. |

#### `control` (optional)

Settings for choosing the one device that holds grid exchange near zero in a step.

| Field | Type | Default | Description |
|---|---|---|---|
| `exchange_epsilon_kw` | float ≥ 0 | 0.05 | Grid import and export at or below this value count as near zero. A device is only chosen on such steps. |
| `headroom_margin_kw` | float ≥ 0 | 0.1 | Power in kW that a device must still be able to absorb to be chosen. A battery with a known SOC needs this room in both directions. |
| `switch_delta` | float ≥ 0 | 0.05 | How much better another device must score before it takes over. |
| `min_enforcer_dwell_steps` | int ≥ 1 | 2 | Minimum number of consecutive steps a chosen device keeps the role, unless it becomes unsuitable. |

#### `homeassistant` (optional)

See [Section 11](#11-home-assistant-integration) for what is published.

| Field | Type | Default | Description |
|---|---|---|---|
| `enabled` | bool | false | Publish MQTT discovery for Home Assistant. |
| `discovery_prefix` | string | `homeassistant` | Topic prefix that Home Assistant uses for discovery. |
| `device_name` | string | `mimir` | Device name shown in Home Assistant. |
| `device_id` | string or null | null | Stable device identifier. `mqtt.client_id` when absent. |

#### `debug` (optional)

| Field | Type | Default | Description |
|---|---|---|---|
| `enabled` | bool | false | Log at DEBUG level, and write solve dumps when `dump_dir` is set. |
| `dump_dir` | path or null | null | Directory for solve dump files. Null = disabled. |
| `max_dumps` | int ≥ 0 | 50 | Maximum retained dump file pairs. 0 = unlimited. |

#### `reporting` (optional)

Writes solve dumps for the reporter helper. Independent of `debug`.

| Field | Type | Default | Description |
|---|---|---|---|
| `enabled` | bool | false | Write a dump after every solve that returns a result, and publish a notification. |
| `dump_dir` | path or null | null | Directory shared with the reporter. Required when `enabled` is true. |
| `max_dumps` | int ≥ 0 | 200 | Maximum retained dump file pairs. 0 = unlimited. |
| `notify_topic` | string or null | derived | MQTT topic for the notification (not retained). Derived as `{prefix}/status/dump_available`. |

### Topic naming convention

All MQTT topics mimirheim reads and writes follow a predictable naming convention
derived from `mqtt.topic_prefix`. No topic string needs to appear in the
configuration for a standard single-broker deployment; a topic field
that is left out is filled in at startup by the schema validator. The one
exception is named below the last table.

To override the derived topic for any field, set it explicitly in the YAML.
Override only when you need to read a sensor from a non-mimirheim namespace (e.g.
a Home Assistant entity topic) or when sharing a topic between multiple instances.

**Global topics** (prefix = `mimir`):

| Config field | Derived topic |
|---|---|
| `outputs.schedule` | `mimir/strategy/schedule` |
| `outputs.current` | `mimir/strategy/current` |
| `outputs.last_solve` | `mimir/status/last_solve` |
| `outputs.availability` | `mimir/status/availability` |
| `inputs.prices` | `mimir/input/prices` |
| `reporting.notify_topic` | `mimir/status/dump_available` |

**Device input topics** (`{p}` = topic prefix):

| Config field | Derived topic |
|---|---|
| `batteries.{name}.inputs.soc.topic` | `{p}/input/battery/{name}/soc` |
| `ev_chargers.{name}.inputs.soc.topic` | `{p}/input/ev/{name}/soc` |
| `ev_chargers.{name}.inputs.plugged_in_topic` | `{p}/input/ev/{name}/plugged_in` |
| `hybrid_inverters.{name}.inputs.soc.topic` | `{p}/input/hybrid/{name}/soc` |
| `hybrid_inverters.{name}.topic_pv_forecast` | `{p}/input/hybrid/{name}/pv_forecast` |
| `pv_arrays.{name}.topic_forecast` | `{p}/input/pv/{name}/forecast` |
| `static_loads.{name}.topic_forecast` | `{p}/input/baseload/{name}/forecast` |
| `deferrable_loads.{name}.topic_window_earliest` | `{p}/input/deferrable/{name}/window_earliest` |
| `deferrable_loads.{name}.topic_window_latest` | `{p}/input/deferrable/{name}/window_latest` |
| `deferrable_loads.{name}.topic_committed_start_time` | `{p}/input/deferrable/{name}/committed_start` |
| `thermal_boilers.{name}.inputs.topic_current_temp` | `{p}/input/thermal_boiler/{name}/temp_c` |
| `space_heating_hps.{name}.inputs.topic_heat_needed_kwh` | `{p}/input/space_heating/{name}/heat_needed_kwh` |
| `space_heating_hps.{name}.inputs.topic_heat_produced_today_kwh` | `{p}/input/space_heating/{name}/heat_produced_today_kwh` |
| `space_heating_hps.{name}.building_thermal.inputs.topic_current_indoor_temp_c` | `{p}/input/space_heating/{name}/btm/indoor_temp_c` |
| `space_heating_hps.{name}.building_thermal.inputs.topic_outdoor_temp_forecast_c` | `{p}/input/space_heating/{name}/btm/outdoor_forecast_c` |
| `combi_heat_pumps.{name}.inputs.topic_current_temp` | `{p}/input/combi_hp/{name}/temp_c` |
| `combi_heat_pumps.{name}.inputs.topic_heat_needed_kwh` | `{p}/input/combi_hp/{name}/sh_heat_needed_kwh` |
| `combi_heat_pumps.{name}.building_thermal.inputs.topic_current_indoor_temp_c` | `{p}/input/combi_hp/{name}/btm/indoor_temp_c` |
| `combi_heat_pumps.{name}.building_thermal.inputs.topic_outdoor_temp_forecast_c` | `{p}/input/combi_hp/{name}/btm/outdoor_forecast_c` |

**Device output topics:**

| Config field | Derived topic |
|---|---|
| `batteries.{name}.outputs.exchange_mode` | `{p}/output/battery/{name}/exchange_mode` |
| `batteries.{name}.outputs.soc_ratchet` | `{p}/status/battery/{name}/soc_ratchet` |
| `ev_chargers.{name}.outputs.exchange_mode` | `{p}/output/ev/{name}/exchange_mode` |
| `ev_chargers.{name}.outputs.loadbalance_cmd` | `{p}/output/ev/{name}/loadbalance` |
| `pv_arrays.{name}.outputs.power_limit_kw` | `{p}/output/pv/{name}/power_limit_kw` |
| `pv_arrays.{name}.outputs.zero_export_mode` | `{p}/output/pv/{name}/zero_export_mode` |
| `pv_arrays.{name}.outputs.on_off_mode` | `{p}/output/pv/{name}/on_off_mode` |
| `pv_arrays.{name}.outputs.is_curtailed` | `{p}/output/pv/{name}/is_curtailed` |
| `deferrable_loads.{name}.topic_recommended_start_time` | `{p}/output/deferrable/{name}/recommended_start` |

These output topics are derived regardless of whether the corresponding
capability is enabled. A disabled capability means the topic is present in the
config but never published. `hybrid_inverters.{name}.outputs.exchange_mode` is
the exception: it is not derived and must be set explicitly.

See IMPLEMENTATION_DETAILS §14 for the derivation mechanics and override pattern.

---

## 10. Readiness and Staleness

A solve is attempted only when all required inputs have been received and forecast data covers at least the minimum horizon.

### Trigger-driven solves

mimirheim does not solve on a fixed timer. A solve is triggered exclusively by a message on `{prefix}/input/trigger`. The trigger is typically published by an external scheduler (a cron job, an HA automation, or the `mimirheim_helpers/scheduler` companion tool) after all data sources have been updated for the current cycle.

If a trigger arrives while inputs are insufficient, mimirheim logs a warning, publishes an error status on `outputs.last_solve`, and does not solve. The trigger is not queued or replayed.

### Sensor inputs

Battery SOC, EV state, and thermal device readings are required before mimirheim will solve. mimirheim checks only that a value has been received at least once since startup; there is no staleness window. The most recently retained message on the broker is always used as the current state.

| Input |
|---|
| `{batteries.*.inputs.soc.topic}` |
| `{ev_chargers.*.inputs.soc.topic}` |
| `{ev_chargers.*.inputs.plugged_in_topic}` |
| `{hybrid_inverters.*.inputs.soc.topic}` (when `inputs` is configured) |
| `{hybrid_inverters.*.topic_pv_forecast}` |
| `{thermal_boilers.*.inputs.topic_current_temp}` (when `inputs` is configured) |
| `{space_heating_hps.*.inputs.topic_heat_needed_kwh}` (when `inputs` is configured) |
| `{space_heating_hps.*.building_thermal.inputs.topic_current_indoor_temp_c}` (when BTM `inputs` is configured) |
| `{space_heating_hps.*.building_thermal.inputs.topic_outdoor_temp_forecast_c}` (when BTM `inputs` is configured) |
| `{combi_heat_pumps.*.inputs.topic_current_temp}` (when `inputs` is configured) |
| `{combi_heat_pumps.*.inputs.topic_heat_needed_kwh}` (when `inputs` is configured) |
| `{combi_heat_pumps.*.building_thermal.inputs.topic_current_indoor_temp_c}` (when BTM `inputs` is configured) |
| `{combi_heat_pumps.*.building_thermal.inputs.topic_outdoor_temp_forecast_c}` (when BTM `inputs` is configured) |

### Forecast inputs (coverage-based freshness)

Electricity prices and power forecasts are not checked for age. A Nordpool day-ahead price published at 13:00 is still valid at 21:00. Instead, mimirheim checks how far ahead the data extends.

At trigger time, mimirheim computes:

```
solve_start = now, floored to the nearest 15-minute boundary
horizon_end = min(last_ts of each PV and static load series, latest last_ts of all price topics)
n_steps     = (horizon_end − solve_start) in 15-minute steps
```

The solve is blocked if `n_steps` falls below `readiness.min_horizon_hours × 4`. A warning is logged (but the solve proceeds) if `n_steps` falls below `readiness.warn_below_hours × 4`.

| Input | Required |
|---|---|
| `{prefix}/input/prices` | At least `min_horizon_hours` of future coverage |
| `{pv_arrays.*.topic_forecast}` | At least `min_horizon_hours` of future coverage |
| `{static_loads.*.topic_forecast}` | At least `min_horizon_hours` of future coverage |

### Gap warnings

If any forecast series has a gap wider than `readiness.max_gap_hours` within the active horizon, mimirheim logs a warning. Gap detection is informational — it does not block the solve. Gaps are filled by the resampler (step function, hold-previous, for both prices and power).

### Optional inputs

| Input | Behaviour when absent |
|---|---|
| `{prefix}/input/strategy` | Strategy defaults to `minimize_cost`; solve is not blocked |
| `{deferrable_loads.*.topic_window_earliest}` | Deferrable load excluded from this solve, unless it is running or committed |
| `{deferrable_loads.*.topic_window_latest}` | Deferrable load excluded from this solve, unless it is running or committed |

### Retained messages

All forecast and sensor input topics must be published with `retain=True`. On mimirheim restart, the broker delivers the last retained value for each topic immediately on subscribe. Without retention, mimirheim loses state on restart and blocks until fresh messages arrive.

---

## 11. Home Assistant Integration

### MQTT discovery

mimirheim can publish [MQTT discovery](https://www.home-assistant.io/integrations/mqtt/#mqtt-discovery) payloads so that HA automatically creates entities for the schedule outputs and per-device setpoints.

Enable in config:

```yaml
homeassistant:
  enabled: true
  discovery_prefix: homeassistant   # default; change only if HA uses a custom prefix
  device_name: mimirheim            # human-readable label in HA device registry; default: mimir
  # device_id: my-mimirheim              # optional; defaults to mqtt.client_id
```

Discovery payloads are published retained on every broker connection. The following HA entities are created:

| Entity | HA type | State topic | Value | JSON attributes |
|---|---|---|---|---|
| `{device_name} Grid Forecast` | sensor (power) | `outputs.current` | `grid_import_kw - grid_export_kw` (net, positive = import) | `forecast` — array of `{import, export, ts}` per step (kW, 3 dp) |
| `{device_name} Solve Status` | sensor | `outputs.last_solve` | `status` | the whole payload |
| `{device_name} Trigger Run` | button | - | - | - |
| `{device_name} Strategy` | select | `{prefix}/input/strategy` | `strategy` | - |
| `{device_name} {name} setpoint` | sensor (power) | `{prefix}/device/{name}/setpoint` | `kw` | `forecast` — array of `{kw, ts}` per step (storage devices: also `soc_kwh`) |

The last row is repeated for every configured device across all device sections. Depending on the configuration there are also entities for deferrable load windows and start times, for the control topics of PV arrays, batteries and EV chargers, and for the external inputs of hybrid inverters and heat pumps. The exchange mode of a hybrid inverter has no entity.

All entities use `outputs.availability` as their `availability_topic`, so they appear as unavailable in HA when mimirheim is offline.

### Forecast attributes for charting

Every setpoint sensor and the grid sensor carry a `forecast` JSON attribute derived from `outputs.schedule`. The attribute is an array with one entry per solver time step, starting from the current step (t=0).

For battery and EV charger setpoint sensors, each entry contains:
- `kw` — scheduled power in kW (negative = charging, positive = discharging)
- `soc_kwh` — terminal state of charge in kWh at the end of the step

For all other device setpoint sensors, each entry contains `kw`. For the grid sensor, each entry contains `import` and `export` (both in kW, rounded to 3 decimal places). Every entry also has `ts`, the start of the step.

In `apexcharts-card`, reference the forecast array via `json_attributes_path: $.forecast`:

```yaml
- entity: sensor.mimirheim_home_battery_setpoint
  attribute: forecast
  transform: "return x.map(s => [s.kw, s.soc_kwh])"
```

### Publishing inputs from HA

The simplest way to publish a battery SOC from HA to mimirheim is an automation triggered by the sensor state change:

```yaml
automation:
  trigger:
    - platform: state
      entity_id: sensor.battery_soc_kwh
  action:
    - service: mqtt.publish
      data:
        topic: mimir/input/battery/home_battery/soc
        retain: true
        payload: "{{ states('sensor.battery_soc_kwh') | float }}"
```

For PV and load forecasts, publish the timestamped JSON array described in [Section 6](#6-input-schema), retained, to the `topic_forecast` topic.

---

## 12. Testing

### Running the tests

```bash
uv run python scripts/check.py  # lint, import boundaries and all tests except benchmarks (what CI runs)
uv run pytest          # unit + scenario tests only (fast, no broker required)
uv run pytest -m integration   # integration tests (in-process broker, slower)
uv run pytest tests/scenarios/ --update-golden  # update golden files after an intended change in behaviour
```

### Test layers

**Unit tests** (`tests/unit/`) — device constraint logic, objective builder, config schema validation, input parser, MQTT publisher, HA discovery, and readiness state. They run without a broker. Tests of device constraints solve small models with the bundled solver. Coverage includes happy paths and validation rejection (sad paths) for every Pydantic model.

**Scenario tests** (`tests/scenarios/`) — golden file regression. Each scenario is a directory with `input.json`, `config.yaml`, and `golden.json`. The test runs the steps of the solve loop and compares the objective, the costs, the status and the control flags. The schedule itself is not compared, because different schedules can be equally good; it is checked against physical rules instead. Golden files are committed and updated only deliberately with `--update-golden`.

| Scenario | Assertion |
|---|---|
| `flat_price` | Battery does not cycle; no economic incentive to do so |
| `high_price_spread` | Battery charges when prices are low, discharges when high |
| `ev_not_plugged` | Schedule produced without EV (`available: false`); no crash |
| `pv_staged_negative_export_medium_battery` | Staged PV picks the highest stage that the battery can absorb |
| `pv_staged_negative_export_near_full_battery` | Battery makes room for PV at the cheapest export step |
| `pv_staged_negative_export_near_full_zex` | No export at any step when export is forbidden |
| `pv_staged_positive_export` | Staged PV picks the highest stage and exports the surplus |

**Integration tests** (`tests/integration/`) — full MQTT round-trip against an `amqtt` in-process broker. Marked `@pytest.mark.integration` and excluded from the default test run. Covers retained message delivery on connect, the happy-path schedule publish, the infeasible-solve status path, and the config service.


