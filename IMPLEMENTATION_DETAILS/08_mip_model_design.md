# 8. MIP model design: device contract, split variables, piecewise efficiency, and objective builder

## ModelContext

`ModelContext` is a short-lived container created once per solve in `build_and_solve()` and threaded through every model-building call. It holds the three things every device and the objective builder need without being passed as individual arguments:

```python
# mimirheim/core/context.py
from mimirheim.core.solver_backend import SolverBackend

class ModelContext:
    def __init__(self, solver: SolverBackend, horizon: int, dt: float) -> None:
        self.solver = solver     # the live solver instance — devices add variables and constraints here
        self.T = range(horizon)  # time index; len(T) == len(bundle.horizon_prices)
        self.dt = dt             # time step duration in hours (0.25 for quarter-hourly)
```

`ModelContext` does **not** carry `SolveBundle` or `MimirheimConfig`. Those are passed explicitly where needed so that the data flow stays visible at each call site. Devices take their part of the bundle in `add_constraints_from` and read their config from `self.config` (set at construction per §6).

`dt` is always `0.25` (15 minutes). The horizon length $H$ is variable — it equals the number of 15-minute steps between `solve_start` and `horizon_end` as computed by `ReadinessState` (section 7), capped at `solver.max_horizon_steps`. The time step duration is fixed regardless of horizon length. `mimirheim/core/steps.py` holds the length of a step and the only conversion from a time to a step: rounded up for a time from which something may start, and to the last step that has ended for a deadline.

## Device method contract

`mimirheim/devices/contract.py` defines the `Device` Protocol, which is all that `build_and_solve`, the schedule, the naive baseline and the stored-energy credit know about a device. None of them names a device type, and `scripts/import_boundaries.py` keeps the device modules out of `model_builder.py`. `mimirheim/devices/registry.py` lists the class for each config section, and the type checker verifies there that each class implements the contract. `tests/unit/test_device_type_lists.py` compares every other list of device types with the registry.

The order of the registry is the order of the variables and constraints in the model. Keep it: another order can make CBC return another of several equally good schedules, or take longer.

What only some types do is in three small Protocols beside `Device`: `SharesDirection`, `ChoosesStart` and `ChargesFully`. Two more, `Enforcer` and `LoadBalancer`, are what control arbitration needs. They are in `mimirheim/core/enforcement.py`, because core code must not import device modules. A class takes part by having their members, and central code asks with `isinstance`. `tests/unit/test_device_type_lists.py` records which types take part and why the others do not.

**After the solve.** `apply_gain_threshold` and `assign_control_authority` work on a finished `SolveResult`, which can also be an idle schedule that no solver made. They create new devices with `create_devices` in `model_builder.py` and call only members that need no solver variables: `idle_power_kw`, `must_act` and the two arbitration Protocols. A device answers these from its configuration, the bundle and the published schedule. Passing on the devices of the solve would tie both steps to a solver that is still in memory.

**What a device sends and receives over MQTT is not in the contract**, because device classes must not depend on MQTT. Two tables hold it, each with one entry per config section. `DEVICE_INPUTS` in `mimirheim/core/device_inputs.py` has the input topics, what a solve needs of each, and how they become the inputs in the bundle. `MqttClient` and `ReadinessState` both use it, so it is in core: core code does not import from `mimirheim/io/`. `DEVICE_OUTPUTS` in `mimirheim/io/device_outputs.py` has the control messages and the Home Assistant entities, for `MqttPublisher` and `ha_discovery.py`. `tests/unit/test_device_type_lists.py` compares both with the registry. Policies of one type stay outside the tables: the periodic full charge of batteries in `ReadinessState` and `MqttPublisher`, and the departure target of a car in `ReadinessState`.

**Household totals.** The bundle has a total for the base load and for PV beside the forecasts per device. `Device.baseline_total` says which total the baselines of a type replace. The naive cost counts a total only when no configured device replaces it. The power balance never does: without a device, a total is not in the plan. A hybrid inverter replaces the PV total too, because its panels have their own forecast.

**Heat in a tank.** `stored_energy` of a boiler or combi heat pump returns the heat, so the objective gives it a value at the end of the horizon. It has no `initial_kwh`, so `soc_credit_eur` does not count it. The naive cost has the electricity that the plan uses for heat, so both sides buy the same amount.

**The baseline of heat.** `from_first_step` in `mimirheim/devices/baseline.py` spreads the electricity of the plan from the first step on, at the rated power or the top stage. It ignores the range of the tank or room, so the baseline can be cheaper than any possible plan: when the tank is full at the cheap hours, for instance. The saving is then negative although dispatch is useful, which is why `apply_gain_threshold` never idles a negative saving.

`Grid` is not a `Device`: it has no name and there is always one. It does have the four methods below, which every device class has.

```python
def add_variables(self, ctx: ModelContext) -> None:
    """Declare all MIP variables owned by this device."""

def add_constraints(self, ctx: ModelContext, inputs: ...) -> None:
    """Add physics constraints. inputs is this device's validated MQTT state."""

def net_power(self, t: int) -> Any:
    """Return the net power expression at step t. Positive = producing, negative = consuming.
    Used by the system power balance constraint."""

def objective_terms(self, t: int) -> Any:
    """Return the cost or penalty terms this device contributes to the objective at step t:
    0, one expression, or a list of expressions."""
```

`build_and_solve` calls each step in a loop over all devices. The arguments of `add_constraints` differ per device, so it calls `add_constraints_from(ctx, bundle)` instead, in which a device looks up its own inputs and passes them on. `check_inputs` has then already rejected a bundle that does not match the configured devices. `Battery` and `EvDevice` also take `solve_time_utc`; `DeferrableLoad` takes `window`, `solve_time_utc` and `start_time` instead of an inputs model. `PvDevice` creates its variables in `add_constraints`, because their bounds are the forecast.

`LinExpr` is the solver expression type produced when device variables are combined arithmetically (e.g. `self.charge_seg[t, 0] + self.charge_seg[t, 1]`). It is whatever type `SolverBackend.add_var()` returns when added together. Device code must only use its own variables, never variables belonging to another device. A device without a variable at a step returns a plain number, for example a static load or a fixed PV array.

## Grid device

`Grid` is architecturally different from other devices. There is exactly one instance per solve (config has a single `grid:` section, not a named map), and its variables are the primary economic variables that `ObjectiveBuilder` references directly.

```python
# mimirheim/devices/grid.py
class Grid:
    def __init__(self, config: GridConfig) -> None: ...

    def add_variables(self, ctx: ModelContext) -> None:
        # declares import_[t], export_[t], and _grid_dir[t] for each t in ctx.T
        # import_[t] and export_[t] bounds come from config.import_limit_kw / export_limit_kw
        # _grid_dir[t] is a binary: 0 = import step, 1 = export step

    def add_constraints(self, ctx: ModelContext, inputs: None) -> None:
        # Big-M constraints couple the direction binary to the flow variables:
        # import_[t] <= import_limit_kw * (1 - _grid_dir[t])   # zero on export steps
        # export_[t] <= export_limit_kw *       _grid_dir[t]    # zero on import steps

    def net_power(self, t: int) -> LinExpr:
        return self.import_[t] - self.export_[t]   # positive = net import

    def objective_terms(self, t: int) -> LinExpr:
        return 0   # economics are handled by ObjectiveBuilder, not Grid itself
```

`Grid` receives `inputs=None` because it has no MQTT state — its physical constraints come entirely from config. `ObjectiveBuilder` holds a reference to the `Grid` instance so it can access `grid.import_[t]` and `grid.export_[t]` directly. No other component references Grid variables.

**Preventing simultaneous import and export** — a physical grid connection cannot carry power in both directions at the same time step. A single binary `_grid_dir[t]` per step encodes the allowed direction. One binary (rather than two) is sufficient because the two Big-M constraints above already enforce mutual exclusion: when `_grid_dir[t] = 0`, export is forced to zero; when `_grid_dir[t] = 1`, import is forced to zero. A separate mutual-exclusion constraint is not needed. This adds T binary variables, exactly half the count of a two-sentinel formulation.

## Split charge/discharge variables

Battery and EV use two non-negative variables per time step rather than one signed variable:

```
charge[t]    ∈ [0, max_charge_kw]
discharge[t] ∈ [0, max_discharge_kw]
net_power[t]  = discharge[t] - charge[t]
```

A single signed variable would require one efficiency constant and cannot model asymmetric charge/discharge losses. The split enables per-direction efficiency and piecewise efficiency segments (see below).

**Preventing simultaneous charge and discharge** — without a guard the solver can charge and discharge at the same time to exploit any efficiency spread as free energy. Prevent this with a binary `mode[t]` variable and Big-M constraints:

```
mode[t] ∈ {0, 1}          (1 = charging, 0 = discharging)
charge[t]    ≤ max_charge_kw    × mode[t]
discharge[t] ≤ max_discharge_kw × (1 − mode[t])
```

This adds one binary per time step. The guard is always applied unconditionally — the solver always enforces that a device cannot charge and discharge simultaneously. This is a mathematical necessity, not a hardware setting: without the guard the LP can exploit any efficiency spread as free energy, producing a physically meaningless solution.

## Anti-roundtrip direction binary

With two or more batteries (or two or more EV chargers), each device's own `mode[t]` binary (see above) only rules out that device charging and discharging in the same step — it says nothing about two different devices choosing opposite directions in the same step (one charges while another discharges). Because each device's efficiency and wear cost is paid independently, such a roundtrip always delivers less net stored energy than the alternative (both idle, or only one charging). The objective's efficiency and wear terms already penalise this economically, but under edge-case numeric conditions (e.g. a degenerate LP where several solutions tie on cost) the solver can still produce a roundtripping schedule.

`mimirheim/core/model_builder.py` closes this gap directly: when two or more devices of a type that implements `SharesDirection` are present, such as two batteries, it creates one shared `shared_mode[t]` binary per step (before calling `add_variables`, so no device creates its own per-device copy alongside it) and hands it to each of them via `set_external_mode`. All batteries then share the same charge/discharge direction at each step, ruling out the roundtrip by construction rather than relying on the objective to make it unattractive. The same binary is created for EV chargers when two or more are configured, but it only binds chargers with V2H.

**A vehicle without V2H is exempt.** It ignores the shared binary, so it may charge while a V2H vehicle discharges. Such a transfer can lower the bill, for example when the vehicle must leave during expensive hours and the other one was charged cheaply. Handing it the binary anyway is harmless, and it spares `build_and_solve` a separate case. V2H vehicles never move in opposite directions among themselves.

With only one battery (or one EV) present, this is unnecessary: there is no second device to roundtrip against, so the per-device `mode[t]` created by `add_variables` is used unchanged. The added cost is one binary variable per time step per device group — negligible at residential MILP scale.

## Idle-state binary (`active[t]`)

Battery and EV support an optional minimum operating power floor per direction (`min_charge_kw`, `min_discharge_kw`): hardware such as a DC-coupled inverter with a minimum PWM duty cycle cannot safely run below a threshold, so the floor expresses "run at or above this power, or do not run at all".

`mode[t]` (the charge/discharge direction binary) cannot express this alone when both floors are configured. `mode[t]` is binary and selects a direction, not an activity level: gating the charge floor on `mode[t]` and the discharge floor on `(1 - mode[t])` leaves no value of `mode[t]` under which the device can sit still — idling becomes infeasible and the device is forced to cycle on every step regardless of price.

`active[t]` supplies the missing third state: `active[t] = 0` holds the device at rest; `active[t] = 1` permits it to run in the direction `mode[t]` selects and arms whichever floor applies to that direction. With `active[t]` present, four states are reachable per step: idle, charge at or above `min_charge_kw`, discharge at or above `min_discharge_kw`, and an unfloored direction is still free down to zero. The constraint shape is:

```
charge_ac    ≤ max_charge_kw    × active[t]
discharge_ac ≤ max_discharge_kw × active[t]
charge_ac    ≥ min_charge_kw    × (mode[t] + active[t] - 1)
discharge_ac ≥ min_discharge_kw × (active[t] - mode[t])
```

The first two force both directions to zero when at rest (without them the solver could set `active[t] = 0` and still charge, escaping the floor entirely). The last two are Big-M floors: the right-hand side is only positive in the one mode/active combination each floor applies to, and zero or negative — hence slack — in every other combination.

**When `active[t]` is not created.** With at most one floor configured, the unfloored direction can always be driven to zero, so idling is already reachable through `mode[t]` alone and no extra binary is needed — this keeps the common case (no floors configured) variable-free.

**Why a shared `mode[t]` changes the requirement.** The reasoning above assumes a device owns its `mode[t]`. Once several devices share one direction binary (the anti-roundtrip binary above), a neighbour that wants to charge sets `mode[t] = 1` for everyone, and a device with only `min_charge_kw` set is then forced to charge whether or not it has headroom — one device at capacity would make the entire charging direction infeasible for the group, the opposite of what sharing is for. So when the mode is shared, either floor alone is enough to require `active[t]`, not just both together.

This applies identically to `Battery` (`mimirheim/devices/battery.py`) and `EvDevice` (`mimirheim/devices/ev.py`). `HybridInverterDevice` uses the same binary, created only when both floors are configured, because it never shares its `mode[t]`.

## Piecewise efficiency (battery and EV)

A single efficiency constant `η` cannot model the real behaviour of batteries and EV chargers, where efficiency varies with operating power. mimirheim uses piecewise linear segments to approximate the efficiency curve while keeping the model fully linear.

Each charge and discharge direction is split into segments, each with its own efficiency:

```python
class EfficiencySegment(BaseModel):
    power_max_kw: float = Field(gt=0)
    efficiency: float = Field(gt=0, le=1.0)
```

In config:

```yaml
batteries:
  battery_main:
    capacity_kwh: 10.0
    charge_segments:
      - { power_max_kw: 1.5, efficiency: 0.90 }
      - { power_max_kw: 1.0, efficiency: 0.95 }   # up to 2.5 kW total
    discharge_segments:
      - { power_max_kw: 2.5, efficiency: 0.95 }
```

For each direction the total power is the sum of the segment variables, each bounded by its segment's `power_max_kw`. Each efficiency is one-way: it applies to its own direction, so the round-trip efficiency is the charge efficiency times the discharge efficiency. The SOC update uses per-segment efficiency:

```
charge_seg[t, i]    ∈ [0, segment_i.power_max_kw]
total_charge[t]      = Σ_i charge_seg[t, i]
energy_stored[t]     = Σ_i segment_i.efficiency × charge_seg[t, i] × dt

discharge_seg[t, i] ∈ [0, segment_i.power_max_kw]
total_discharge[t]   = Σ_i discharge_seg[t, i]
energy_drawn[t]      = Σ_i (1 / segment_i.efficiency) × discharge_seg[t, i] × dt

soc[t] = soc[t−1] + energy_stored[t] − energy_drawn[t]
```

All constraints remain linear. The solver fills lower-efficiency segments first when the efficiency ordering is monotone — no binary variables are needed to enforce segment order for a concave efficiency curve. If the curve is not concave (e.g. efficiency dips in the middle), binary activation variables can be added per segment, but this is not expected for v1 batteries.

The same segment structure applies to EV charging. EV discharging (V2H) uses discharge segments if the hardware supports it; otherwise `discharge_segments` is empty.

**Segment count guidance:** 2–3 segments per direction is sufficient for most residential hardware. More segments increase binary count and solve time without meaningful accuracy gain.

**Single segment = power limit with flat efficiency.** A device with a hardware power cap but no known efficiency curve is expressed as one segment: `{ power_max_kw: 5.0, efficiency: 0.95 }`. The segment variable is bounded `∈ [0, 5.0]`, which is the power constraint. There is no separate `max_charge_kw` field — the sum of all segment `power_max_kw` values is the maximum power for that direction. This also covers infrastructure limits: if a grid connection caps EV charging at 7.4 kW, that is expressed as the segment bound, not a separate constraint elsewhere.

## Wear cost in objective terms

Battery and EV degradation is modelled as a per-kWh throughput cost added to the objective. This prevents the solver from cycling the battery aggressively to exploit small price spreads that do not justify the wear:

```
objective_terms(t)  =  +wear_cost_eur_per_kwh × (total_charge[t] + total_discharge[t]) × dt
```

`wear_cost_eur_per_kwh` is a config field on `BatteryConfig` and `EvConfig`. The term is added to the minimisation objective, so a positive value discourages cycling. Setting it to zero disables wear modelling. A typical value for a lithium battery is 0.02–0.05 €/kWh throughput. The correct value depends on the battery's cycle life warranty and replacement cost, so it is left to the user to configure. Both directions count, so a full cycle counts the capacity twice: the calculated value is the replacement cost divided by twice the number of cycles times the capacity. That is an upper limit, because ageing without use does not depend on the schedule.

`HybridInverterConfig` has the same field, and its term counts the battery on the DC bus:

```
objective_terms(t)  =  +wear_cost_eur_per_kwh × (bat_charge_dc[t] + bat_discharge_dc[t]) × dt
```

It must not count the AC power of the inverter. `dc_to_ac[t]` includes panel power that goes straight to the house or the grid, so a wear cost above the export price would make the solver curtail the panels, and storing solar energy would cost no more wear than exporting it at once. Everything that comes in from the AC side goes into the battery, so moving energy through the battery always costs wear, twice per round trip. ADR 0005 records the decision.

## Units of the objective

The objective is in EUR/h. Energy cost enters it as price times power (EUR/kWh × kW) for each step, without the step length `dt`. Every other term must be on the same scale, or it weighs too much or too little against energy prices:

- **Device costs.** `device.objective_terms(t)` returns EUR for the step, so a device can be understood on its own. `ObjectiveBuilder._device_cost_terms` divides it by `dt`. This covers wear costs and the low-SOC penalty of every device type.
- **PV tie-break terms.** They pass through the same conversion. They are not costs, and at about 1e-6 they stay far below any price.
- **Terminal SOC value.** `ObjectiveBuilder._terminal_soc_terms` divides the average import price by `dt`, and multiplies it by `StoredEnergy.output_efficiency`.

**Stored energy counts after losses.** A kWh in the cells saves only `output_efficiency` kWh of import, so the objective gives it `avg_import_price × output_efficiency`. `soc_credit_eur` uses the same value, so the objective equals the reported net cost plus wear, penalties and confidence, apart from a constant and the value of heat. Before, the objective used the full price and stored panel power that was worth more when used at once. The consequences:

- A store serves the house whenever the import price is above the average of the horizon. Before, it had to be above the average divided by the efficiency.
- At a constant price, using and keeping stored energy are worth the same. Without `wear_cost_eur_per_kwh` the solver may choose either. Where segments or a curve have different efficiencies, it does use the store, at its most efficient power, because the value is based on the average efficiency. A wear cost or `min_dispatch_gain_eur` prevents such cycles.

Before this conversion existed for device costs, they counted at a quarter of their configured value: a device term that includes `dt` looks correct in isolation, and so does the energy term that leaves it out. `tests/unit/test_device_cost_units.py` checks both sides together.

## Vendor capability flags

`BatteryConfig` and `EvConfig` each carry a `capabilities` sub-object with flags that document hardware behaviour. These do **not** affect the solver model. `zero_exchange` and `loadbalance` control how mimirheim post-processes and publishes the schedule; `staged_power` currently has no effect.

```yaml
batteries:
  battery_main:
    capabilities:
      staged_power: false    # accepted, but currently has no effect
      zero_exchange: false   # true = inverter has a boolean closed-loop zero-exchange register
    outputs:
      exchange_mode: null    # MQTT topic, derived when null; published when zero_exchange is true
```

- **`staged_power: true`** states that the hardware only accepts discrete power values. No code reads this flag: the solver produces continuous-valued schedules and mimirheim publishes them without rounding.
- **`zero_exchange: true`** (battery, EV) / **`zero_export: true`** (PV) — the inverter or charger has a boolean closed-loop mode register. When set to `true`, the hardware uses its own current transformers to continuously prevent grid exchange (or export, for PV) until the flag is cleared. mimirheim publishes `"true"` or `"false"` to `outputs.exchange_mode` (or `outputs.zero_export_mode` for PV) once per solve cycle. The hardware performs all real-time enforcement autonomously.
- **EV `loadbalance: true`** — the EVSE supports autonomous excess-PV following. When `loadbalance_active=True` is asserted, the charger measures net grid current and clamps charge power to available PV surplus. mimirheim still publishes the planned power on the charger's setpoint topic while this mode is active, as it does for every device.

Only one device may hold the closed-loop enforcer role per time step. The arbitration engine in `mimirheim/core/control_arbitration.py` selects the enforcer and sets `DeviceSetpoint.zero_exchange_active` accordingly (see the Arbitration engine section below).

## ObjectiveBuilder

A single `ObjectiveBuilder` class translates the `strategy` field from `SolveBundle` into the MIP objective expression for the schedule.

```python
# mimirheim/core/objective.py
class ObjectiveBuilder:
    def add_hard_cap_constraints(self, ctx: ModelContext, grid: Grid, config: MimirheimConfig) -> None: ...
    def build(self, ctx, devices, grid, bundle, config) -> float: ...   # returns the solver budget left
```

`build()` returns the wall-clock budget remaining for the caller's solve, because a lexicographic strategy spends part of it internally.

One other component installs an objective and solves: `_probe_care_targets` in `model_builder.py`, which runs before `build()` on cycles where a battery full-charge target is due. It minimises the gap to each due battery's target — a feasibility question with no economics in it — purely to find a step the target can be pinned to, then hands the model back untouched apart from that constraint. `add_hard_cap_constraints` is public and idempotent so the probe can guarantee the grid caps are in place before it solves.

Internally it branches on `bundle.strategy`:

- **`minimize_cost`** — weighted objective dominated by `confidence[t] × (import_price[t] × import[t] − export_price[t] × export[t])`.
- **`minimize_consumption`** — lexicographic two-solve: first minimise total grid import (Phase 1), then minimise full net cost subject to the import bound found in Phase 1 (Phase 2). Phase 2 uses the same objective as `minimize_cost`, so export revenue and device wear are still optimised within the import constraint. If Phase 1 finds no solution there is no bound to lock and no variable values to read, so the lock is skipped, Phase 2 solves for cost alone, and `SolveResult.strategy_degraded` is set. The same flag is set when Phase 1 returns a time-limited incumbent: the lock is applied, but to an achievable volume rather than a proven minimum. If Phase 2 finds no solution, `build_and_solve` uses the plan of Phase 1, which meets every constraint, and sets the flag too. In each case the schedule is published under the requested strategy name, and the flag is what says the strategy's guarantee was not delivered.
- **`balanced`** — weighted combination of cost and self-sufficiency terms using `balanced_weights` from config.

All three modes add:
- Device cost terms from `device.objective_terms(t) / dt` for each device
- Import/export hard cap enforcement from `constraints.max_import_kw` / `constraints.max_export_kw` (added as constraints, not objective terms)
- Confidence weighting: the price terms for grid import and export are multiplied by `bundle.horizon_confidence[t]`. Device cost terms are not.

`build_and_solve()` may therefore call the solver more than once: the `minimize_consumption` phase 1, and the full-charge probe on cycles where a target is due. Both are hidden behind the same signature — callers see one call and one `SolveResult` — and both take their time from `solver.time_limit_seconds` rather than adding to it.

## Power balance constraint

The power balance is the central constraint that couples all devices. It is assembled inside `build_and_solve()` after all devices have added their variables — not inside any device or in a separate class:

```python
for t in ctx.T:
    ctx.solver.add_constraint(
        sum(d.net_power(t) for d in devices) + grid.net_power(t) == 0
    )
```

This enforces that at every time step, total production equals total consumption. PV and discharging batteries contribute positive `net_power`; loads and charging devices contribute negative. The grid variable absorbs any imbalance within its configured limits. If no feasible balance exists (e.g. load exceeds all generation plus import limit), the solve returns `infeasible`.

## Thermal boiler and DHW tank dynamics

`ThermalBoilerDevice` and the DHW portion of `CombiHeatPumpDevice` use the same tank model. Tank temperature at the end of each step is a decision variable, kept within the configured limits:

```
min_temp_c <= T_tank[t] <= setpoint_c
```

These are explicit hard constraints, with both limits rounded to a temperature that the tank can reach (see "Which temperatures a tank can reach"). The variable's own bounds are 5 degrees wider on both sides, as slack for numerical noise. A tank that is measured outside its limits returns to them first, see "Recovery from outside a range".

Let $V$ be the tank volume in litres (`volume_liters`), $c_p = 0.001163$ kWh/(litre·K) the specific heat of water (`WATER_KWH_PER_LITRE_K`), and $r$ the cooling rate in K/h (`cooling_rate_k_per_hour`):

$$T_{tank}[t] = T_{tank}[t-1] - r \cdot \Delta t + \frac{P_{elec} \cdot cop \cdot \Delta t}{V \cdot c_p} \cdot on[t]$$

Cooling is a constant rate. It covers standing losses and typical hot water use, and does not depend on the tank or ambient temperature. The initial condition uses `current_temp_c` from the MQTT sensor reading.

The binary `on[t]` is `heater_on[t]` in the boiler, with `cop` 1.0 for a resistive element or higher for a hot water heat pump. In the combi heat pump it is `dhw_mode[t]`, with `cop_dhw`. When `min_run_steps > 1`, a minimum run requires at least that many consecutive steps once switched on, which prevents short cycling within one plan. See "Minimum run".

## Which temperatures a tank can reach

The heater is on or off for whole steps, so at the end of step $t$ the tank is at `current_temp_c` minus the cooling so far, plus a whole number of steps of heat. Only a few temperatures between `min_temp_c` and `setpoint_c` are left. `reachable_tank_range` returns the lowest and the highest of them for every step, and the constraints use these instead of the configured limits. A temperature between the configured limit and the rounded one cannot occur, so exactly the same schedules are allowed.

The solver needs this. It starts by letting the heater run at any fraction of its power. With the configured limits that relaxed plan keeps the tank just above `min_temp_c` with a little heat in every cheap step, and nothing tells the solver that a real plan needs a whole step of heat by a certain time. With many almost equal prices and 288 steps it then searched for a minute without finding any schedule. With the rounded limits even the relaxed plan must have delivered one, two, three whole steps of heat by the time a real plan must, and the solver finds the best schedule for a boiler of 200 litres in about a second.

## Minimum run

`add_min_run` in `mimirheim/devices/minimum_run.py` keeps a boiler, a space heating heat pump or a combi heat pump on for at least `min_run_steps` steps once it starts.

**The end of the horizon may cut a run short**, for every device with a minimum run. A run may start in the last steps, where fewer than `min_run_steps` remain. That part of the plan is never executed: a later solve, with a longer view, plans it again. Forbidding late starts would only take choices away, and could make a demand that needs those last steps infeasible.

**Known limitation: a run in progress is not protected.** mimirheim has no input that says a device is already running. Every solve treats step 0 as if the device was off before it. A solve can therefore stop a device that started in an earlier solve and has not reached its minimum, and a device that keeps running must again be planned for the full minimum from step 0. Protecting a run in progress would need a new input, which changes the MQTT contract. Until then, a compressor needs its own protection against short cycles.

**A full tank may end a run early.** One minimum run can heat a tank by more than its whole range: an hour at 5 kW of heat warms 200 litres by about 21 C. The minimum run and `setpoint_c` cannot both hold then, and the minimum run gives way. For the boiler and the combi heat pump, a run shorter than `min_run_steps` may end at the start of step $t$ only when nothing can take the heat of step $t$:

- **The tank is full:** one more step of heat would take it above `setpoint_c`.
- **For a combi heat pump, the house has no use for heat either.** Without a building model, the steps before $t$ have delivered all of `heat_needed_kwh`. With one, a step of heat would take the room above `comfort_max_c`.

A plan is therefore never forced into a minimum run that cannot be completed. While the tank or the house can take heat, the run can continue; when neither can, it may end.

The combi heat pump continues by heating the house because the minimum protects the compressor, which does not care where the heat goes, and because the heat is needed anyway. Two simpler rules were rejected. If a full tank alone could end the run, a unit would make short cycles in winter, when it does not have to. If any heat demand at all kept the run going, a demand of 1 kWh would make the unit heat the house for the rest of every hot water run.

The tank is full before step $t$ when, without heat in step $t$, it still reaches the highest allowed temperature of that step, as described below.

**A space heating heat pump always completes its run.** It passes no conditions to `add_min_run`. A run that does not fit in a warm room therefore has to start later.

**Constraints.** `short_stop[t]` lies between 0 and 1 and must be 1 when a short run ends at $t$. The device stops at $t$ when `on[t-1] - on[t]` is 1. The run was short when it was off `k` steps before $t$, for some `k` up to the minimum, or when the horizon began after that:

```
on[t-1] - on[t] - on[t-k] <= short_stop[t]     for k in 2..min_run_steps, where t-k >= 0
on[t-1] - on[t]           <= short_stop[t]     for t < min_run_steps
value[t] >= least + (when_full[t] - least) * short_stop[t]     for each condition
```

In the last row `value` is the tank temperature, the number of steps in which the house was heated, or the part of the room temperature that is left after one step. `least` is the lowest value it can have, so the row asks nothing when `short_stop[t]` is 0. `short_stop` does not have to be a binary: the first two rows already make it 1 when it matters, and 0 is always allowed otherwise.

Without conditions `short_stop[t]` is not a variable but the constant 0, so no run can end early. Step 0 needs no rows of its own: the second row covers a run that starts there.

## Space heating heat pump model

`SpaceHeatingDevice` supports two modes. `SpaceHeatingConfig` has no mode field: exactly one of `stages`, or `elec_power_kw` with `cop`, must be configured, and that selects the mode.

- **On/off** (`elec_power_kw` and `cop`): `hp_on[t] ∈ {0, 1}`. Heat output at step $t$ is `hp_on[t] * elec_power_kw * cop`.
- **Power stages** (`stages`, SOS2): each stage is an operating point with `elec_kw` and `cop`; the first is the off point with `elec_kw: 0.0`. One weight variable per stage and step, with the weights summing to 1 and at most two adjacent weights non-zero, places the operating point on the line between two adjacent stages. The binary emulation of SOS2 is described in section 2. `hp_on[t]` equals the sum of the weights above the off stage. Because it is binary, the heat pump cannot run between off and its lowest stage, and the minimum run length acts on it. These constraints apply with and without a building thermal model.

`min_run_steps` applies in both modes.

**Degree-days path (no BTM):** When `building_thermal` is not configured, a single hard constraint requires the total heat delivered over the horizon to meet the demand `heat_needed_kwh`:

```
Σ_t hp_heat[t] * dt >= heat_needed_kwh
```

The solver chooses when to heat, not whether to. A demand above what the heat pump can deliver within the horizon is lowered to that, with a warning in the log, see "Recovery from outside a range".

When `heat_needed_kwh == 0.0` and no BTM is configured, `hp_on[t] == 0` holds the heat pump off at every step. Cost alone would not do that: at a negative price, running earns money.

**BTM path:** See the Building thermal model section below. `heat_needed_kwh` is ignored, also when it is zero.

## Combi heat pump model

`CombiHeatPumpDevice` operates in one of three states per time step: DHW mode, SH mode, or idle. A mutual exclusion constraint ensures at most one mode is active:

```
dhw_mode[t] + sh_mode[t] <= 1,    dhw_mode[t], sh_mode[t] ∈ {0, 1}
hp_on[t] == dhw_mode[t] + sh_mode[t]
```

The DHW mode feeds the hot-water tank (same dynamics as `ThermalBoilerDevice`). The SH mode delivers space heating power `sh_mode[t] * elec_power_kw * cop_sh` kW of thermal output.

The minimum run length applies to `hp_on[t]`, so a switch between DHW and SH mode counts as one continuous run. It may end early when neither the tank nor the house can take more heat. See "Minimum run".

When `building_thermal` is not configured, the SH mode power must satisfy the aggregate demand `heat_needed_kwh` over the horizon (same as the space heating HP degree-days constraint). When that demand is zero, `sh_mode[t] == 0` at every step, so the house is not heated at any price; the tank still can be. When `building_thermal` is configured, the BTM replaces the degree-days constraint for the SH portion.

## Building thermal model (BTM)

The BTM is an optional feature on `SpaceHeatingDevice` and `CombiHeatPumpDevice`. It replaces the degree-days demand constraint with explicit indoor temperature tracking. The primary motivation is enabling pre-heating: storing heat in the building fabric during cheap-electricity periods and reducing HP operation during expensive periods, without violating indoor comfort.

**Physical model.** The building is treated as a single lumped thermal mass $C$ (kWh/K) exchanging heat with the outdoor environment via a heat loss coefficient $L$ (kW/K). The first-order discrete ODE is:

$$T_{in}[t] = T_{in}[t-1] + \frac{\Delta t}{C} \left( P_{heat}[t] - L \cdot (T_{in}[t-1] - T_{out}[t]) \right)$$

Rearranging for the solver (all decision variables on the left):

$$T_{in}[t] - \alpha \cdot T_{in}[t-1] - \frac{\Delta t}{C} \cdot P_{heat}[t] = \beta_{out} \cdot T_{out}[t]$$

where $\alpha = 1 - \Delta t \cdot L / C$ and $\beta_{out} = \Delta t \cdot L / C$.

For $t = 0$, $T_{in}[t-1]$ is the measured `current_indoor_temp_c` (a constant, not a variable):

$$T_{in}[0] - \frac{\Delta t}{C} \cdot P_{heat}[0] = \alpha \cdot T_{in,0} + \beta_{out} \cdot T_{out}[0]$$

**Comfort bounds.** The variable `T_indoor[t]` is bounded at declaration:

```
T_indoor[t] ∈ [comfort_min_c, comfort_max_c]
```

These are hard bounds in the solver, not soft constraints. A room that is measured outside the band returns to it first, see "Recovery from outside a range". If a room starts inside the band and cannot physically be kept there (e.g. the outdoor forecast is extremely cold and `elec_power_kw` is insufficient), the solve returns infeasible. The operator must either widen the comfort band or increase HP capacity.

**Linearity.** The BTM introduces no bilinear or non-linear terms. `P_heat[t]` is itself a linear expression in existing HP variables (binary × affine, or SOS2), and the ODE coefficients $\alpha$, $\beta_{out}$, $\Delta t / C$ are all scalar constants computed before the model is built. The BTM adds exactly $H$ continuous variables and $H$ equality constraints.

**Outdoor forecast format.** The `outdoor_temp_forecast_c` list is already at 15-minute resolution — one value per solver step. No resampling is applied. If the list is shorter than the active horizon, `add_constraints()` raises `ValueError` with the device name, which the solve loop catches and logs before skipping the solve.

## Recovery from outside a range

A measured state can lie outside its configured range: a tank above its setpoint, a room colder than its comfort band, a battery below `min_soc_kwh`. No schedule can have it back inside at the end of the first step, so with only the normal limits the whole house would get no schedule. `mimirheim/core/recovery.py` handles this for tanks, rooms, batteries, hybrid inverters and connected EVs, and for a heat demand that is out of reach. README, "Measured states outside their range", describes the behaviour.

**A start inside the range changes nothing.** The model then has no extra variables or constraints, so the limits are hard and the solve takes as long as before.

**Two states.** A device keeps its normal variables and limits, called `within[t]` here. For a start below the range, the real state is an expression:

```
real[t] = within[t] - unavoidable_t - late[t]
```

For a start above the range both terms are added. The dynamics, the terminal value and the published SOC use the real state. While the device recovers, `within[t]` is the nearest limit. The derating lines and the low-SOC penalty use `within[t]`, because outside the range a derating line would give a negative ceiling.

- `unavoidable_t` is a number, not a decision: how far outside the range the state still is at the end of step $t$ when the device does its best from the start. Its best is full power, or for a tank or room that is too warm no power at all. It is zero from the step in which the device can be back, so from there on the limit is hard.
- `late[t] >= 0` is a variable: how much further outside the state is because the rest of the house is in the way. Examples are a connection that cannot carry the device, or two batteries that share a direction and must recover in opposite ones. A heater that only has to stay off can always do its best, so there it is left out.

**The probe.** `settle_shortfalls` solves the model once for the smallest total of all `late[t]`, in kWh, before the full-charge probe and before any costs. It then fixes every `late[t]` at the value found. The costs therefore cannot trade recovery for money, and no penalty weight had to be chosen. The total is usually zero, and then the 0.5 percent gap of the solver plays no part. The probe gets a tenth of the time budget. A penalty in the objective was not used: it would need a weight above any price, and `minimize_consumption` has no prices in its first phase.

**A tank** can only reach certain temperatures. `reachable_tank_range` allows a tank that starts above `setpoint_c` its unheated temperature until heat fits again, and a tank that starts below `min_temp_c` the temperature that it has when it is heated in every step. A tank above its setpoint counts as full, so it may end a short run.

**Demand out of reach.** `reachable_demand` lowers `heat_needed_kwh` to what the heat pump can deliver on its own and logs a warning. For a combined heat pump, that is every step that hot water does not need, when the tank is heated as late as its minimum temperature allows. No schedule leaves more steps for the house. A `missing` variable, settled by the same probe, covers a connection that cannot carry that.

A demand that the heat pump itself could meet, but the connection cannot, still makes the solve infeasible, like the departure target of an EV.

**The minimum dispatch gain** does not replace the schedule by an idle one while a battery, hybrid inverter or EV has to recover.

## Full-charge target probe (two-phase witness solve)

`_probe_care_targets` in `mimirheim/core/model_builder.py` decides, on the cycles where a battery's periodic full-charge policy (`soc_ratchet`, see README.md's "Periodic full charge" section for the user-facing behaviour) is due, which step and SOC value to pin as a hard constraint. This section covers the two algorithmic choices behind that function that are not part of the user-facing behaviour: why it asks the solver rather than computing reachability directly, and why it minimises a *sum of per-battery gaps* rather than total stored energy.

**Why ask the solver.** Whether a battery can reach a given SOC by a given step depends on charge derating, the minimum charge power, a piecewise (and possibly non-monotonic) efficiency curve, the load, the import limit, and every other device sharing the connection, all at once. This cannot be estimated accurately outside the solver — an earlier version of this feature tried to do so directly and was repeatedly wrong in both directions across several review rounds. Instead, the function solves the model once with an objective that has no economics in it: minimise the total SOC gap between each due battery and its own target across the horizon. The added gap variables do not restrict the feasible set, so this probe is feasible whenever the model itself is. The resulting trajectory is a **witness**: every target imposed afterwards is one the witness already satisfies, which is what guarantees the policy can never make the real solve infeasible.

**Why sum of per-battery gaps, not total stored energy.** An objective of maximising `Σ soc` across all batteries would reward topping up an already-efficient battery past its own target before charging a less efficient one at all — a jointly optimal trajectory could then leave one battery short even when a trajectory satisfying both exists. Summing each battery's own shortfall avoids this: a kWh only counts toward the objective while that specific battery is below its own target, so there is no incentive to over-fill one at another's expense.

**Known under-enforcement cases.** The gap-sum objective can still prefer a trajectory that never reaches a target that is in fact reachable, in two situations: a battery that hovers just below the threshold for many steps can score better than one that touches it once and is then forced back down; and with two batteries, refilling an already-satisfied one can shave more off the total gap than lifting the other to its own threshold. In both cases the function reduces the enforced target to what the witness actually achieved, which is a strictly correct floor (never infeasible), but understates what was achievable. This is a bounded, self-correcting loss — the next cycle's probe retries with fresh state — rather than a proven optimum. The alternative that avoids it (a binary per battery per step asking "can it reach the target at *some* step") is a disjunction, not a sum, and would add one binary variable per battery per step to answer a question that only matters on the rare cycles a charge is due.

**A target of 0.** When the probe is optimal and the best charge in the witness is 0, the target is reported as 0 rather than left empty, because an empty target means that the probe did not settle the question. The three fields `enforced_target_kwh`, `enforced_step` and `enforced_hold_steps` are then set together, as for any other target. No constraint is added, since `soc[t]` is never below 0. The minimum dispatch gain check and arbitration ignore the target. A battery with `min_soc_kwh` above 0 that cannot charge does not get 0: the best charge in its witness is at least that minimum, and that is what is imposed.

The gap variables exist only for this probe solve and are never added to the economic objective, so they cannot be outbid by a priced preference from any strategy. `_CARE_EPS_KWH` is a small tolerance applied when comparing the witness SOC to the target: CBC returns values a few ULPs off the true optimum, so without it a target sitting exactly on the SOC variable's upper bound could fall into the "unreached" branch on every cycle.

## SOC ratchet floor clamp

The `soc_ratchet` policy's dynamic minimum SOC (see README.md's "Periodic full charge (`soc_ratchet`)" section for the user-facing behaviour) is applied in `Battery._add_care_constraints` as `soc[t] >= min(plan.floor_kwh, inputs.soc_kwh)` for every step, rather than `soc[t] >= plan.floor_kwh` directly.

The `min` matters: a floor that has just stepped up will often sit above the current SOC, because the step is precisely what happens when the battery has been sitting low. An unconditional `soc[t] >= floor` would then be infeasible at `t=0` (SOC cannot jump), losing the whole schedule to protect a policy about cell balancing. Clamping to the current SOC instead reproduces the hardware behaviour: an inverter with a floor above the current SOC does not teleport the battery, it simply stops discharging further.

**Known limitation.** The clamp is one constant for the whole horizon, so a battery starting below the floor may charge above it and then discharge back down to where it started — real hardware would hold the floor once reached. Expressing "once above, stay above" needs either a binary per step (solve-time cost on every battery, every cycle) or a forced charge ramp (buys energy without consulting prices). Neither is used; the full-charge target (see "Full-charge target probe" above) is what actually forces the charge, so the gap this leaves is bounded — the battery cannot end up worse off than it started, and the balance charge still happens on schedule.

## Power derating near SOC extremes

`Battery` supports two optional linear derating regions, configured via `reduce_charge_above_soc_kwh`/`reduce_charge_min_kw` and `reduce_discharge_below_soc_kwh`/`reduce_discharge_min_kw`. They model real inverter behaviour: charge power is reduced as the battery approaches full capacity, and discharge power is reduced as it approaches minimum SOC, both approximately linearly in SOC.

Each region is a two-point linear function rearranged into LP form. For charge derating, the two points are `(soc = reduce_charge_above_soc_kwh, power = max_charge_kw)` and `(soc = capacity_kwh, power = reduce_charge_min_kw)`, giving slope `slope_c = (reduce_charge_min_kw - max_charge_kw) / (capacity_kwh - reduce_charge_above_soc_kwh)` (always negative, since min < max and the denominator is positive). Rearranged:

```
charge_total[t] - slope_c * soc_prev <= max_charge_kw - slope_c * reduce_charge_above_soc_kwh
```

Discharge derating is the mirror image, with slope `slope_d = (reduce_discharge_min_kw - max_discharge_kw) / (reduce_discharge_below_soc_kwh - min_soc_kwh)`.

Both constraints are safe to add unconditionally: outside the derated region the right-hand side exceeds the segment-bound maximum power, so the constraint is slack and has no effect. Both are evaluated against the **start-of-step** SOC (`soc_prev`, i.e. `soc[t-1]` or the initial reading at `t=0`), because that is what a real inverter observes when deciding how much power to allow for the step. Using the end-of-step SOC (`soc[t]`) would create a circular dependency between the power decision and the resulting SOC — still linear and solvable, but not physically what the inverter does.

## EV charge derating

`EvConfig` accepts the same `reduce_charge_above_soc_kwh`/`reduce_charge_min_kw` pair as `BatteryConfig`. The ceiling line is built by `charge_ceiling_line` in `mimirheim/devices/derating.py`, as for the battery, from the two points `(reduce_charge_above_soc_kwh, sum of charge_segments power_max_kw)` and `(capacity_kwh, reduce_charge_min_kw)`. The constraint has the same form as the battery's (see "Power derating near SOC extremes") and is evaluated against start-of-step SOC. The deliverability clamp for the departure target uses the same line through `max_charge_energy_kwh`, stepping the SOC with the solver's per-step bound and filling segments highest-efficiency first, so a clamped target is exactly reachable (see "Departure target and minimum charge power" below).

**Delivered power versus setpoint.** `charge_seg[t, i]` is the delivered power: what the vehicle draws. It is bounded by the ceiling line and drives the SOC balance, the power balance and the wear cost. The setpoint published to the EVSE is computed after the solve in the publisher as `max(delivered, min_charge_kw)` when `delivered` exceeds a small tolerance, and 0 otherwise. No solver variable represents it, because it drives nothing physical. Without derating the two coincide.

**Known limitation: start-of-step optimism.** The ceiling is evaluated at start-of-step SOC and steps are 15 minutes, so the model lets the vehicle charge at the higher power for a whole step even as its SOC climbs into the taper. A steep taper is therefore modelled somewhat optimistically (roughly a third too short for the Nissan Leaf sessions that motivated the feature). Parameters should be fitted with that in mind. End-of-step SOC would create a circular dependency between power and SOC and is not used.

**Calibration.** The taper ends at `capacity_kwh`, so `capacity_kwh` should be the SOC at which charging actually stops, not the nominal pack size.

### EV charge derating floor relaxation

When `min_charge_kw` is set, the solver requires `delivered >= min_charge_kw` while charging. In the derated zone the ceiling falls below `min_charge_kw`, and a vehicle can keep charging below it while the EVSE stays at its minimum current. The unrelaxed floor would make the model infeasible there, so it is relaxed in that zone only.

The relaxation is added only when derating and `min_charge_kw` are both set and `min_charge_kw > reduce_charge_min_kw`; otherwise the ceiling never falls below the floor. `derate_floor_relaxed[t]` is a binary that is 1 when the start-of-step SOC is at or above `soc_break`, the SOC at which the ceiling line crosses `min_charge_kw`: `soc_break = (min_charge_kw - rhs_c) / slope_c`. Two Big-M constraints link it to the SOC:

```
soc_prev - soc_break <= big_m * relaxed[t]
soc_break - soc_prev <= big_m * (1 - relaxed[t])
```

`big_m = capacity_kwh - min_soc_kwh` is the largest possible gap, so the inactive side is always slack. `relaxed[t]` is subtracted from the floor's indicator term (`min_charge_kw * (active[t] - relaxed[t])`, and the analogous V2H form), which removes the floor in the derated zone and leaves it unchanged in the normal zone. Dropping the floor everywhere instead would allow unphysical sub-floor delivered power in the normal zone, which is why the relaxation is region-specific.

### Departure target and minimum charge power

The departure target is a hard lower bound on the SOC at the last step before the departure. A target that the charger cannot reach would leave the whole house without a schedule, so `ReadinessState.snapshot` lowers it first to what `reachable_soc_kwh` in `mimirheim/devices/ev.py` returns.

Charging flat out does not always give the highest SOC. With `min_charge_kw`, a charging step stores at least `min_charge_kw` for one step, through the least efficient segments. A step that would pass `capacity_kwh` cannot be made, so the last bit before full can be unreachable. With a minimum close to the maximum power there are more gaps: at exactly 8 kW without losses, a vehicle at 15 kWh reaches 17 and 19 kWh, but not its capacity of 20 kWh.

The function therefore counts charging steps. A number of steps can be made when they fit below capacity with each step at its least. Each step can then also be made larger, so the highest SOC after that number of steps is the one from charging flat out, up to capacity. Where the taper lies below `min_charge_kw`, the minimum is relaxed (see "EV charge derating floor relaxation") and a step of any size fits, so such a vehicle can always be filled if there is time.

The bound is `soc >= target`, so a gap below capacity does no harm when a higher SOC is still in reach.

**V2H discharge is not counted.** A V2H vehicle could discharge first to make room for a charging step. That needs a load or export to take the energy, and other V2H vehicles must allow the direction. When they do not, a target that depends on it leaves the whole house without a schedule. The maintainer decided on 2026-12-30 that such a vehicle may leave short instead, by at most one charging step at minimum power.

Only the charger is considered. A grid connection that is too small for the target still makes the solve infeasible.

## EV availability gate

`EvDevice.add_constraints` (`mimirheim/devices/ev.py`) forces all charge (and V2H discharge, if configured) variables to zero for every step when `inputs.available` is `False`, and adds no SOC tracking constraint at all for that solve.

Forcing the power variables to zero is the most operationally important constraint on this device: without it, the solver could schedule charge power for a vehicle that is not physically connected. That setpoint would reach the charger hardware and either be ignored (if the charger itself detects no vehicle) or, on hardware that trusts the setpoint, fault.

SOC tracking constraints are omitted entirely, rather than pinned to a fixed value, because the SOC is not a meaningful quantity while the vehicle is away — there is no cell chemistry connected to the model to track. Adding an SOC equality constraint with no valid energy balance behind it (no charger delivering power to source it) would make the model infeasible instead of merely inert.

## Hybrid inverter DC bus power balance

`HybridInverterDevice` (`mimirheim/devices/hybrid_inverter.py`) models a single unit that integrates a PV MPPT input, a battery on the DC bus, and an AC grid connection — the key structural difference from an AC-coupled battery plus a separate PV device. PV can charge the battery directly across the DC bus without any AC round-trip, and both directions of AC/DC conversion share the inverter's own efficiency.

This is expressed as an explicit DC bus balance constraint, in addition to the battery's own charge/discharge Big-M guard (see "Split charge/discharge variables" above, which applies unchanged to `bat_charge_dc[t]`/`bat_discharge_dc[t]`/`mode[t]`):

```
pv_dc[t] + bat_discharge_dc[t] + ac_to_dc[t] * eff_inv
  - bat_charge_dc[t] - dc_to_ac[t] / eff_inv == 0
```

All DC-bus power sources (PV, battery discharge, AC imported and converted to DC) must equal all DC-bus sinks (battery charge, DC consumed to produce the AC export) at every step.

**Inverter direction binary (`inv_mode[t]`).** A single-stage inverter cannot convert AC→DC and DC→AC at the same time. Without a guard, the LP relaxation could do both simultaneously (e.g. to exploit a spread between `ac_to_dc` and `dc_to_ac` bounds), which no physical inverter can do. `inv_mode[t]` gates each direction with the same Big-M pattern as the battery's own `mode[t]`:

```
ac_to_dc[t] ≤ (max_charge_kw / eff_inv)                    × inv_mode[t]
dc_to_ac[t] ≤ (max_discharge_kw + max_pv_kw) × eff_inv × (1 − inv_mode[t])
```

This is a second, independent direction binary from the battery's `mode[t]`: the battery can be charging (`mode[t]=1`) while the inverter is in AC→DC mode supplying that charge from PV and the grid together, or while the inverter is idle on the AC side because PV alone covers the charge — the two binaries are not required to move together.
