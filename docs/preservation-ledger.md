# Preservation ledger

This ledger records what happened to every section of the retired plans (`plans/`) and of `IMPLEMENTATION_DETAILS/`, so that nothing of value is lost when those files are removed. The git tag `plans-archive` marks a commit that contains every plan in its final form; read one with `git show plans-archive:plans/done/<file>`. The tag `implementation-details-archive` does the same for IMPLEMENTATION_DETAILS: `git show implementation-details-archive:IMPLEMENTATION_DETAILS/<file>`. The rows of a removed document stay here as history. It is a record for the maintainer and for the agents that remove the files, not a description of the software.

Check it with `uv run python scripts/check_preservation_ledger.py`. The script fails when a section has no row, and lists the open sections of a group with `--group`. A section key is its heading with the headings above it.

| Outcome | Meaning |
|---|---|
| `open` | Not handled yet. |
| `adr` | The reasons are in the named ADR. |
| `spec` | The rules are in the named spec. |
| `generated` | The content is generated from code. |
| `in-code` | The content is in the code or its tests, at the named location. The location was read. |
| `ticket` | Work that is not built and still matters. The ticket number and title are given, because ticket files are not in git. |
| `obsolete` | Not kept, for the reason given. The maintainer approves these rows before the files are removed. |

Locations are written as a path, optionally followed by `::` and text that occurs in that file.

## core

### plans/done/01_project_scaffold.md

| Section | Outcome | Where or why |
|---|---|---|
| Step 01 — Project scaffold | obsolete | Title without text of its own. |
| References | obsolete | Reading list for finished work, without content of its own. |
| Files to create | obsolete | File list for finished work. |
| Tests first | obsolete | Said that a scaffold needs no unit tests. Finished work. |
| Implementation | obsolete | Heading without text of its own; its subsections have their own rows. |
| Implementation > pyproject.toml | in-code | Current metadata and dependencies: `pyproject.toml::[project]`. The plan's Python 3.11 and highspy entries are outdated. |
| Implementation > __init__.py files | in-code | `mimirheim/__init__.py` |
| Implementation > tests/conftest.py | in-code | `tests/conftest.py` |
| Implementation > .gitignore | obsolete | Every listed entry is in the .gitignore file in the repository root. |
| Acceptance criteria | obsolete | Commands and checks for finished work, all covered by the test suite. |
| Done | obsolete | Instruction to move the plan file. |

### plans/done/02_config_schema.md

| Section | Outcome | Where or why |
|---|---|---|
| Step 02 — Config schema | obsolete | Title without text of its own. |
| References | obsolete | Reading list for finished work, without content of its own. |
| Files to create | obsolete | File list for finished work. |
| Tests first | obsolete | Heading without text of its own; its subsections have their own rows. |
| Tests first > Happy path | in-code | `tests/unit/test_config_schema.py::def test_battery_config_valid` |
| Tests first > Sad path | in-code | `tests/unit/test_config_schema.py::def test_hioo_config_duplicate_device_names_rejected` |
| Implementation | in-code | The rule that unknown fields are rejected is on every model: `mimirheim/config/schema.py::extra="forbid"` |
| Implementation > Models | in-code | `mimirheim/config/schema.py::class MimirheimConfig(BaseModel)`. Fields that the plan had and the schema does not: `staged_control`, `power_kw` with `duration_steps`, and the MQTT prefix `mimirheim`; they were replaced by an unconditional direction binary, `power_profile` and the prefix `mimir`. |
| Implementation > load_config helper | in-code | Replaced by separate broker and full validation: `mimirheim/__main__.py::def _try_load_full_config` |
| Implementation > mimirheim/config/example.yaml | in-code | `mimirheim/config/example.yaml` |
| Acceptance criteria | obsolete | Commands and checks for finished work, all covered by the test suite. |
| Done | obsolete | Instruction to move the plan file. |

### plans/done/03_core_models.md

| Section | Outcome | Where or why |
|---|---|---|
| Step 03 — Core runtime models (SolveBundle and SolveResult) | obsolete | Title without text of its own. |
| References | obsolete | Reading list for finished work, without content of its own. |
| Files to create | obsolete | File list for finished work. |
| Note on SolveBundle fields | in-code | Flat price lists and the solve time are the model: `mimirheim/core/bundle.py::solve_time_utc: datetime` |
| Tests first | obsolete | Heading without text of its own; its subsections have their own rows. |
| Tests first > Happy path | in-code | `tests/unit/test_bundle.py::def test_solve_bundle_valid` |
| Tests first > Sad path | in-code | `tests/unit/test_bundle.py::def test_battery_inputs_negative_soc_rejected`. Two planned rules were dropped on purpose, the five-minute staleness check and the 96-step minimum: `mimirheim/docs/adr/0002-readiness-by-presence-and-coverage.md` |
| Implementation | in-code | `mimirheim/core/bundle.py::class SolveBundle(BaseModel)` |
| Acceptance criteria | obsolete | Commands and checks for finished work, all covered by the test suite. |
| Done | obsolete | Instruction to move the plan file. |

### plans/done/04_solver_backend.md

| Section | Outcome | Where or why |
|---|---|---|
| Step 04 — Solver backend | obsolete | Title without text of its own. |
| References | obsolete | Reading list for finished work, without content of its own. |
| Files to create | obsolete | File list for finished work. |
| Tests first | in-code | The same tests exist for the CBC backend: `tests/unit/test_solver_backend.py::def test_cbc_backend_integer_var` |
| Implementation | obsolete | Heading without text of its own; its subsections have their own rows. |
| Implementation > 1. SolverBackend Protocol | in-code | `mimirheim/core/solver_backend.py::class SolverBackend(Protocol)` |
| Implementation > 2. HiGHSSolverBackend | obsolete | HiGHS was replaced by CBC. The reasons are in `mimirheim/docs/adr/0001-cbc-solver-behind-a-protocol.md`, and the rule that devices do not import the solver library is in the module docstring of `mimirheim/core/solver_backend.py`. |
| Acceptance criteria | obsolete | Commands and checks for finished work, all covered by the test suite. |
| Done | obsolete | Instruction to move the plan file. |

### plans/done/05_model_context.md

| Section | Outcome | Where or why |
|---|---|---|
| Step 05 — ModelContext | obsolete | Title without text of its own. |
| References | obsolete | Reading list for finished work, without content of its own. |
| Files to create | obsolete | File list for finished work. |
| Tests first | in-code | `tests/unit/test_model_context.py::def test_model_context_no_bundle_attribute` |
| Implementation | in-code | `mimirheim/core/context.py::class ModelContext`. The step length no longer depends on the horizon length: `mimirheim/core/steps.py::STEP_HOURS` |
| Acceptance criteria | obsolete | Commands and checks for finished work, all covered by the test suite. |
| Done | obsolete | Instruction to move the plan file. |

### plans/done/06_device_grid.md

| Section | Outcome | Where or why |
|---|---|---|
| Step 06 — Grid device | obsolete | Title without text of its own. |
| References | obsolete | Reading list for finished work, without content of its own. |
| Files to create | obsolete | File list for finished work. |
| Tests first | in-code | `tests/unit/test_grid_constraints.py::def test_grid_net_power_is_import_minus_export` |
| Implementation | in-code | `mimirheim/devices/grid.py::Placing economic terms here would give the Grid device knowledge of` |
| Acceptance criteria | obsolete | Commands and checks for finished work, all covered by the test suite. |
| Done | obsolete | Instruction to move the plan file. |

### plans/done/07_device_battery.md

| Section | Outcome | Where or why |
|---|---|---|
| Step 07 — Battery device | obsolete | Title without text of its own. |
| References | obsolete | Reading list for finished work, without content of its own. |
| Files to create | obsolete | File list for finished work. |
| Tests first | in-code | `tests/unit/test_battery_constraints.py::def test_battery_no_simultaneous_charge_discharge` |
| Implementation | obsolete | Heading without text of its own; its subsections have their own rows. |
| Implementation > Variables (declared in `add_variables`) | in-code | `mimirheim/devices/battery.py::def add_variables` |
| Implementation > Constraints (added in `add_constraints`, receives `BatteryInputs`) | in-code | SOC update and direction guard with the reason for each: `mimirheim/devices/battery.py::simultaneously to exploit any efficiency difference as free energy` |
| Implementation > net_power | in-code | `mimirheim/devices/battery.py::def net_power` |
| Implementation > objective_terms | in-code | `mimirheim/devices/battery.py::def objective_terms` |
| Acceptance criteria | obsolete | Commands and checks for finished work, all covered by the test suite. |
| Done | obsolete | Instruction to move the plan file. |

### plans/done/08_device_pv.md

| Section | Outcome | Where or why |
|---|---|---|
| Step 08 — PV device | obsolete | Title without text of its own. |
| References | obsolete | Reading list for finished work, without content of its own. |
| Files to create | obsolete | File list for finished work. |
| Tests first | in-code | `tests/unit/test_pv_constraints.py::def test_pv_negative_forecast_clipped_to_zero` |
| Implementation | in-code | Fixed forecast mode, including the reason for clipping negative values: `mimirheim/devices/pv.py::Negative values come from sensor noise or calibration drift`. The other modes came later: `mimirheim/docs/adr/0006-one-pv-control-mode-per-array.md` |
| Acceptance criteria | obsolete | Commands and checks for finished work, all covered by the test suite. |
| Done | obsolete | Instruction to move the plan file. |

### plans/done/09_device_ev.md

| Section | Outcome | Where or why |
|---|---|---|
| Step 09 — EV charger device | obsolete | Title without text of its own. |
| References | obsolete | Reading list for finished work, without content of its own. |
| Files to create | obsolete | File list for finished work. |
| Tests first | in-code | `tests/unit/test_ev_constraints.py::def test_ev_reaches_target_soc_within_window` |
| Implementation | in-code | `mimirheim/devices/ev.py::Availability gate`. The planned step conversion for the deadline was off by one and is now a separate function: `mimirheim/core/steps.py::def last_step_by` |
| Acceptance criteria | obsolete | Commands and checks for finished work, all covered by the test suite. |
| Done | obsolete | Instruction to move the plan file. |

### plans/done/10_device_deferrable_load.md

| Section | Outcome | Where or why |
|---|---|---|
| Step 10 — Deferrable load device | obsolete | Title without text of its own. |
| References | obsolete | Reading list for finished work, without content of its own. |
| Files to create | obsolete | File list for finished work. |
| Tests first | in-code | `tests/unit/test_deferrable_load_constraints.py::def test_deferrable_load_runs_at_cheapest_time` |
| Implementation | obsolete | Introduces the implementation steps, which have their own rows. |
| Implementation > Variables (declared in `add_variables`) | in-code | `mimirheim/devices/deferrable_load.py::def add_variables` |
| Implementation > Constraints (added in `add_constraints`, receives `DeferrableWindow \| None`) | in-code | `mimirheim/devices/deferrable_load.py::Exactly one start within the window` |
| Acceptance criteria | obsolete | Commands and checks for finished work, all covered by the test suite. |
| Done | obsolete | Instruction to move the plan file. |

### plans/done/11_device_static_load.md

| Section | Outcome | Where or why |
|---|---|---|
| Step 11 — Static load device | obsolete | Title without text of its own. |
| References | obsolete | Reading list for finished work, without content of its own. |
| Files to create | obsolete | File list for finished work. |
| Tests first | in-code | `tests/unit/test_static_load_constraints.py::def test_static_load_net_power_negative` |
| Implementation | in-code | `mimirheim/devices/static_load.py::Negative because the load consumes power` |
| Acceptance criteria | obsolete | Commands and checks for finished work, all covered by the test suite. |
| Done | obsolete | Instruction to move the plan file. |

### plans/done/12_objective_builder.md

| Section | Outcome | Where or why |
|---|---|---|
| Step 12 — ObjectiveBuilder and confidence helpers | obsolete | Title without text of its own. |
| References | obsolete | Reading list for finished work, without content of its own. |
| Files to create | obsolete | File list for finished work. |
| Tests first | in-code | `tests/unit/test_objective_builder.py::def test_balanced_lies_between_extremes` |
| Implementation | obsolete | Heading without text of its own; its subsections have their own rows. |
| Implementation > mimirheim/core/confidence.py | adr | Prices count as published since ticket 97: `mimirheim/docs/adr/0003-objective-strategies.md::Uncertain prices`. |
| Implementation > mimirheim/core/objective.py | in-code | `mimirheim/core/objective.py::class ObjectiveBuilder` |
| Implementation > mimirheim/core/objective.py > minimize_cost | in-code | `mimirheim/core/objective.py::def _minimize_cost` |
| Implementation > mimirheim/core/objective.py > minimize_consumption | adr | `mimirheim/docs/adr/0003-objective-strategies.md`. The second phase described here was replaced in plan 17. |
| Implementation > mimirheim/core/objective.py > balanced | in-code | `mimirheim/core/objective.py::the normalised weights sum to 1`. The self-sufficiency term is total import, not negated export as planned. |
| Implementation > mimirheim/core/objective.py > Hard cap constraints (all strategies) | in-code | `mimirheim/core/objective.py::def add_hard_cap_constraints` |
| Acceptance criteria | obsolete | Commands and checks for finished work, all covered by the test suite. |
| Done | obsolete | Instruction to move the plan file. |

### plans/done/13_model_builder.md

| Section | Outcome | Where or why |
|---|---|---|
| Step 13 — build_and_solve() and golden file scenarios | obsolete | Title without text of its own. |
| References | obsolete | Reading list for finished work, without content of its own. |
| Files to create | obsolete | File list for finished work. |
| Tests first | obsolete | Heading without text of its own; its subsections have their own rows. |
| Tests first > tests/unit/test_horizon.py | in-code | `tests/unit/test_horizon.py::def test_horizon_length_matches_prices`. The hourly horizon was dropped: every step is 15 minutes, see `mimirheim/core/steps.py::STEP: timedelta`. |
| Tests first > Scenario tests | in-code | `tests/scenarios/test_scenarios.py` |
| Implementation | obsolete | Heading without text of its own; its subsections have their own rows. |
| Implementation > mimirheim/core/model_builder.py | in-code | `mimirheim/core/model_builder.py::def build_and_solve` |
| Implementation > Scenario input files | in-code | `README.md::Battery does not cycle; no economic incentive to do so` |
| Implementation > Golden file workflow | in-code | `CLAUDE.md::Goldens change only after an intended change` |
| Acceptance criteria | obsolete | Commands and checks for finished work, all covered by the test suite. |
| Done | obsolete | Instruction to move the plan file. |

### plans/done/14_readiness.md

| Section | Outcome | Where or why |
|---|---|---|
| Step 14 — ReadinessState | obsolete | Title without text of its own. |
| References | obsolete | Reading list for finished work, without content of its own. |
| Files to create | obsolete | File list for finished work. |
| Tests first | in-code | `tests/unit/test_readiness.py::def test_readiness_is_thread_safe`. The two staleness tests went away with the rule, see the row on staleness. |
| Implementation | in-code | `mimirheim/core/readiness.py::class ReadinessState` |
| Implementation > Internal state | in-code | `mimirheim/core/readiness.py::is held only long enough to update or read` |
| Implementation > Strategy handling | in-code | `tests/unit/test_readiness.py::def test_readiness_strategy_defaults_to_minimize_cost` |
| Implementation > Staleness | adr | The five-minute window was dropped: `mimirheim/docs/adr/0002-readiness-by-presence-and-coverage.md` |
| Implementation > snapshot() | in-code | `mimirheim/core/readiness.py::def snapshot` |
| Acceptance criteria | obsolete | Commands and checks for finished work, all covered by the test suite. |
| Done | obsolete | Instruction to move the plan file. |

### plans/done/15_io_layer.md

| Section | Outcome | Where or why |
|---|---|---|
| Step 15 — IO layer (input parser, MQTT publisher, MQTT client) | obsolete | Title without text of its own. |
| References | obsolete | Reading list for finished work, without content of its own. |
| Files to create | obsolete | File list for finished work. |
| Tests first | obsolete | Heading without text of its own; its subsections have their own rows. |
| Tests first > tests/unit/test_input_parser.py | in-code | `tests/unit/test_input_parser.py::def test_rejects_malformed_json` |
| Tests first > tests/unit/test_mqtt_publisher.py | in-code | `tests/unit/test_mqtt_publisher.py::def test_publishes_last_solve_infeasible` |
| Implementation | obsolete | Heading without text of its own; its subsections have their own rows. |
| Implementation > mimirheim/io/input_parser.py | in-code | `mimirheim/io/input_parser.py::def parse_strategy` |
| Implementation > mimirheim/io/mqtt_publisher.py | in-code | `mimirheim/io/mqtt_publisher.py::def republish_last_result`. The rule that error details hold no traceback: `mimirheim/__main__.py::def _format_solve_error` |
| Implementation > mimirheim/io/mqtt_client.py | in-code | `mimirheim/io/mqtt_client.py::class MqttClient` |
| Acceptance criteria | obsolete | Commands and checks for finished work, all covered by the test suite. |
| Done | obsolete | Instruction to move the plan file. |

### plans/done/16_entrypoint_and_integration.md

| Section | Outcome | Where or why |
|---|---|---|
| Step 16 — Entry point and integration tests | obsolete | Title without text of its own. |
| References | obsolete | Reading list for finished work, without content of its own. |
| Files to create | obsolete | File list for finished work. |
| Tests first | obsolete | Heading without text of its own; its subsections have their own rows. |
| Tests first > tests/conftest.py — amqtt broker fixture | in-code | `tests/conftest.py` |
| Tests first > tests/integration/test_mqtt_roundtrip.py | in-code | `tests/integration/test_mqtt_roundtrip.py::def test_infeasible_solve_publishes_error_status` |
| Tests first > tests/integration/test_readiness_mqtt.py | in-code | `tests/integration/test_readiness_mqtt.py::def test_retained_messages_trigger_solve_on_connect`. The staleness test went away with the rule: `mimirheim/docs/adr/0002-readiness-by-presence-and-coverage.md` |
| Implementation | obsolete | Heading without text of its own; its subsections have their own rows. |
| Implementation > mimirheim/__main__.py | in-code | `mimirheim/__main__.py::def main`. An invalid config no longer exits, except for broker settings: `mimirheim_shared/docs/adr/0011-awaiting-configuration-runs-nothing.md` |
| Acceptance criteria | obsolete | Commands and checks for finished work, all covered by the test suite. |
| Done | obsolete | Instruction to move the plan file. |

### plans/done/17_minimize_consumption_phase2.md

| Section | Outcome | Where or why |
|---|---|---|
| Step 17 — `minimize_consumption` phase-2 cost optimisation | obsolete | Title without text of its own. |
| References | obsolete | Reading list for finished work, without content of its own. |
| Files to modify | obsolete | File list for finished work. |
| Background | adr | `mimirheim/docs/adr/0003-objective-strategies.md` |
| Tests first | in-code | `tests/unit/test_objective_builder.py::def test_minimize_consumption_phase2_shifts_import_to_cheaper_step` |
| Implementation | obsolete | Heading without text of its own; its subsections have their own rows. |
| Implementation > `mimirheim/core/objective.py` — `_minimize_consumption` | in-code | `mimirheim/core/objective.py::def _minimize_consumption` |
| Acceptance criteria | obsolete | Commands and checks for finished work, all covered by the test suite. |
| Done | obsolete | Instruction to move the plan file. |

### plans/done/18_variable_pv_production.md

| Section | Outcome | Where or why |
|---|---|---|
| Step 18 — Variable PV production with solver control | obsolete | Title without text of its own. |
| References | obsolete | Reading list for finished work, without content of its own. |
| Files to modify | obsolete | File list for finished work. |
| Background | adr | `mimirheim/docs/adr/0006-one-pv-control-mode-per-array.md`. The plan allowed both modes together; plan 39 rejected that. |
| Files to create | obsolete | File list for finished work. |
| Tests first | in-code | `tests/unit/test_pv_constraints.py::def test_pv_power_limit_curtails_at_negative_export_price` |
| Implementation | obsolete | Heading without text of its own; its subsections have their own rows. |
| Implementation > `mimirheim/config/schema.py` — `PvCapabilitiesConfig` | in-code | `mimirheim/config/schema.py::class PvCapabilitiesConfig(BaseModel)` |
| Implementation > `mimirheim/devices/pv.py` — `PvDevice` | in-code | `mimirheim/devices/pv.py::def add_constraints`. The planned `pv_on` binary became `pv_curtailed`, with the reason at that place. |
| Implementation > `mimirheim/core/model_builder.py` | in-code | `mimirheim/core/model_builder.py::def _eval_net_power` |
| Implementation > `mimirheim/io/mqtt_publisher.py` | in-code | `mimirheim/io/device_outputs.py::def _pv_controls` |
| Acceptance criteria | obsolete | Commands and checks for finished work, all covered by the test suite. |
| Done | obsolete | Instruction to move the plan file. |

### plans/done/19_grid_import_export_binary.md

| Section | Outcome | Where or why |
|---|---|---|
| Step 19 — Grid simultaneous import/export binary guard | obsolete | Title without text of its own. |
| References | obsolete | Reading list for finished work, without content of its own. |
| Files to modify | obsolete | File list for finished work. |
| Background | adr | `mimirheim/docs/adr/0004-one-direction-per-step.md`. The opt-in flag described here was rejected; the guard is always on. |
| Tests first | in-code | `tests/unit/test_grid_constraints.py::def test_grid_prevent_simultaneous_blocks_concurrent_flows` |
| Implementation | obsolete | Heading without text of its own; its subsections have their own rows. |
| Implementation > `mimirheim/config/schema.py` — `GridConfig` | obsolete | The `prevent_simultaneous_import_export` field was removed when the guard became unconditional, see `mimirheim/docs/adr/0004-one-direction-per-step.md`. |
| Implementation > `mimirheim/devices/grid.py` — `Grid` | in-code | One binary instead of the planned two: `mimirheim/devices/grid.py::self._grid_dir[t] = ctx.solver.add_var` |
| Acceptance criteria | obsolete | Commands and checks for finished work, all covered by the test suite. |
| Done | obsolete | Instruction to move the plan file. |

### plans/done/20_naive_cost_pv_export_credit.md

| Section | Outcome | Where or why |
|---|---|---|
| Step 20 — Fix PV export credit in naive cost baseline | obsolete | Title without text of its own. |
| References | obsolete | Reading list for finished work, without content of its own. |
| Files to modify | obsolete | File list for finished work. |
| Background | in-code | `mimirheim/core/model_builder.py::def _compute_naive_cost` |
| Tests first | in-code | `tests/unit/test_model_builder.py::def test_naive_cost_does_not_use_old_max_zero_clip` |
| Implementation | obsolete | Heading without text of its own; its subsections have their own rows. |
| Implementation > `mimirheim/core/model_builder.py` — `_compute_naive_cost` | in-code | `mimirheim/core/model_builder.py::PV exceeds load: export the surplus to the grid.` |
| Implementation > Golden file updates | obsolete | One-time instruction to regenerate and review the scenarios after this change. |
| Acceptance criteria | obsolete | Commands and checks for finished work, all covered by the test suite. |
| Done | obsolete | Instruction to move the plan file. |

### plans/done/21_battery_soc_penalty.md

| Section | Outcome | Where or why |
|---|---|---|
| Step 21 — Battery optimal SOC penalty | obsolete | Title without text of its own. |
| References | obsolete | Reading list for finished work, without content of its own. |
| Files to modify | obsolete | File list for finished work. |
| Background | adr | `mimirheim/docs/adr/0005-storage-model-choices.md` |
| Tests first | obsolete | Heading without text of its own; its subsections have their own rows. |
| Tests first > Config tests (`test_config_schema.py`) | in-code | `tests/unit/test_config_schema.py::def test_battery_optimal_lower_soc_cannot_be_below_min_soc` |
| Tests first > Solver-behaviour tests (`test_battery_constraints.py`) | in-code | `tests/unit/test_battery_constraints.py::def test_soc_penalty_does_not_prevent_profitable_dispatch` |
| Implementation | obsolete | Heading without text of its own; its subsections have their own rows. |
| Implementation > `mimirheim/config/schema.py` — `BatteryConfig` | in-code | `mimirheim/config/schema.py::soc_low_penalty_eur_per_kwh_h: float` |
| Implementation > `mimirheim/devices/battery.py` — `Battery` | in-code | `mimirheim/devices/battery.py::This is a soft bound, not a hard floor` |
| Acceptance criteria | obsolete | Commands and checks for finished work, all covered by the test suite. |
| Done | obsolete | Instruction to move the plan file. |

### plans/done/22_battery_power_derating.md

| Section | Outcome | Where or why |
|---|---|---|
| Step 22 — Battery power derating near SOC extremes | obsolete | Title without text of its own. |
| References | obsolete | Reading list for finished work, without content of its own. |
| Files to modify | obsolete | File list for finished work. |
| Background | adr | `mimirheim/docs/adr/0005-storage-model-choices.md`. The formula is in `mimirheim/devices/derating.py`; it uses the state of charge at the start of the step, not the end as planned. |
| Tests first | obsolete | Heading without text of its own; its subsections have their own rows. |
| Tests first > Config tests (`test_config_schema.py`) | in-code | `tests/unit/test_config_schema.py::def test_battery_charge_derating_requires_both_fields` |
| Tests first > Solver tests (`test_battery_constraints.py`) | in-code | `tests/unit/test_battery_constraints.py::def test_charge_derating_limits_power_near_full` |
| Implementation | obsolete | Heading without text of its own; its subsections have their own rows. |
| Implementation > `mimirheim/config/schema.py` — `BatteryConfig` | in-code | `mimirheim/config/schema.py::reduce_charge_above_soc_kwh: float \| None` |
| Implementation > `mimirheim/devices/battery.py` — `Battery.add_constraints` | in-code | `mimirheim/devices/derating.py::def charge_ceiling_line` |
| Acceptance criteria | obsolete | Commands and checks for finished work, all covered by the test suite. |
| Done | obsolete | Instruction to move the plan file. |

### plans/done/23_battery_sos2_efficiency.md

| Section | Outcome | Where or why |
|---|---|---|
| Step 23 — Battery SOS2 piecewise-linear efficiency interpolation | obsolete | Title without text of its own. |
| References | obsolete | Reading list for finished work, without content of its own. |
| Files to modify | obsolete | File list for finished work. |
| Background | adr | When to use which model: `mimirheim/docs/adr/0005-storage-model-choices.md` |
| New config model | in-code | `mimirheim/config/schema.py::class EfficiencyBreakpoint(BaseModel)` |
| Tests first | obsolete | Heading without text of its own; its subsections have their own rows. |
| Tests first > Config tests (`test_config_schema.py`) | in-code | `tests/unit/test_config_schema.py::def test_battery_sos2_requires_segments_or_curve_not_both` |
| Tests first > Solver backend tests (`test_solver_backend.py`) | in-code | `tests/unit/test_solver_backend.py::def test_cbc_backend_sos2_enforces_at_most_two_adjacent_nonzero` |
| Tests first > Battery solver tests (`test_battery_constraints.py`) | in-code | `tests/unit/test_battery_constraints.py::def test_sos2_efficiency_interpolated_between_breakpoints` |
| Implementation | obsolete | Heading without text of its own; its subsections have their own rows. |
| Implementation > `mimirheim/config/schema.py` — new model and `BatteryConfig` changes | in-code | `mimirheim/config/schema.py::def _validate_efficiency_models` |
| Implementation > `mimirheim/core/solver_backend.py` — `SolverBackend` Protocol | adr | SOS2 is emulated with binary variables: `mimirheim/docs/adr/0001-cbc-solver-behind-a-protocol.md` |
| Implementation > `mimirheim/devices/battery.py` — `Battery` | in-code | `mimirheim/devices/battery.py::add_sos2` |
| Acceptance criteria | obsolete | Commands and checks for finished work, all covered by the test suite. |
| Done | obsolete | Instruction to move the plan file. |

### plans/done/24_hybrid_inverter_device.md

| Section | Outcome | Where or why |
|---|---|---|
| Step 24 — DC-coupled Hybrid Inverter device | obsolete | Title without text of its own. |
| References | obsolete | Reading list for finished work, without content of its own. |
| Files to create | obsolete | File list for finished work. |
| Files to modify | obsolete | File list for finished work. |
| Background | adr | `mimirheim/docs/adr/0005-storage-model-choices.md` |
| Tests first | in-code | `tests/unit/test_hybrid_inverter_constraints.py::def test_dc_bus_balance_pv_charges_battery_directly` |
| Implementation | obsolete | Heading without text of its own; its subsections have their own rows. |
| Implementation > `mimirheim/config/schema.py` | in-code | `mimirheim/config/schema.py::class HybridInverterConfig(BaseModel)` |
| Implementation > `mimirheim/devices/hybrid_inverter.py` | in-code | `mimirheim/devices/hybrid_inverter.py::DC bus power balance` |
| Implementation > `mimirheim/core/model_builder.py` | in-code | `mimirheim/devices/registry.py::hybrid_inverters=HybridInverterDevice` |
| Acceptance criteria | obsolete | Commands and checks for finished work, all covered by the test suite. |
| Done | obsolete | Instruction to move the plan file. |

### plans/done/25_thermal_boiler.md

| Section | Outcome | Where or why |
|---|---|---|
| Step 25 — Thermal boiler device (immersion heater and heat pump DHW) | obsolete | Title without text of its own. |
| Architectural note | adr | `mimirheim/docs/adr/0007-thermal-device-models.md` |
| References | obsolete | Reading list for finished work, without content of its own. |
| Files to create | obsolete | File list for finished work. |
| Files to modify | obsolete | File list for finished work. |
| Tests first | in-code | `tests/unit/test_thermal_boiler_constraints.py::def test_boiler_min_run_steps_consecutive` |
| Implementation | obsolete | Heading without text of its own; its subsections have their own rows. |
| Implementation > `mimirheim/config/schema.py` — new models | in-code | `mimirheim/config/schema.py::class ThermalBoilerConfig(BaseModel)` |
| Implementation > `mimirheim/core/bundle.py` — new input model | in-code | `mimirheim/core/bundle.py::class ThermalBoilerInputs(BaseModel)` |
| Implementation > `mimirheim/devices/thermal_boiler.py` | in-code | `mimirheim/devices/thermal_boiler.py::def stored_energy` |
| Implementation > `mimirheim/core/model_builder.py` | in-code | `mimirheim/devices/registry.py::thermal_boilers=ThermalBoilerDevice` |
| Implementation > `mimirheim/io/mqtt_publisher.py` | ticket | The on/off command was never published. Ticket 30: Tell automations what a heat pump should do. |
| Acceptance criteria | obsolete | Commands and checks for finished work, all covered by the test suite. |
| Done | obsolete | Instruction to move the plan file. |

### plans/done/26_space_heating.md

| Section | Outcome | Where or why |
|---|---|---|
| Step 26 — Space heating heat pump device | obsolete | Title without text of its own. |
| Architectural note: why no building thermal model | adr | `mimirheim/docs/adr/0007-thermal-device-models.md` |
| References | obsolete | Reading list for finished work, without content of its own. |
| Files to create | obsolete | File list for finished work. |
| Files to modify | obsolete | File list for finished work. |
| Tests first | in-code | `tests/unit/test_space_heating_constraints.py::def test_space_heating_schedules_at_cheap_steps` |
| Implementation | obsolete | Heading without text of its own; its subsections have their own rows. |
| Implementation > `mimirheim/config/schema.py` — new models | in-code | `mimirheim/config/schema.py::class SpaceHeatingConfig(BaseModel)` |
| Implementation > `mimirheim/core/bundle.py` — new input model | in-code | `mimirheim/core/bundle.py::class SpaceHeatingInputs(BaseModel)` |
| Implementation > `mimirheim/devices/space_heating.py` | in-code | `mimirheim/devices/space_heating.py::def add_constraints` |
| Acceptance criteria | obsolete | Commands and checks for finished work, all covered by the test suite. |
| Done | obsolete | Instruction to move the plan file. |

### plans/done/27_combi_heat_pump.md

| Section | Outcome | Where or why |
|---|---|---|
| Step 27 — Combined DHW and space heating heat pump device | obsolete | Title without text of its own. |
| Prerequisites | obsolete | Reading list for finished work, without content of its own. |
| Architectural note: why a separate device class | adr | `mimirheim/docs/adr/0007-thermal-device-models.md` |
| References | obsolete | Reading list for finished work, without content of its own. |
| Files to create | obsolete | File list for finished work. |
| Files to modify | obsolete | File list for finished work. |
| Tests first | in-code | `tests/unit/test_combi_heat_pump_constraints.py::def test_combi_mutual_exclusion_no_simultaneous_modes` |
| Implementation | obsolete | Heading without text of its own; its subsections have their own rows. |
| Implementation > `mimirheim/config/schema.py` — new models | in-code | `mimirheim/config/schema.py::class CombiHeatPumpConfig(BaseModel)` |
| Implementation > `mimirheim/core/bundle.py` — new input model | in-code | `mimirheim/core/bundle.py::class CombiHeatPumpInputs(BaseModel)` |
| Implementation > `mimirheim/devices/combi_heat_pump.py` | in-code | `mimirheim/devices/combi_heat_pump.py::def add_constraints`. Why the minimum run spans a change of use: `mimirheim/docs/adr/0007-thermal-device-models.md` |
| Acceptance criteria | obsolete | Commands and checks for finished work, all covered by the test suite. |
| Done | obsolete | Instruction to move the plan file. |

### plans/done/28_building_thermal_model.md

| Section | Outcome | Where or why |
|---|---|---|
| Step 28 — Building thermal model for space heating and combi heat pump | obsolete | Title without text of its own. |
| Architectural note: extending the degree-days demand model | adr | `mimirheim/docs/adr/0007-thermal-device-models.md` |
| MILP formulation | obsolete | Heading without text of its own; its subsections have their own rows. |
| MILP formulation > Variables (new, per step `t` in the horizon) | in-code | `mimirheim/config/schema.py::def _validate_comfort_range`. The hard limits are a known limitation in `mimirheim/docs/adr/0007-thermal-device-models.md`. |
| MILP formulation > Parameters (per step `t`, supplied as inputs) | in-code | `mimirheim/core/bundle.py::outdoor_temp_forecast_c` |
| MILP formulation > Dynamics constraint (for each step `t`) | in-code | `mimirheim/core/building_thermal.py` |
| MILP formulation > Comfort constraints | in-code | `tests/unit/test_building_thermal_model.py::def test_btm_comfort_max_enforced` |
| MILP formulation > Replacement of the degree-days constraint | in-code | `mimirheim/devices/space_heating.py::heat_needed_kwh is intentionally ignored` |
| MILP formulation > Terminal value | adr | No value for indoor temperature at the end of the horizon, and when to add one: `mimirheim/docs/adr/0007-thermal-device-models.md` |
| References | obsolete | Reading list for finished work, without content of its own. |
| Files to create | obsolete | File list for finished work. |
| Files to modify | obsolete | File list for finished work. |
| Tests first | obsolete | Heading without text of its own; its subsections have their own rows. |
| Tests first > Shared fixture | in-code | `tests/unit/test_building_thermal_model.py` |
| Tests first > `test_btm_dynamics_no_hp` | in-code | `tests/unit/test_building_thermal_model.py::def test_btm_dynamics_no_hp` |
| Tests first > `test_btm_dynamics_with_hp` | in-code | `tests/unit/test_building_thermal_model.py::def test_btm_dynamics_with_hp` |
| Tests first > `test_btm_comfort_min_enforced` | in-code | `tests/unit/test_building_thermal_model.py::def test_btm_comfort_min_enforced` |
| Tests first > `test_btm_comfort_max_enforced` | in-code | `tests/unit/test_building_thermal_model.py::def test_btm_comfort_max_enforced` |
| Tests first > `test_btm_preheat_shifts_hp_to_cheap_steps` | in-code | `tests/unit/test_building_thermal_model.py::def test_btm_preheat_shifts_hp_to_cheap_steps` |
| Tests first > `test_btm_outdoor_forecast_shorter_than_horizon_raises` | in-code | `tests/unit/test_building_thermal_model.py::def test_btm_outdoor_forecast_shorter_than_horizon_raises` |
| Tests first > `test_btm_sp_on_off_replaces_heat_needed_constraint` | in-code | `tests/unit/test_building_thermal_model.py::def test_btm_sp_on_off_replaces_heat_needed_constraint` |
| Tests first > `test_btm_sp_sos2_mode_applies_btm` | in-code | `tests/unit/test_building_thermal_model.py::def test_btm_sp_sos2_mode_applies_btm` |
| Tests first > `test_btm_combi_hp_sh_mode_applies_btm` | in-code | `tests/unit/test_building_thermal_model.py::def test_btm_combi_hp_sh_mode_applies_btm` |
| Tests first > `test_btm_combi_hp_dhw_and_sh_both_satisfied` | in-code | `tests/unit/test_building_thermal_model.py::def test_btm_combi_hp_dhw_and_sh_both_satisfied` |
| Tests first > `test_btm_degree_days_path_unchanged_when_btm_not_set` | in-code | `tests/unit/test_building_thermal_model.py::def test_btm_degree_days_path_unchanged_when_btm_not_set` |
| Implementation | obsolete | Heading without text of its own; its subsections have their own rows. |
| Implementation > `mimirheim/config/schema.py` — new models | in-code | `mimirheim/config/schema.py::class BuildingThermalConfig(BaseModel)` |
| Implementation > `mimirheim/core/bundle.py` — extend existing input models | in-code | `mimirheim/core/bundle.py::current_indoor_temp_c` |
| Implementation > `mimirheim/devices/space_heating.py` — BTM branch | in-code | `mimirheim/devices/space_heating.py::def _add_btm_constraints` |
| Implementation > `mimirheim/devices/combi_heat_pump.py` — BTM branch | in-code | `mimirheim/devices/combi_heat_pump.py::def _add_btm_sh_constraints` |
| Implementation > `mimirheim/io/input_parser.py` — new parsing functions | in-code | `mimirheim/io/input_parser.py::def parse_outdoor_temp_forecast` |
| Implementation > `mimirheim/io/mqtt_client.py` — subscribe to BTM topics | in-code | `mimirheim/core/device_inputs.py::inputs.topic_outdoor_temp_forecast_c` |
| Implementation > `mimirheim/core/readiness.py` — track BTM topics and assemble bundle | adr | Why the outdoor forecast is checked for presence only, and what that means: `mimirheim/docs/adr/0002-readiness-by-presence-and-coverage.md` |
| Implementation > `mimirheim/io/ha_discovery.py` — input sensors for BTM | in-code | `mimirheim/io/device_outputs.py::outdoor_temp_forecast`. The indoor sensor was left out later, because Home Assistant already has it: `mimirheim/docs/adr/0010-one-discovery-message.md` |
| Implementation > `mimirheim/config/example.yaml` — BTM configuration example | in-code | `mimirheim/config/example.yaml::Optional: building thermal model` |
| Acceptance criteria | obsolete | Commands and checks for finished work, all covered by the test suite. |
| Done | obsolete | Instruction to move the plan file. |

### plans/done/29_zero_export_flags.md

| Section | Outcome | Where or why |
|---|---|---|
| Step 29 — Zero-export mode flags for PV and EV devices | obsolete | Title without text of its own. |
| References | obsolete | Reading list for finished work, without content of its own. |
| Background | adr | `mimirheim/docs/adr/0008-single-closed-loop-enforcer.md` |
| What this plan does NOT do | adr | The flag stays outside the solver: `mimirheim/docs/adr/0008-single-closed-loop-enforcer.md` |
| Config design | obsolete | Heading without text of its own; its subsections have their own rows. |
| Config design > Why a dedicated `EvCapabilitiesConfig` | obsolete | Said that batteries have no closed-loop mode. Plan 42 gave them one, and the flag got a new name. |
| Config design > New `EvOutputsConfig` | in-code | `mimirheim/config/schema.py::class EvOutputsConfig(BaseModel)` |
| `apply_zero_export_flags` logic | obsolete | This function set the flag on every capable device. It was replaced, see `mimirheim/docs/adr/0008-single-closed-loop-enforcer.md`. |
| Call order in `__main__.py` | in-code | The replacement runs in the same place: `mimirheim/__main__.py::assign_control_authority(result, bundle, config)` |
| Publisher changes | in-code | `mimirheim/io/device_outputs.py::def _ev_controls` |
| `model_builder.py` changes | in-code | `mimirheim/devices/pv.py::zero_exchange_active=False if caps.zero_export else None` |
| `ha_discovery.py` changes | in-code | `mimirheim/io/device_outputs.py::def _exchange_mode_entity` |
| Config validation warning | ticket | The warning does not exist. Ticket 31: Warn when no device can enforce zero export. |
| Files to modify | obsolete | File list for finished work. |
| Files to create | obsolete | File list for finished work. |
| Tests first | obsolete | Heading without text of its own; its subsections have their own rows. |
| Tests first > `tests/unit/test_post_process.py` (new file) | in-code | The arbitration tests replaced these: `tests/unit/test_control_arbitration.py::def test_no_enforcer_on_nonzero_exchange_step` |
| Tests first > `tests/unit/test_config_schema.py` additions | in-code | `tests/unit/test_config_schema.py::def test_ev_capabilities_defaults` |
| Acceptance criteria | obsolete | Commands and checks for finished work, all covered by the test suite. |
| Move to done | obsolete | Instruction to move the plan file. |

### plans/done/30_pv_staged_power.md

| Section | Outcome | Where or why |
|---|---|---|
| Step 30 — Staged power output for PV inverters | obsolete | Title without text of its own. |
| References | obsolete | Reading list for finished work, without content of its own. |
| Background | adr | `mimirheim/docs/adr/0006-one-pv-control-mode-per-array.md` |
| What this plan does NOT do | adr | `mimirheim/docs/adr/0006-one-pv-control-mode-per-array.md` |
| Config design | obsolete | Heading without text of its own; its subsections have their own rows. |
| Config design > New field: `production_stages` | in-code | `mimirheim/config/schema.py::production_stages: list[float] \| None` |
| Config design > Validation rules (model_validator on `PvConfig`) | in-code | `mimirheim/config/schema.py::def _validate_production_stages` |
| Config design > Published setpoint | adr | `mimirheim/docs/adr/0006-one-pv-control-mode-per-array.md` |
| Solver formulation | obsolete | Heading without text of its own; its subsections have their own rows. |
| Solver formulation > Variables | in-code | `mimirheim/devices/pv.py::self._stage_active[(t, s)] = var` |
| Solver formulation > Exactly-one constraint (selection) | in-code | `mimirheim/devices/pv.py::explicit equality sum, simpler than an SOS1 set` |
| Solver formulation > Effective output and power balance | in-code | `mimirheim/devices/pv.py::effective_kw = min(f, stage_kw_val)` |
| Solver formulation > Consequence for `net_power` | in-code | `mimirheim/devices/pv.py::self._net_power[t] = sum(eff * v for v, eff in stage_vars)` |
| Solver formulation > Setting `power_limit_kw` in the setpoint | in-code | `mimirheim/devices/pv.py::def chosen_stage_kw` |
| Interaction with `on_off` and `power_limit` | adr | `mimirheim/docs/adr/0006-one-pv-control-mode-per-array.md`. The row that allows both flags together is outdated. |
| Files to modify | obsolete | File list for finished work. |
| Files to create | obsolete | File list for finished work. |
| Tests first | obsolete | Heading without text of its own; its subsections have their own rows. |
| Tests first > `tests/unit/test_pv_constraints.py` additions | in-code | `tests/unit/test_pv_constraints.py::def test_staged_pv_chosen_stage_kw_is_stage_not_effective_output` |
| Tests first > `tests/unit/test_config_schema.py` additions | in-code | `tests/unit/test_config_schema.py::def test_pv_production_stages_missing_zero_raises` |
| Acceptance criteria | obsolete | Commands and checks for finished work, all covered by the test suite. |
| Move to done | obsolete | Instruction to move the plan file. |

### plans/done/32_solver_rewrite_docs.md

| Section | Outcome | Where or why |
|---|---|---|
| Step 32 — Update IMPLEMENTATION_DETAILS and README for CBC backend | obsolete | Title without text of its own. |
| References | obsolete | Reading list for finished work, without content of its own. |
| Files to modify | obsolete | File list for finished work. |
| Background | obsolete | Reason for updating the documents before the code. Finished work. |
| Changes to IMPLEMENTATION_DETAILS.md | obsolete | Heading without text of its own; its subsections have their own rows. |
| Changes to IMPLEMENTATION_DETAILS.md > Section 2 — Solver backend | adr | Measurements and reasons: `mimirheim/docs/adr/0001-cbc-solver-behind-a-protocol.md`. The method mapping is readable in `mimirheim/core/solver_backend.py`. |
| Changes to README.md | obsolete | Heading without text of its own; its subsections have their own rows. |
| Changes to README.md > Section 2 — Mathematical model, Solver paragraph | in-code | `README.md::python-mip` |
| Acceptance criteria | obsolete | Commands and checks for finished work, all covered by the test suite. |

### plans/done/33_cbc_solver_backend.md

| Section | Outcome | Where or why |
|---|---|---|
| Step 33 — Implement CBCSolverBackend (TDD) | obsolete | Title without text of its own. |
| References | obsolete | Reading list for finished work, without content of its own. |
| Files to modify | obsolete | File list for finished work. |
| Background | obsolete | Order of the migration. Finished work. |
| TDD workflow | obsolete | Heading without text of its own; its subsections have their own rows. |
| TDD workflow > 1. Write the new tests first (must fail because CBCSolverBackend does not exist) | in-code | `tests/unit/test_solver_backend.py::def test_cbc_solver_backend_protocol_satisfied` |
| TDD workflow > 2. Add `mip` to pyproject.toml | in-code | `pyproject.toml::mip` |
| TDD workflow > 3. Implement CBCSolverBackend in solver_backend.py | in-code | `mimirheim/core/solver_backend.py::class CBCSolverBackend` |
| TDD workflow > 4. Run the new tests | obsolete | Commands and checks for finished work, all covered by the test suite. |
| TDD workflow > 5. Run the full unit test suite to confirm no regression | obsolete | Commands and checks for finished work, all covered by the test suite. |
| Critical implementation notes | obsolete | Heading without text of its own; its subsections have their own rows. |
| Critical implementation notes > `mip.minimize` and `mip.maximize` require an expression, not a scalar | adr | `mimirheim/docs/adr/0001-cbc-solver-behind-a-protocol.md` |
| Critical implementation notes > `var.x` returns `None` before the first solve | adr | `mimirheim/docs/adr/0001-cbc-solver-behind-a-protocol.md` |
| Critical implementation notes > `mip.INTEGER` with lb=0.0, ub=1.0 is equivalent to `mip.BINARY` | adr | `mimirheim/docs/adr/0001-cbc-solver-behind-a-protocol.md` |
| Critical implementation notes > The SOS2 emulation is identical to HiGHSSolverBackend | adr | `mimirheim/docs/adr/0001-cbc-solver-behind-a-protocol.md` |
| Acceptance criteria | obsolete | Commands and checks for finished work, all covered by the test suite. |

### plans/done/34_migrate_unit_tests.md

| Section | Outcome | Where or why |
|---|---|---|
| Step 34 — Migrate unit test fixtures and model_builder to CBCSolverBackend | obsolete | Title without text of its own. |
| References | obsolete | Reading list for finished work, without content of its own. |
| Files to modify | obsolete | Heading without text of its own; its subsections have their own rows. |
| Files to modify > Production code (1 line each) | obsolete | File list for finished work. |
| Files to modify > Unit test files (14 files) | obsolete | File list for finished work. |
| Background | obsolete | Order of the migration. Finished work. |
| Changes | obsolete | Heading without text of its own; its subsections have their own rows. |
| Changes > In every affected test file | obsolete | One-time replacement of the solver class in test files. |
| Changes > In `mimirheim/core/model_builder.py` | in-code | `mimirheim/core/model_builder.py::CBCSolverBackend(` |
| Note on test_solver_backend.py | obsolete | Explained why one test file was migrated in another step. |
| Verification procedure | obsolete | Heading without text of its own; its subsections have their own rows. |
| Verification procedure > 1. Run unit tests only (no scenario tests) | obsolete | Commands and checks for finished work, all covered by the test suite. |
| Verification procedure > 2. Run scenario tests to observe expected failures | obsolete | Expected failures during the migration. That solvers choose differently between equal schedules is in `mimirheim/docs/adr/0001-cbc-solver-behind-a-protocol.md`. |
| Verification procedure > 3. Run benchmark tests | obsolete | Commands and checks for finished work, all covered by the test suite. |
| Critical checks before signing off this step | obsolete | Checks for the migration itself. Finished work. |
| Acceptance criteria | obsolete | Commands and checks for finished work, all covered by the test suite. |

### plans/done/35_golden_file_regen.md

| Section | Outcome | Where or why |
|---|---|---|
| Step 35 — Regenerate golden files with CBC | obsolete | Title without text of its own. |
| References | obsolete | Reading list for finished work, without content of its own. |
| Files to modify | obsolete | File list for finished work. |
| Background | adr | `mimirheim/docs/adr/0001-cbc-solver-behind-a-protocol.md` |
| Procedure | obsolete | Heading without text of its own; its subsections have their own rows. |
| Procedure > 1. Confirm all unit tests still pass before touching golden files | obsolete | Commands and checks for finished work, all covered by the test suite. |
| Procedure > 2. Observe the current golden file failures | obsolete | Commands and checks for finished work, all covered by the test suite. |
| Procedure > 3. Regenerate | obsolete | Commands and checks for finished work, all covered by the test suite. |
| Procedure > 4. Review each diff | adr | How to judge a changed golden after a solver change: `mimirheim/docs/adr/0001-cbc-solver-behind-a-protocol.md` |
| Procedure > 5. Commit the regenerated golden files | obsolete | Commit instruction. |
| Procedure > 6. Run the full test suite to confirm a clean baseline | obsolete | Commands and checks for finished work, all covered by the test suite. |
| If a scenario solve_status is "infeasible" in the new golden file | adr | What to check first when a scenario becomes infeasible: `mimirheim/docs/adr/0001-cbc-solver-behind-a-protocol.md` |
| Acceptance criteria | obsolete | Commands and checks for finished work, all covered by the test suite. |

### plans/done/36_remove_highs.md

| Section | Outcome | Where or why |
|---|---|---|
| Step 36 — Remove HiGHS and clean up | obsolete | Title without text of its own. |
| References | obsolete | Reading list for finished work, without content of its own. |
| Files to modify | obsolete | File list for finished work. |
| Background | obsolete | Removal of the old solver. Finished work, and no reference to it is left in the code. |
| Changes | obsolete | Heading without text of its own; its subsections have their own rows. |
| Changes > 1. Remove `highspy` from pyproject.toml | obsolete | The dependency is gone from `pyproject.toml`. |
| Changes > 2. Remove `HiGHSSolverBackend` from solver_backend.py | obsolete | The class is gone from `mimirheim/core/solver_backend.py`. |
| Changes > 3. Update test_solver_backend.py | obsolete | The old tests are gone from `tests/unit/test_solver_backend.py`. |
| Changes > 4. Delete benchmark diagnostic scripts | obsolete | The diagnostic scripts are gone. |
| Changes > 5. Verify no remaining highspy references | obsolete | Commands and checks for finished work, all covered by the test suite. |
| Final verification procedure | obsolete | Heading without text of its own; its subsections have their own rows. |
| Final verification procedure > 1. Full clean reinstall | obsolete | Commands and checks for finished work, all covered by the test suite. |
| Final verification procedure > 2. Full test suite | obsolete | Commands and checks for finished work, all covered by the test suite. |
| Final verification procedure > 3. Application smoke test | obsolete | Commands and checks for finished work, all covered by the test suite. |
| Acceptance criteria | obsolete | Commands and checks for finished work, all covered by the test suite. |

### plans/done/37_benchmark_verification.md

| Section | Outcome | Where or why |
|---|---|---|
| Step 37 — Benchmark verification and performance baseline | obsolete | Title without text of its own. |
| References | obsolete | Reading list for finished work, without content of its own. |
| Files to modify | obsolete | File list for finished work. |
| Background | adr | What came of the seven-day scenario: `mimirheim/docs/adr/0001-cbc-solver-behind-a-protocol.md` |
| Benchmark scenarios | in-code | The current scenarios: `tests/benchmarks/test_benchmarks.py::worst_case_72h` |
| Procedure | obsolete | Heading without text of its own; its subsections have their own rows. |
| Procedure > 1. Run all three benchmarks | obsolete | Commands and checks for finished work, all covered by the test suite. |
| Procedure > 2. Evaluate worst_case_7d completion | adr | The seven-day scenario was dropped and the gap became 0.5 % instead of 0.1 %: `mimirheim/docs/adr/0001-cbc-solver-behind-a-protocol.md` |
| Procedure > 3. Run the full test suite one final time | obsolete | Commands and checks for finished work, all covered by the test suite. |
| Procedure > 4. Record the new performance baseline | obsolete | The table was never filled in; its cells say TBD. The known measurements are in `mimirheim/docs/adr/0001-cbc-solver-behind-a-protocol.md`. |
| Procedure > 5. Commit | obsolete | Commit instruction. |
| If worst_case_7d is slower than expected | adr | What drives solve time: `mimirheim/docs/adr/0001-cbc-solver-behind-a-protocol.md` |
| Acceptance criteria | obsolete | Commands and checks for finished work, all covered by the test suite. |

### plans/done/38_schema_ui_annotations.md

| Section | Outcome | Where or why |
|---|---|---|
| Step 38 — Schema UI annotations and coverage test | obsolete | Title without text of its own. |
| Purpose | obsolete | The annotations were removed when forms got a model of their own. The reason is in `mimirheim_shared/docs/adr/0002-formspec-separate-from-validation-model.md`. |
| References | obsolete | Reading list for finished work, without content of its own. |
| Design: annotation keys | obsolete | The `ui_` keys no longer exist, see `mimirheim_shared/docs/adr/0002-formspec-separate-from-validation-model.md`. |
| Design: annotation keys > Named-map device key annotation (`ui_instance_name_description`) | obsolete | The key no longer exists. That a device name is part of its topics is in `mimirheim/docs/adr/0009-topics-derived-in-the-config-model.md`. |
| Grouping guide | obsolete | Heading without text of its own; its subsections have their own rows. |
| Grouping guide > `BatteryConfig` | in-code | The division into basic and advanced fields is now in `mimirheim/config/formspec.py::tier=` |
| Files to modify | obsolete | File list for finished work. |
| Files to create | obsolete | File list for finished work. |
| Tests first | obsolete | Introduces the tests, which have their own rows. |
| Tests first > Coverage test: every field has a `ui_label` | obsolete | Replaced by a check that every config field has a form field: `tests/unit/test_config_formspec.py::def test_form_spec_is_aligned_with_mimirheim_config` |
| Tests first > Coverage test: every field has a `ui_group` | obsolete | Replaced by the same check: `tests/unit/test_config_formspec.py::def test_form_spec_is_aligned_with_mimirheim_config` |
| Tests first > Coverage test: named-map models have `ui_instance_name_description` | obsolete | The key no longer exists. |
| Tests first > Schema file freshness test | obsolete | The exported schema file (schema.json) no longer exists. |
| Tests first > Round-trip test: a minimal valid config validates cleanly | in-code | `tests/unit/test_schema_ui_annotations.py::def test_wizard_minimal_output_validates` |
| Tests first > Round-trip test: deliberately invalid values are rejected | in-code | `tests/unit/test_schema_ui_annotations.py::def test_wizard_invalid_output_is_rejected` |
| Implementation | obsolete | Heading without text of its own; its subsections have their own rows. |
| Implementation > 1. Annotate `mimirheim/config/schema.py` | obsolete | The annotations were removed from the schema. |
| Implementation > 2. Add `ui_instance_name_description` to named-map model configs | obsolete | The key no longer exists. |
| Implementation > 3. Write `scripts/generate_schema_json.py` | obsolete | The script and its output file no longer exist. |
| Implementation > 4. Annotate all helper config modules | obsolete | Every helper now has its own form model, for example `mimirheim_helpers/reporter/reporter/formspec.py`. |
| Implementation > 5. Generate `schema.json` | obsolete | The exported schema file (schema.json) no longer exists. |
| Acceptance criteria | obsolete | Commands and checks for finished work, all covered by the test suite. |
| Commit | obsolete | Commit instruction. |

### plans/done/38_zero_export_enforcer_and_system_constraints.md

| Section | Outcome | Where or why |
|---|---|---|
| Plan 38 — Zero-export enforcer selection and system-level dispatch constraints | obsolete | Title without text of its own. |
| Motivation | obsolete | Heading without text of its own; its subsections have their own rows. |
| Motivation > Issue 1 — Broadcasting zero_export_mode to all capable devices is wrong | adr | `mimirheim/docs/adr/0008-single-closed-loop-enforcer.md` |
| Motivation > Issue 2 — Inter-battery roundtrip energy waste (and same for EVs) | adr | `mimirheim/docs/adr/0004-one-direction-per-step.md` |
| Motivation > Issue 3 — EV minimum charge power not enforced | adr | `mimirheim/docs/adr/0005-storage-model-choices.md` |
| Relevant IMPLEMENTATION_DETAILS sections | obsolete | Reading list for finished work, without content of its own. |
| Part A — Zero-export enforcer selection (post-process, no solver change) | obsolete | Heading without text of its own; its subsections have their own rows. |
| Part A — Zero-export enforcer selection (post-process, no solver change) > Design | adr | Choosing by headroom was replaced by choosing by efficiency: `mimirheim/docs/adr/0008-single-closed-loop-enforcer.md` |
| Part A — Zero-export enforcer selection (post-process, no solver change) > Files to create/edit | obsolete | File list for finished work. |
| Part A — Zero-export enforcer selection (post-process, no solver change) > Tests to write first (in `tests/unit/test_post_process.py`) | in-code | The arbitration tests replaced these: `tests/unit/test_control_arbitration.py::def test_battery_preferred_over_pv_when_both_eligible` |
| Part A — Zero-export enforcer selection (post-process, no solver change) > Acceptance criteria | obsolete | Commands and checks for finished work, all covered by the test suite. |
| Part B — System-direction constraints: anti-roundtrip (solver change) | obsolete | Heading without text of its own; its subsections have their own rows. |
| Part B — System-direction constraints: anti-roundtrip (solver change) > Design | adr | `mimirheim/docs/adr/0004-one-direction-per-step.md` |
| Part B — System-direction constraints: anti-roundtrip (solver change) > Implication for `mode[t]` variable ownership | in-code | `mimirheim/devices/battery.py::def set_external_mode` |
| Part B — System-direction constraints: anti-roundtrip (solver change) > Files to create/edit | obsolete | File list for finished work. |
| Part B — System-direction constraints: anti-roundtrip (solver change) > Tests to write first | in-code | `tests/unit/test_battery_constraints.py::def test_battery_set_external_mode_prevents_roundtrip` and `tests/unit/test_ev_constraints.py::def test_two_charge_only_evs_get_shared_mode_structure` |
| Part B — System-direction constraints: anti-roundtrip (solver change) > Acceptance criteria | obsolete | Commands and checks for finished work, all covered by the test suite. |
| Part C — Device minimum operating power (solver change) | obsolete | Heading without text of its own; its subsections have their own rows. |
| Part C — Device minimum operating power (solver change) > Motivation | adr | `mimirheim/docs/adr/0005-storage-model-choices.md` |
| Part C — Device minimum operating power (solver change) > Design | in-code | `mimirheim/config/schema.py::min_charge_kw: float \| None`. A second yes/no variable was added later so that a device can stay idle: `mimirheim/docs/adr/0004-one-direction-per-step.md` |
| Part C — Device minimum operating power (solver change) > Files to create/edit | obsolete | File list for finished work. |
| Part C — Device minimum operating power (solver change) > Tests to write first | in-code | `tests/unit/test_battery_constraints.py::def test_battery_min_charge_kw_enforced` and `tests/unit/test_ev_constraints.py::def test_ev_min_discharge_kw_ignored_when_no_discharge_segments` |
| Part C — Device minimum operating power (solver change) > Acceptance criteria | obsolete | Commands and checks for finished work, all covered by the test suite. |
| Sequencing | obsolete | Order of work. |
| Acceptance criteria (all parts combined) | obsolete | Commands and checks for finished work, all covered by the test suite. |

### plans/done/39_pv_control_mode_simplification.md

| Section | Outcome | Where or why |
|---|---|---|
| Plan 39 — PV control mode simplification | obsolete | Title without text of its own. |
| Motivation | adr | `mimirheim/docs/adr/0006-one-pv-control-mode-per-array.md` |
| Design | obsolete | Heading without text of its own; its subsections have their own rows. |
| Design > Schema changes | in-code | `mimirheim/config/schema.py::def _validate_mutually_exclusive_modes` |
| Design > Solver changes in `pv.py` | in-code | `mimirheim/devices/pv.py::elif caps.power_limit:` |
| Design > `ha_discovery.py` | in-code | `mimirheim/io/device_outputs.py::if config.has_power_limit_output` |
| Design > Documentation | obsolete | List of documents to update. Finished work. |
| Relevant IMPLEMENTATION_DETAILS sections | obsolete | Reading list for finished work, without content of its own. |
| Files to create/edit | obsolete | File list for finished work. |
| Tests to write first | in-code | `tests/unit/test_config_schema.py::def test_pv_power_limit_and_on_off_together_raises` |
| Acceptance criteria | obsolete | Commands and checks for finished work, all covered by the test suite. |
| Sequencing | obsolete | Order of work. |

### plans/done/42_mode_semantics_and_matrix.md

| Section | Outcome | Where or why |
|---|---|---|
| Plan 42 — Formalize mode semantics, activation triggers, and replace legacy fields | obsolete | Title without text of its own. |
| Motivation | obsolete | Explained why the old field name was split into three. The old names are rejected: `tests/unit/test_config_schema.py::def test_legacy_zero_export_mode_field_rejected_battery` |
| Relevant IMPLEMENTATION_DETAILS sections | obsolete | Reading list for finished work, without content of its own. |
| Scope | obsolete | Scope of this step. |
| Mode taxonomy | obsolete | Heading without text of its own; its subsections have their own rows. |
| Mode taxonomy > 1. Two-layer architecture | adr | The capability flag is also the permission: `mimirheim/docs/adr/0008-single-closed-loop-enforcer.md` |
| Mode taxonomy > 2. Capability flags per device class | obsolete | Heading without text of its own; its subsections have their own rows. |
| Mode taxonomy > 2. Capability flags per device class > Battery | in-code | `mimirheim/config/schema.py::class BatteryCapabilitiesConfig(BaseModel)` |
| Mode taxonomy > 2. Capability flags per device class > EV charger | in-code | `mimirheim/config/schema.py::def _validate_zero_exchange_requires_v2h` |
| Mode taxonomy > 2. Capability flags per device class > PV | in-code | `mimirheim/config/schema.py::class PvCapabilitiesConfig(BaseModel)` |
| Activation trigger per device class | in-code | `mimirheim/core/enforcement.py::def can_enforce`, answered by each device class |
| Activation trigger per device class > Battery and EV `zero_exchange` activation | adr | `mimirheim/docs/adr/0008-single-closed-loop-enforcer.md` |
| Activation trigger per device class > EV `loadbalance` activation | adr | `mimirheim/docs/adr/0008-single-closed-loop-enforcer.md` |
| Field replacement (breaking change, no compat layer) | obsolete | Heading without text of its own; its subsections have their own rows. |
| Field replacement (breaking change, no compat layer) > Battery | in-code | `mimirheim/config/schema.py::class BatteryOutputsConfig(BaseModel)` |
| Field replacement (breaking change, no compat layer) > EV charger | in-code | `mimirheim/config/schema.py::class EvOutputsConfig(BaseModel)`. The rule that an enabled flag needs an explicit topic was dropped in plan 50. |
| Field replacement (breaking change, no compat layer) > PV | in-code | `mimirheim/config/schema.py::class PvOutputsConfig(BaseModel)` |
| Field replacement (breaking change, no compat layer) > DeviceSetpoint | in-code | `mimirheim/core/bundle.py::loadbalance_active: bool \| None` |
| Mode compatibility matrix (normative) | adr | Follows from the rules in `mimirheim/docs/adr/0008-single-closed-loop-enforcer.md`; the combinations are tested in `tests/unit/test_control_arbitration.py`. |
| Files to create/edit | obsolete | Heading without text of its own; its subsections have their own rows. |
| Files to create/edit > Tests (write first — all must fail before implementation) | in-code | `tests/unit/test_config_schema.py::def test_ev_loadbalance_and_zero_exchange_both_true_accepted` |
| Files to create/edit > Implementation | obsolete | File list for finished work. |
| Acceptance criteria | obsolete | Commands and checks for finished work, all covered by the test suite. |
| Notes for follow-up plans | obsolete | Order of work. |

### plans/done/43_mode_arbitration_and_authority_engine.md

| Section | Outcome | Where or why |
|---|---|---|
| Plan 43 — Arbitration engine, enforcer selection, and numeric robustness | obsolete | Title without text of its own. |
| Motivation | adr | `mimirheim/docs/adr/0008-single-closed-loop-enforcer.md` |
| Relevant IMPLEMENTATION_DETAILS sections | obsolete | Reading list for finished work, without content of its own. |
| Prerequisites | obsolete | Reading list for finished work, without content of its own. |
| Design | obsolete | Heading without text of its own; its subsections have their own rows. |
| Design > 1. New module: `mimirheim/core/control_arbitration.py` | in-code | `mimirheim/core/control_arbitration.py::def assign_control_authority` |
| Design > 2. Solve loop integration | in-code | `mimirheim/__main__.py::assign_control_authority(result, bundle, config)` |
| Design > 3. Delete `apply_zero_export_flags` | obsolete | The old function is gone from `mimirheim/core/post_process.py`. |
| Design > 4. Step classification | in-code | `mimirheim/config/schema.py::exchange_epsilon_kw: float` |
| Design > 5. Candidate eligibility | in-code | `mimirheim/core/control_arbitration.py::def _build_candidates`. Battery and hybrid rules became stricter later: `mimirheim/docs/specs/closed-loop-enforcer.md` |
| Design > 6. Scoring eligible candidates | adr | `mimirheim/docs/adr/0008-single-closed-loop-enforcer.md` |
| Design > 7. Hysteresis and dwell | adr | `mimirheim/docs/adr/0008-single-closed-loop-enforcer.md` |
| Design > 8. `loadbalance` mode for EV | ticket | Built, except that the charger still gets a power setpoint during load balancing. Ticket 32: Decide the setpoint of a load-balancing charger. The other rules are in `mimirheim/docs/adr/0008-single-closed-loop-enforcer.md`. |
| Design > 9. Config additions | in-code | `mimirheim/config/schema.py::class ControlConfig(BaseModel)` |
| Design > 10. EV `zero_exchange` unplugged fallback | in-code | `tests/unit/test_control_arbitration.py::def test_ev_excluded_when_unplugged` |
| Files to create/edit | obsolete | Heading without text of its own; its subsections have their own rows. |
| Files to create/edit > Tests (write first — all must fail before implementation) | in-code | `tests/unit/test_control_arbitration.py::def test_hysteresis_prevents_flapping` |
| Files to create/edit > Implementation | obsolete | File list for finished work. |
| Acceptance criteria | obsolete | Commands and checks for finished work, all covered by the test suite. |

### plans/done/44_mode_aware_solver_integration.md

| Section | Outcome | Where or why |
|---|---|---|
| Plan 44 — Solver accuracy documentation and exchange-shaping secondary term | obsolete | Title without text of its own. |
| Motivation | adr | `mimirheim/docs/adr/0008-single-closed-loop-enforcer.md` and `mimirheim/docs/adr/0003-objective-strategies.md` |
| Relevant IMPLEMENTATION_DETAILS sections | obsolete | Reading list for finished work, without content of its own. |
| Prerequisites | obsolete | Reading list for finished work, without content of its own. |
| Design | obsolete | Heading without text of its own; its subsections have their own rows. |
| Design > 1. No solver variable changes for closed-loop steps | adr | `mimirheim/docs/adr/0008-single-closed-loop-enforcer.md` |
| Design > 2. Optional exchange-shaping secondary term | adr | `mimirheim/docs/adr/0003-objective-strategies.md` |
| Design > 3. SOC continuity documentation | adr | `mimirheim/docs/adr/0008-single-closed-loop-enforcer.md` |
| Files to create/edit | obsolete | Heading without text of its own; its subsections have their own rows. |
| Files to create/edit > Tests (write first — all must fail before implementation) | in-code | `tests/unit/test_objective_builder.py::def test_exchange_shaping_weight_zero_excludes_secondary_term` |
| Files to create/edit > Implementation | obsolete | File list for finished work. |
| Acceptance criteria | obsolete | Commands and checks for finished work, all covered by the test suite. |

### plans/done/47_hioo_ha_discovery_device_json.md

| Section | Outcome | Where or why |
|---|---|---|
| Plan 47 — Rework mimirheim main app HA discovery to single-topic device JSON | obsolete | Title without text of its own. |
| Motivation | adr | `mimirheim/docs/adr/0010-one-discovery-message.md` |
| Critical design decisions | obsolete | Heading without text of its own; its subsections have their own rows. |
| Critical design decisions > Home Assistant version requirement | adr | `mimirheim/docs/adr/0010-one-discovery-message.md` |
| Critical design decisions > Single discovery topic per mimirheim instance | in-code | `mimirheim/io/ha_discovery.py::entity["platform"] = platform` |
| Critical design decisions > Availability is optional inside device JSON | adr | `mimirheim/docs/adr/0010-one-discovery-message.md` |
| Critical design decisions > The payload size concern is manageable | adr | `mimirheim/docs/adr/0010-one-discovery-message.md` |
| Relevant source locations | obsolete | File list for finished work. |
| Tests first | obsolete | Introduces the tests, which have their own rows. |
| Tests first > New test cases to add (replace old format-specific tests): | in-code | `tests/unit/test_ha_discovery.py::def test_component_unique_id_matches_map_key` |
| Tests first > Existing tests to update | obsolete | One-time replacement of old tests. |
| Implementation | obsolete | Heading without text of its own; its subsections have their own rows. |
| Implementation > `mimirheim/io/ha_discovery.py` — rewrite `publish_discovery()` | in-code | `mimirheim/io/ha_discovery.py::def publish_discovery` |
| Example config note | in-code | `mimirheim/config/example.yaml::Requires Home Assistant 2024.11 or later` |
| Acceptance criteria | obsolete | Commands and checks for finished work, all covered by the test suite. |

### plans/done/49_topic_autoderiv_global.md

| Section | Outcome | Where or why |
|---|---|---|
| Plan 49 — Auto-derive global system topics from `mqtt.topic_prefix` | obsolete | Title without text of its own. |
| Motivation | adr | `mimirheim/docs/adr/0009-topics-derived-in-the-config-model.md` |
| Relevant IMPLEMENTATION_DETAILS sections | obsolete | Reading list for finished work, without content of its own. |
| New convention: IMPLEMENTATION_DETAILS §12 | obsolete | Announced a documentation section, which exists. |
| Critical design decisions | obsolete | Heading without text of its own; its subsections have their own rows. |
| Critical design decisions > Derivation in the schema, not the IO layer | adr | `mimirheim/docs/adr/0009-topics-derived-in-the-config-model.md` |
| Critical design decisions > `model_validator(mode="after")` can mutate Pydantic v2 models | in-code | `mimirheim/config/schema.py::def _derive_global_topics` |
| Critical design decisions > `OutputsConfig` fields change from required `str` to `str \| None` | in-code | `mimirheim/config/schema.py::class OutputsConfig(BaseModel)` |
| Critical design decisions > `OutputsConfig` validator remains in `MimirheimConfig`, not inside `OutputsConfig` | in-code | `mimirheim/config/schema.py::def _derive_global_topics` |
| Critical design decisions > `reporting.notify_topic` default is fixed | in-code | `tests/unit/test_config_schema.py::def test_reporting_notify_topic_uses_custom_prefix` |
| Naming convention (global topics) | in-code | `mimirheim_helpers/common/helper_common/topics.py` |
| Relevant source locations | obsolete | File list for finished work. |
| Tests first | in-code | `tests/unit/test_config_schema.py::def test_outputs_all_derived_from_prefix` |
| Implementation | obsolete | Heading without text of its own; its subsections have their own rows. |
| Implementation > `mimirheim/config/schema.py` | obsolete | Heading without text of its own; its subsections have their own rows. |
| Implementation > `mimirheim/config/schema.py` > `OutputsConfig` | in-code | `mimirheim/config/schema.py::class OutputsConfig(BaseModel)` |
| Implementation > `mimirheim/config/schema.py` > `ReportingConfig` | in-code | `mimirheim/config/schema.py::class ReportingConfig(BaseModel)` |
| Implementation > `mimirheim/config/schema.py` > `MimirheimConfig` — new validator | in-code | `mimirheim/config/schema.py::def _derive_global_topics` |
| Implementation > `mimirheim/config/schema.py` > `MimirheimConfig.__doc__` and field docstrings | obsolete | Docstring instruction. Finished work. |
| Implementation > `mimirheim/io/mqtt_client.py` | in-code | `mimirheim/io/mqtt_client.py::config.inputs.prices` |
| Implementation > `mimirheim/config/example.yaml` | in-code | `mimirheim/config/example.yaml` |
| Implementation > `IMPLEMENTATION_DETAILS.md` — new §12 | in-code | `README.md::### Topic naming convention` |
| Implementation > `README.md` | in-code | `README.md` |
| Acceptance criteria | obsolete | Commands and checks for finished work, all covered by the test suite. |

### plans/done/50_topic_autoderiv_devices.md

| Section | Outcome | Where or why |
|---|---|---|
| Plan 50 — Auto-derive all device-level topics — the MQTT topic naming convention | obsolete | Title without text of its own. |
| Motivation | adr | `mimirheim/docs/adr/0009-topics-derived-in-the-config-model.md` |
| Relevant IMPLEMENTATION_DETAILS sections | obsolete | Reading list for finished work, without content of its own. |
| Prerequisites | obsolete | Reading list for finished work, without content of its own. |
| Critical design decisions | obsolete | Heading without text of its own; its subsections have their own rows. |
| Critical design decisions > Derivation is the only change; readiness and IO are unaffected | in-code | `mimirheim/config/schema.py::def _derive_device_topics` |
| Critical design decisions > Per-device capability validators are removed | adr | `mimirheim/docs/adr/0009-topics-derived-in-the-config-model.md` |
| Critical design decisions > `SocTopicConfig.topic` becomes `str \| None` | in-code | `mimirheim/config/schema.py::class SocTopicConfig(BaseModel)` |
| Critical design decisions > `DeferrableLoadConfig` required topic fields become optional | in-code | `tests/unit/test_config_schema.py::def test_deferrable_window_earliest_topic_derived` |
| Critical design decisions > Why "owning" the input namespace matters | adr | `mimirheim/docs/adr/0009-topics-derived-in-the-config-model.md` |
| Complete device-level topic naming convention | obsolete | Heading without text of its own; its subsections have their own rows. |
| Complete device-level topic naming convention > Input topics | in-code | `mimirheim_helpers/common/helper_common/topics.py` |
| Complete device-level topic naming convention > Output topics | adr | Topics exist for capabilities that are off: `mimirheim/docs/adr/0009-topics-derived-in-the-config-model.md` |
| Relevant source locations | obsolete | File list for finished work. |
| Tests first | in-code | `tests/unit/test_config_schema.py::def test_custom_prefix_propagates_to_all_device_topics` |
| Implementation | obsolete | Heading without text of its own; its subsections have their own rows. |
| Implementation > `mimirheim/config/schema.py` — field changes | obsolete | Heading without text of its own; its subsections have their own rows. |
| Implementation > `mimirheim/config/schema.py` — field changes > `SocTopicConfig` | in-code | `mimirheim/config/schema.py::class SocTopicConfig(BaseModel)` |
| Implementation > `mimirheim/config/schema.py` — field changes > `EvInputsConfig` | in-code | `mimirheim/config/schema.py::plugged_in_topic: str \| None` |
| Implementation > `mimirheim/config/schema.py` — field changes > `BatteryOutputsConfig` | obsolete | Said that this model needs no change. |
| Implementation > `mimirheim/config/schema.py` — field changes > `EvOutputsConfig` | obsolete | Said that this model needs no change. |
| Implementation > `mimirheim/config/schema.py` — field changes > `PvConfig` | in-code | `mimirheim/config/schema.py::topic_forecast: str \| None` |
| Implementation > `mimirheim/config/schema.py` — field changes > `StaticLoadConfig` | in-code | `mimirheim/config/schema.py::class StaticLoadConfig(BaseModel)` |
| Implementation > `mimirheim/config/schema.py` — field changes > `HybridInverterConfig` | in-code | `mimirheim/config/schema.py::topic_pv_forecast: str \| None` |
| Implementation > `mimirheim/config/schema.py` — field changes > `DeferrableLoadConfig` | in-code | `mimirheim/config/schema.py::topic_window_earliest: str \| None` |
| Implementation > `mimirheim/config/schema.py` — field changes > `ThermalBoilerInputsConfig` | in-code | `mimirheim/config/schema.py::class ThermalBoilerInputsConfig(BaseModel)` |
| Implementation > `mimirheim/config/schema.py` — field changes > `SpaceHeatingInputsConfig` | in-code | `mimirheim/config/schema.py::topic_heat_produced_today_kwh: str \| None` |
| Implementation > `mimirheim/config/schema.py` — field changes > `CombiHeatPumpInputsConfig` | in-code | `mimirheim/config/schema.py::class CombiHeatPumpInputsConfig(BaseModel)` |
| Implementation > `mimirheim/config/schema.py` — field changes > `BuildingThermalInputsConfig` | in-code | `mimirheim/config/schema.py::class BuildingThermalInputsConfig(BaseModel)` |
| Implementation > `mimirheim/config/schema.py` — remove per-device validators | obsolete | The four validators are gone. |
| Implementation > `mimirheim/config/schema.py` — new `_derive_device_topics` validator | in-code | `mimirheim/config/schema.py::def _derive_device_topics` |
| Implementation > `mimirheim/config/example.yaml` — rewrite device sections | in-code | `mimirheim/config/example.yaml` |
| Implementation > `IMPLEMENTATION_DETAILS.md` — extend §12 | in-code | `README.md::### Minimal example` |
| Implementation > `README.md` | in-code | `README.md` |
| Golden files and scenario configs | obsolete | One-time check that the scenarios did not change. |
| Acceptance criteria | obsolete | Commands and checks for finished work, all covered by the test suite. |

### plans/done/54_hybrid_inverter_feature_parity.md

| Section | Outcome | Where or why |
|---|---|---|
| Plan 54 — Hybrid inverter feature parity with Battery and PV devices | obsolete | Title without text of its own. |
| Motivation | adr | What was missing is built. PV control was left out on purpose: `mimirheim/docs/adr/0005-storage-model-choices.md` |
| Relevant source locations | obsolete | File list for finished work. |
| IMPLEMENTATION_DETAILS sections | obsolete | Reading list for finished work, without content of its own. |
| Design decisions | obsolete | Heading without text of its own; its subsections have their own rows. |
| Design decisions > 1. `terminal_soc_var()` is a one-liner | in-code | `mimirheim/devices/hybrid_inverter.py::def stored_energy` |
| Design decisions > 2. `optimal_lower_soc_kwh` and `_soc_low` variables follow Battery exactly | in-code | `mimirheim/devices/hybrid_inverter.py::self._soc_low[t] >= cfg.optimal_lower_soc_kwh - within_range[t]` |
| Design decisions > 3. SOC derating constraints are DC-bus side, not AC side | adr | Limits apply on the DC side: `mimirheim/docs/adr/0005-storage-model-choices.md` |
| Design decisions > 4. Min power floors follow Battery exactly | in-code | `mimirheim/devices/hybrid_inverter.py::self.bat_charge_dc[t] >= cfg.min_charge_kw * self.mode[t]` |
| Design decisions > 5. `capabilities` and `outputs` config classes are new, minimal | in-code | `mimirheim/config/schema.py::class HybridInverterCapabilitiesConfig(BaseModel)` |
| Design decisions > 6. `model_builder` adds `zero_exchange_active` to hybrid setpoints | in-code | `mimirheim/devices/hybrid_inverter.py::zero_exchange_active=False if self.config.capabilities.zero_exchange else None` |
| Design decisions > 7. Publisher adds a hybrid inverter `exchange_mode` publishing block | in-code | `mimirheim/io/device_outputs.py::def _exchange_mode` |
| Design decisions > 8. `objective_terms()` wear cost uses AC net power | adr | Changed on 2026-12-30: only what enters and leaves the battery counts. `mimirheim/docs/adr/0005-storage-model-choices.md` |
| Design decisions > 9. Config validators follow Battery's `_validate_derating` | in-code | `tests/unit/test_config_schema.py::class TestHybridInverterConfigStorageFields` |
| TDD workflow | obsolete | Heading without text of its own; its subsections have their own rows. |
| TDD workflow > Step 1 — write failing tests | obsolete | Heading without text of its own; its subsections have their own rows. |
| TDD workflow > Step 1 — write failing tests > `tests/unit/test_config_schema.py` — new class `TestHybridInverterConfig` | in-code | `tests/unit/test_config_schema.py::class TestHybridInverterConfigStorageFields` |
| TDD workflow > Step 1 — write failing tests > `tests/unit/test_hybrid_inverter_constraints.py` — add new test functions | in-code | `tests/unit/test_hybrid_inverter_constraints.py::def test_discharge_derating_limits_power_near_min_soc` |
| TDD workflow > Step 1 — write failing tests > `tests/unit/test_mqtt_publisher.py` — add hybrid inverter zero-exchange test | in-code | `tests/unit/test_mqtt_publisher.py::def test_hybrid_exchange_mode_not_published_when_capability_false` |
| TDD workflow > Step 2 — implement | obsolete | Heading without text of its own; its subsections have their own rows. |
| TDD workflow > Step 2 — implement > 2a. `mimirheim/config/schema.py` | in-code | `mimirheim/config/schema.py::class HybridInverterConfig(BaseModel)` |
| TDD workflow > Step 2 — implement > 2b. `mimirheim/devices/hybrid_inverter.py` | in-code | `mimirheim/devices/hybrid_inverter.py::def add_constraints` |
| TDD workflow > Step 2 — implement > 2c. `mimirheim/core/model_builder.py` | in-code | `mimirheim/devices/hybrid_inverter.py::zero_exchange_active=False if self.config.capabilities.zero_exchange else None` |
| TDD workflow > Step 2 — implement > 2d. `mimirheim/io/mqtt_publisher.py` | in-code | `mimirheim/io/device_outputs.py::def _exchange_mode` |
| TDD workflow > Step 3 — verify | obsolete | Commands and checks for finished work, all covered by the test suite. |
| Acceptance criteria | in-code | All 16 unticked boxes were checked and are built: `mimirheim/devices/hybrid_inverter.py`, `mimirheim/config/schema.py::class HybridInverterConfig(BaseModel)`, `mimirheim/io/device_outputs.py::def _exchange_mode` and their tests. |
| Out of scope | adr | `mimirheim/docs/adr/0005-storage-model-choices.md` |

### plans/done/55_hybrid_inverter_post_solve_integration.md

| Section | Outcome | Where or why |
|---|---|---|
| Plan 55 — Hybrid inverter post-solve integration gaps | obsolete | Title without text of its own. |
| Motivation | obsolete | List of gaps, all closed in the sections below. |
| Relevant source locations | obsolete | File list for finished work. |
| IMPLEMENTATION_DETAILS sections | obsolete | Reading list for finished work, without content of its own. |
| Design decisions | obsolete | Heading without text of its own; its subsections have their own rows. |
| Design decisions > D1. Hybrid inverter type priority sits between EV and PV in arbitration | in-code | `mimirheim/devices/hybrid_inverter.py::enforcer_priority: ClassVar[int] = 2` |
| Design decisions > D2. `_max_charge_kw` for hybrid inverters uses `max_charge_kw` from config | in-code | `tests/unit/test_control_arbitration.py::def test_hybrid_inverter_max_charge_kw_uses_ac_side` |
| Design decisions > D3. `_efficiency_at_power` for hybrid inverters uses `inverter_efficiency` | in-code | `tests/unit/test_control_arbitration.py::def test_hybrid_inverter_efficiency_uses_inverter_efficiency` |
| Design decisions > D4. Wear cost lookup in `_build_candidates` adds a hybrid inverter branch | in-code | `tests/unit/test_control_arbitration.py::def test_hybrid_inverter_wear_cost_penalises_selection` |
| Design decisions > D5. `_build_idle_result` must zero hybrid inverter kW | in-code | `mimirheim/devices/hybrid_inverter.py::def idle_power_kw` |
| Design decisions > D6. `_compute_soc_credit` uses `hybrid_inverter_inputs` SOC delta | adr | Read the solved state of charge, do not add up AC power: `mimirheim/docs/adr/0005-storage-model-choices.md`. The value is now `soc_kwh` on each device setpoint instead of a separate field. |
| Design decisions > D7. F4 and F5 are mechanical changes, no design risk | in-code | `mimirheim/io/mqtt_client.py::_DEBOUNCE_SECONDS: float` |
| TDD workflow | obsolete | Heading without text of its own; its subsections have their own rows. |
| TDD workflow > Step 1 — Run the baseline | obsolete | Commands and checks for finished work, all covered by the test suite. |
| TDD workflow > Step 2 — Write failing tests | obsolete | Heading without text of its own; its subsections have their own rows. |
| TDD workflow > Step 2 — Write failing tests > `tests/unit/test_control_arbitration.py` | in-code | `tests/unit/test_control_arbitration.py::def test_type_priority` |
| TDD workflow > Step 2 — Write failing tests > `tests/unit/test_post_process.py` | in-code | `tests/unit/test_post_process.py::def test_the_panels_of_a_hybrid_inverter_count_for_the_export_limit` |
| TDD workflow > Step 2 — Write failing tests > `tests/unit/test_model_builder.py` | in-code | `tests/unit/test_model_builder.py::def test_soc_credit_of_a_hybrid_inverter_follows_the_cell_not_the_ac_side` |
| TDD workflow > Step 3 — Implement F4 and F5 (mqtt_client.py) | in-code | `mimirheim/io/mqtt_client.py::_connect_flags` |
| TDD workflow > Step 4 — Implement F2 (`post_process.py`) | in-code | `mimirheim/devices/contract.py::def idle_power_kw` |
| TDD workflow > Step 5 — Implement F3 (`model_builder.py` + `bundle.py`) | obsolete | Heading without text of its own; its subsections have their own rows. |
| TDD workflow > Step 5 — Implement F3 (`model_builder.py` + `bundle.py`) > 5a. Extend `ScheduleStep` in `bundle.py` | in-code | Built as a field on the device setpoint: `mimirheim/core/bundle.py::soc_kwh: float \| None` |
| TDD workflow > Step 5 — Implement F3 (`model_builder.py` + `bundle.py`) > 5b. Populate `device_soc_kwh` in `build_and_solve` | in-code | `mimirheim/devices/battery.py::soc_kwh=ctx.solver.var_value(self.soc[t])` |
| TDD workflow > Step 5 — Implement F3 (`model_builder.py` + `bundle.py`) > 5c. Rewrite `_compute_soc_credit` to use `device_soc_kwh` | in-code | `mimirheim/core/model_builder.py::def _compute_soc_credit` |
| TDD workflow > Step 6 — Implement F1 (`control_arbitration.py`) | obsolete | Heading without text of its own; its subsections have their own rows. |
| TDD workflow > Step 6 — Implement F1 (`control_arbitration.py`) > 6a. `_TYPE_PRIORITY` | in-code | `mimirheim/core/enforcement.py::enforcer_priority` |
| TDD workflow > Step 6 — Implement F1 (`control_arbitration.py`) > 6b. `_max_charge_kw` — add hybrid inverter branch | in-code | `mimirheim/devices/hybrid_inverter.py::def enforcer_headroom_kw` |
| TDD workflow > Step 6 — Implement F1 (`control_arbitration.py`) > 6c. `_efficiency_at_power` — add hybrid inverter branch | in-code | `mimirheim/devices/hybrid_inverter.py::def enforcer_efficiency` |
| TDD workflow > Step 6 — Implement F1 (`control_arbitration.py`) > 6d. Wear cost in `_build_candidates` — add hybrid inverter branch | in-code | `mimirheim/devices/hybrid_inverter.py::def enforcer_wear_eur_per_kwh` |
| TDD workflow > Step 6 — Implement F1 (`control_arbitration.py`) > 6e. `_collect_zex_capable` — add hybrid inverter iteration | adr | That a hybrid enforcer does not switch off load balancing is a known limitation: `mimirheim/docs/adr/0008-single-closed-loop-enforcer.md` |
| TDD workflow > Step 7 — Full test suite | obsolete | Commands and checks for finished work, all covered by the test suite. |
| Files to create or edit | obsolete | File list for finished work. |
| Acceptance criteria | in-code | All 8 unticked boxes were checked and are built. The field for the state of charge is on the device setpoint instead of the step: `mimirheim/core/bundle.py::soc_kwh: float \| None`, `tests/unit/test_control_arbitration.py::def test_hybrid_inverter_selected_as_enforcer_when_only_candidate`, `tests/unit/test_post_process.py::def test_idle_hybrid_inverter_delivers_what_its_panels_give`, `tests/unit/test_model_builder.py::def test_soc_credit_counts_a_hybrid_inverter_charging_from_its_own_panels` |

### plans/done/61_setpoint_forecast_attributes.md

| Section | Outcome | Where or why |
|---|---|---|
| Plan 61 — Solver forecast attributes on HA setpoint sensors | obsolete | Title without text of its own. |
| Purpose | adr | `mimirheim/docs/adr/0010-one-discovery-message.md` |
| Relevant IMPLEMENTATION_DETAILS sections | obsolete | Reading list for finished work, without content of its own. |
| Scope | obsolete | Scope of this step. |
| Decisions | obsolete | Heading without text of its own; its subsections have their own rows. |
| Decisions > Source topic | adr | `mimirheim/docs/adr/0010-one-discovery-message.md` |
| Decisions > Template strategy | in-code | `mimirheim/io/ha_discovery.py::if has_charge` |
| Decisions > Template shape per device type | in-code | `mimirheim/io/ha_discovery.py::_GRID_ATTR_TEMPLATE`. The two grid sensors became one, with the keys `import` and `export`. |
| Decisions > Device type classification in ha_discovery.py | in-code | `mimirheim/io/device_outputs.py::has_charge: bool` |
| Decisions > `enabled_by_default` | obsolete | Said that a default is not changed. |
| Decisions > HA recorder and attribute size | adr | `mimirheim/docs/adr/0010-one-discovery-message.md` |
| Files to create or edit | obsolete | File list for finished work. |
| TDD workflow | obsolete | Heading without text of its own; its subsections have their own rows. |
| TDD workflow > Step 0 — add jinja2 as a dev dependency | adr | Why the tests run the templates: `mimirheim/docs/adr/0010-one-discovery-message.md` |
| TDD workflow > Step 1 — write failing tests | in-code | `tests/unit/test_ha_discovery.py::def test_battery_template_values_match_schedule` |
| TDD workflow > Step 2 — implement in ha_discovery.py | in-code | `mimirheim/io/ha_discovery.py::"json_attributes_topic": config.outputs.schedule` |
| TDD workflow > Step 3 — run the full test suite | obsolete | Commands and checks for finished work, all covered by the test suite. |
| TDD workflow > Step 4 — documentation updates | in-code | `README.md::Forecast attributes for charting`. The wiki, a separate repository, has the note as well. |
| Acceptance criteria | in-code | All 17 unticked boxes were checked and are built, with one grid sensor instead of two: `mimirheim/io/ha_discovery.py::_GRID_ATTR_TEMPLATE`, `tests/unit/test_ha_discovery.py::def test_template_handles_empty_schedule`, `pyproject.toml::jinja2` and `README.md::Forecast attributes for charting` |

### plans/done/63_config_output_capability_properties.md

| Section | Outcome | Where or why |
|---|---|---|
| Plan 63 — Computed output-capability properties on device config models | obsolete | Title without text of its own. |
| Purpose | adr | `mimirheim/docs/adr/0010-one-discovery-message.md` |
| Relevant IMPLEMENTATION_DETAILS sections | obsolete | Reading list for finished work, without content of its own. |
| Scope | obsolete | Scope of this step. |
| Properties to add | obsolete | Heading without text of its own; its subsections have their own rows. |
| Properties to add > `BatteryConfig` | in-code | `mimirheim/config/schema.py::def has_exchange_mode_output` |
| Properties to add > `EvConfig` | in-code | `mimirheim/config/schema.py::def has_loadbalance_output` |
| Properties to add > `PvConfig` | in-code | `mimirheim/config/schema.py::def is_controllable` |
| Properties to add > `HybridInverterConfig` | in-code | `tests/unit/test_config_schema.py::def test_hybrid_has_exchange_mode_output_true_when_cap_and_topic_set` |
| Callers to update | obsolete | Heading without text of its own; its subsections have their own rows. |
| Callers to update > `mimirheim/io/mqtt_publisher.py` | in-code | `mimirheim/io/device_outputs.py::config.has_exchange_mode_output` |
| Callers to update > `mimirheim/io/ha_discovery.py` | in-code | `mimirheim/io/device_outputs.py::yield from _exchange_mode_entity(name, config)` |
| TDD workflow | obsolete | Heading without text of its own; its subsections have their own rows. |
| TDD workflow > Step 1 — Confirm baseline | obsolete | Commands and checks for finished work, all covered by the test suite. |
| TDD workflow > Step 2 — Write tests (red) | in-code | `tests/unit/test_config_schema.py::class TestOutputCapabilityProperties` |
| TDD workflow > Step 3 — Implement properties (green) | in-code | `mimirheim/config/schema.py::def has_power_limit_output` |
| TDD workflow > Step 4 — Update callers | obsolete | Commands and checks for finished work, all covered by the test suite. |
| TDD workflow > Step 5 — Final check | obsolete | Commands and checks for finished work, all covered by the test suite. |
| Acceptance criteria | obsolete | Commands and checks for finished work, all covered by the test suite. |

### plans/done/66_battery_soc_ratchet.md

| Section | Outcome | Where or why |
|---|---|---|
| 66 — Periodic climb to 100% SOC (battery care) | obsolete | Title without text of its own. |
| 1. Ground truth: what BatteryLife actually does | adr | `mimirheim/docs/adr/0011-periodic-full-charge.md` |
| 2. What we keep, what we change, and why | adr | `mimirheim/docs/adr/0011-periodic-full-charge.md` |
| 2. What we keep, what we change, and why > The deviation that matters: floor plus deadline | adr | `mimirheim/docs/adr/0011-periodic-full-charge.md` |
| 2. What we keep, what we change, and why > Where the deadline step comes from | adr | `mimirheim/docs/adr/0011-periodic-full-charge.md`. The details of the extra solve are in `mimirheim/core/model_builder.py::def _probe_care_targets`. |
| 2. What we keep, what we change, and why > Infeasibility trap in the floor | adr | `mimirheim/docs/adr/0011-periodic-full-charge.md` |
| 3. Where the state lives | adr | `mimirheim/docs/adr/0011-periodic-full-charge.md` |
| 4. Config sketch | in-code | `mimirheim/config/schema.py::class SocRatchetConfig(BaseModel)` |
| 5. Tests required | in-code | `tests/unit/test_battery_care_solver.py` and `tests/unit/test_battery_care.py::def test_floor_is_capped` |
| 6. The open question, and how it was settled | adr | `mimirheim/docs/adr/0011-periodic-full-charge.md` |
| 7. Known limitations, accepted deliberately | adr | `mimirheim/docs/adr/0011-periodic-full-charge.md` |
| 8. What was built | in-code | `mimirheim/core/battery_care.py::def care_plan` |

### plans/done/67_soc_ratchet_hold.md

| Section | Outcome | Where or why |
|---|---|---|
| 67 — Hold at the top, and plan for 100% (soc_ratchet) | obsolete | Title without text of its own. |
| 1. Ground truth | adr | `mimirheim/docs/adr/0011-periodic-full-charge.md` |
| 2. Decisions | adr | `mimirheim/docs/adr/0011-periodic-full-charge.md` |
| 3. Tests first | in-code | `tests/unit/test_config_schema.py::def test_soc_ratchet_rejects_a_target_below_the_full_threshold` and `mimirheim/core/battery_care.py::def track_full_charge` |
| 4. Files | obsolete | File list for finished work. |
| 5. Acceptance | obsolete | Commands and checks for finished work, all covered by the test suite. |
| 6. Known and out of scope | adr | `mimirheim/docs/adr/0011-periodic-full-charge.md` |

### plans/done/68_condense_code_comments.md

| Section | Outcome | Where or why |
|---|---|---|
| Step 68 — Condense code comments and docstrings | obsolete | Title without text of its own. |
| Why | in-code | The resulting rule is `CLAUDE.md::Comment every non-trivial constraint and variable` |
| Relevant IMPLEMENTATION_DETAILS sections | obsolete | Reading list for finished work, without content of its own. |
| Step 0 — Split IMPLEMENTATION_DETAILS.md into an index + per-section files (done) | obsolete | The split was done. |
| Step 1 — Update CLAUDE.md's comment rule (done) | in-code | `CLAUDE.md::Comment every non-trivial constraint and variable` |
| Step 2 — Per-file condensation pass (done) | obsolete | List of files that were processed. Finished work. |
| Deferred (out of scope for this step) | obsolete | A warning not to shorten schema docstrings without looking at `scripts/extract_config_docs.py`, which builds the wiki pages from them. The script says so itself. |
| Results | obsolete | Report of the finished step. |
| Acceptance criteria | obsolete | Commands and checks for finished work, all covered by the test suite. |

## helpers

### plans/done/39_config_editor_service.md

| Section | Outcome | Where or why |
|---|---|---|
| Step 39 — Config editor service: foundation, CRUD component, batteries, PV proof | obsolete | Title without text of its own. |
| Purpose | obsolete | Describes the first config editor, a page in JavaScript with a JSON interface. It was replaced by pages that the server renders (mimirheim_shared ADR-0003). |
| References | obsolete | Reading list for finished work, without content of its own. |
| Architecture overview | obsolete | Describes the first config editor, a page in JavaScript with a JSON interface. It was replaced by pages that the server renders (mimirheim_shared ADR-0003). |
| Architecture overview > Why stdlib `http.server` rather than FastAPI | adr | `mimirheim_helpers/docs/adr/0009-config-editor-is-a-small-server-without-login.md::FastAPI with uvicorn` |
| Architecture overview > No build step for the frontend | adr | `mimirheim_helpers/docs/adr/0009-config-editor-is-a-small-server-without-login.md::No build step for the browser part`. The editor now loads Bootstrap, from its own package. |
| Files to create | obsolete | File list for finished work. |
| Files to modify | obsolete | File list for finished work. |
| Editor service config model (`config.py`) | in-code | `mimirheim_helpers/config_editor/config_editor/config.py::class ConfigEditorConfig(BaseModel)`. The config directory setting is gone, because the editor no longer writes files itself. |
| HTTP API | obsolete | Heading without text of its own; its subsections have their own rows. |
| HTTP API > `GET /` | in-code | The first page now lists the programs that can be configured: `mimirheim_helpers/config_editor/config_editor/server.py::def _render_index` |
| HTTP API > `GET /static/<filename>` | in-code | `mimirheim_helpers/config_editor/tests/unit/test_server.py::def test_static_asset_disallowed_extension_is_rejected`, `mimirheim_helpers/config_editor/tests/unit/test_server.py::def test_static_asset_path_traversal_is_rejected` |
| HTTP API > `GET /api/schema` | obsolete | Describes the first config editor, a page in JavaScript with a JSON interface. It was replaced by pages that the server renders (mimirheim_shared ADR-0003). |
| HTTP API > `GET /api/config` | obsolete | Describes the first config editor, a page in JavaScript with a JSON interface. It was replaced by pages that the server renders (mimirheim_shared ADR-0003). |
| HTTP API > `POST /api/config` | adr | Atomic writing: `mimirheim_shared/docs/adr/0015-saving-keeps-comments.md::Writing is atomic`. The JSON interface was replaced by a form. |
| Frontend architecture (`app.js`) | obsolete | Describes the first config editor, a page in JavaScript with a JSON interface. It was replaced by pages that the server renders (mimirheim_shared ADR-0003). |
| Frontend architecture (`app.js`) > Schema reader | obsolete | Describes the first config editor, a page in JavaScript with a JSON interface. It was replaced by pages that the server renders (mimirheim_shared ADR-0003). |
| Frontend architecture (`app.js`) > Form builder | obsolete | Describes the first config editor, a page in JavaScript with a JSON interface. It was replaced by pages that the server renders (mimirheim_shared ADR-0003). |
| Frontend architecture (`app.js`) > CRUD component | obsolete | Describes the first config editor, a page in JavaScript with a JSON interface. It was replaced by pages that the server renders (mimirheim_shared ADR-0003). |
| Frontend architecture (`app.js`) > Tab bar | obsolete | Describes the first config editor, a page in JavaScript with a JSON interface. It was replaced by pages that the server renders (mimirheim_shared ADR-0003). |
| s6 service (`container/etc/s6-overlay/s6-rc.d/config-editor/run`) | adr | A service starts only when its environment variable is "true", not when its file exists: `mimirheim_shared/docs/adr/0013-container-enablement-env-var-only-fail-closed.md` |
| Tests | obsolete | Heading without text of its own; its subsections have their own rows. |
| Tests > `tests/unit/test_config_editor_server.py` | obsolete | Describes the first config editor, a page in JavaScript with a JSON interface. It was replaced by pages that the server renders (mimirheim_shared ADR-0003). |
| Tests > `tests/unit/test_config_editor_crud_generic.py` | obsolete | Describes the first config editor, a page in JavaScript with a JSON interface. It was replaced by pages that the server renders (mimirheim_shared ADR-0003). |
| Wiki page (`wiki/Helpers/Config-Editor.md`) | obsolete | Instructions for a wiki page. The page exists in the wiki, which is a separate repository. |
| Acceptance criteria | obsolete | Checks of the first config editor, which was replaced. That a program without its switch does not start is recorded in mimirheim_shared ADR-0013. |
| Commit | obsolete | Instructions for branches and commits of finished work. |

### plans/done/40_config_editor_completion.md

| Section | Outcome | Where or why |
|---|---|---|
| Step 40 — Config editor completion: remaining devices and helper tabs | obsolete | Title without text of its own. |
| Purpose | obsolete | Describes the first config editor, a page in JavaScript with a JSON interface. It was replaced by pages that the server renders (mimirheim_shared ADR-0003). |
| References | obsolete | Reading list for finished work, without content of its own. |
| Remaining device tabs | obsolete | Describes the first config editor, a page in JavaScript with a JSON interface. It was replaced by pages that the server renders (mimirheim_shared ADR-0003). |
| Helper tabs | obsolete | Describes the first config editor, a page in JavaScript with a JSON interface. It was replaced by pages that the server renders (mimirheim_shared ADR-0003). |
| Helper tabs > Helper tabs | obsolete | Describes the first config editor, a page in JavaScript with a JSON interface. It was replaced by pages that the server renders (mimirheim_shared ADR-0003). |
| Helper tabs > Baseload tab — variant selector | obsolete | The three base load helpers were mutually exclusive in the first editor. The editor no longer switches services on or off, and each helper can now fill its own static load. |
| New API endpoints | obsolete | Heading without text of its own; its subsections have their own rows. |
| New API endpoints > `GET /api/helper-configs` | obsolete | Describes the first config editor, a page in JavaScript with a JSON interface. It was replaced by pages that the server renders (mimirheim_shared ADR-0003). |
| New API endpoints > `POST /api/helper-config/<filename>` | obsolete | Describes the first config editor, a page in JavaScript with a JSON interface. It was replaced by pages that the server renders (mimirheim_shared ADR-0003). |
| New API endpoints > `GET /api/helper-schemas` | obsolete | Describes the first config editor, a page in JavaScript with a JSON interface. It was replaced by pages that the server renders (mimirheim_shared ADR-0003). |
| Files to modify | obsolete | File list for finished work. |
| Tests | obsolete | Heading without text of its own; its subsections have their own rows. |
| Tests > `tests/unit/test_config_editor_server.py` additions | obsolete | Describes the first config editor, a page in JavaScript with a JSON interface. It was replaced by pages that the server renders (mimirheim_shared ADR-0003). |
| Tab ordering in the UI | obsolete | Tab order of the first config editor. Each program now has its own page, with tabs from its form description. |
| Wiki updates | obsolete | Heading without text of its own; its subsections have their own rows. |
| Wiki updates > `wiki/Helpers/Config-Editor.md` extension | obsolete | Instructions for a wiki page. The page exists in the wiki, which is a separate repository. |
| Wiki updates > `wiki/Quick-Start.md` addition | obsolete | Instructions for a wiki page. The page exists in the wiki, which is a separate repository. |
| Acceptance criteria | obsolete | Checks of the first config editor, which was replaced. The current editor writes no files and accepts no file names. |
| Commit | obsolete | Instructions for branches and commits of finished work. |

### plans/done/40_scheduler_apscheduler_rewrite.md

| Section | Outcome | Where or why |
|---|---|---|
| Plan 40 — Rewrite scheduler to use APScheduler | obsolete | Title without text of its own. |
| Motivation | adr | `mimirheim_helpers/docs/adr/0002-scheduler-uses-a-library.md::two timing bugs` |
| Relevant documentation | obsolete | Reading list for finished work, without content of its own. |
| Decision: APScheduler version | adr | `mimirheim_helpers/docs/adr/0002-scheduler-uses-a-library.md::Version 3, not 4` |
| Decision: config format | adr | The plan's claim that cron expressions are read the same way was wrong and was corrected: `mimirheim_helpers/docs/adr/0002-scheduler-uses-a-library.md::Day of the week follows standard cron` |
| Files to create or modify | obsolete | File list for finished work. |
| New `scheduler/loop.py` design | in-code | `mimirheim_helpers/scheduler/scheduler/loop.py::def run(` |
| New tests in `tests/unit/test_loop.py` | obsolete | Heading without text of its own; its subsections have their own rows. |
| New tests in `tests/unit/test_loop.py` > Tests to write (before implementing) | in-code | `mimirheim_helpers/scheduler/tests/unit/test_loop.py::def test_run_registers_cron_triggers`, `mimirheim_helpers/scheduler/tests/unit/test_loop.py::def test_a_firing_schedule_publishes_an_empty_trigger_to_its_topic` |
| APScheduler logging | in-code | `mimirheim_helpers/scheduler/tests/unit/test_main.py::def test_apscheduler_is_quietened_to_warning` |
| Acceptance criteria | obsolete | Checks for finished work. The croniter package is gone and the tests exist. Starting the program against a broker was a manual check. |
| TDD workflow | obsolete | Order of work for finished work, or a step without content of its own. |

### plans/done/41_pv_ml_forecast_helper.md

| Section | Outcome | Where or why |
|---|---|---|
| Plan 41 — ML-based PV forecast helper (pv_ml_learner) | obsolete | Title without text of its own. |
| Overview | adr | `mimirheim_helpers/docs/adr/0006-pv-forecast-learned-from-own-production.md::## Context` |
| Critical concerns — read before implementing anything | obsolete | Heading without text of its own; its subsections have their own rows. |
| Critical concerns — read before implementing anything > 1. Meteoserver API | obsolete | Describes data from KNMI or Meteoserver, which Open-Meteo replaced in #236. |
| Critical concerns — read before implementing anything > 2. KNMI data access via knmi-py | obsolete | Describes data from KNMI or Meteoserver, which Open-Meteo replaced in #236. |
| Critical concerns — read before implementing anything > 3. Training window and Home Assistant database access | adr | `mimirheim_helpers/docs/adr/0006-pv-forecast-learned-from-own-production.md::Raw sensor states from Home Assistant`. The tables are called `statistics` and `statistics_meta`, not `long_term_statistics`. |
| Critical concerns — read before implementing anything > 4. Cold start and minimum seasonal coverage | adr | `mimirheim_helpers/docs/adr/0006-pv-forecast-learned-from-own-production.md::twelve different calendar months` |
| Critical concerns — read before implementing anything > 5. Night-hour detection via measured irradiance | adr | `mimirheim_helpers/docs/adr/0006-pv-forecast-learned-from-own-production.md::Night is decided by radiation`. The radiation now comes from Open-Meteo. |
| Critical concerns — read before implementing anything > 6. Feature alignment between training and inference | adr | `mimirheim_helpers/docs/adr/0006-pv-forecast-learned-from-own-production.md::Units are converted when data is fetched` |
| Critical concerns — read before implementing anything > 7. Inverter on/off and production-limiting state | in-code | `mimirheim_helpers/pv/pv_ml_learner/pv_ml_learner/ha_actuals.py::def _limited_hours`. Only numeric sensors work, see ticket 35. The reason for leaving hours out is in `mimirheim_helpers/docs/adr/0006-pv-forecast-learned-from-own-production.md`. The rest of the section, on storing the model, is in `mimirheim_helpers/pv/pv_ml_learner/pv_ml_learner/trainer.py::def train_model` |
| Critical concerns — read before implementing anything > 8. Model persistence and daemon restart safety | adr | This heading holds the text about confidence: `mimirheim_helpers/docs/adr/0006-pv-forecast-learned-from-own-production.md::Confidence comes from the measured error of the model` |
| Critical concerns — read before implementing anything > 9. Confidence values | obsolete | File list for finished work. |
| Dependencies | in-code | `pyproject.toml::pv-ml-learner = [`. numpy, matplotlib and seaborn are not listed there. |
| Implementation sequence | obsolete | Order of work for finished work, or a step without content of its own. |
| Implementation sequence > Step 1 — Scaffold | obsolete | File list for finished work. |
| Implementation sequence > Step 2 — Config schema (`config.py`) | in-code | `mimirheim_helpers/pv/pv_ml_learner/pv_ml_learner/config.py::class PvLearnerConfig(BaseModel)`, `mimirheim_helpers/pv/pv_ml_learner/tests/unit/test_config.py::def test_empty_sum_entity_ids_rejected`. Arrays became a map, so a duplicate name cannot occur. |
| Implementation sequence > Step 3 — Persistent storage (`storage.py`) | in-code | `mimirheim_helpers/pv/pv_ml_learner/pv_ml_learner/storage.py::def upsert_pv_actuals`, `mimirheim_helpers/pv/pv_ml_learner/tests/unit/test_storage.py::def test_upsert_is_idempotent` |
| Implementation sequence > Step 4 — KNMI fetcher (`knmi_fetcher.py`) | obsolete | Describes data from KNMI or Meteoserver, which Open-Meteo replaced in #236. |
| Implementation sequence > Step 5 — HA actuals ingester (`ha_actuals.py`) | in-code | `mimirheim_helpers/pv/pv_ml_learner/pv_ml_learner/ha_actuals.py::def compute_hourly_kwh`, `mimirheim_helpers/pv/pv_ml_learner/tests/unit/test_ha_actuals.py::def test_gap_in_data_produces_no_row` |
| Implementation sequence > Step 6 — Meteoserver fetcher (`meteoserver_fetcher.py`) | obsolete | Describes data from KNMI or Meteoserver, which Open-Meteo replaced in #236. |
| Implementation sequence > Step 7 — Dataset builder (`dataset_builder.py`) | in-code | `mimirheim_helpers/pv/pv_ml_learner/pv_ml_learner/dataset_builder.py::def build_training_rows`, `mimirheim_helpers/pv/pv_ml_learner/tests/unit/test_dataset_builder.py::def test_missing_history_temp_produces_none_not_zero`. Weather history now comes from Open-Meteo. |
| Implementation sequence > Step 8 — Feature engineering (`features.py`) | in-code | `mimirheim_helpers/pv/pv_ml_learner/pv_ml_learner/features.py::def build_inference_row`, `mimirheim_helpers/pv/pv_ml_learner/tests/unit/test_features.py::def test_unknown_feature_raises`. The hour of the day was replaced by the position of the sun, and the quarter was dropped. |
| Implementation sequence > Step 9 — Model trainer (`trainer.py`) | in-code | `mimirheim_helpers/pv/pv_ml_learner/pv_ml_learner/trainer.py::TimeSeriesSplit`, `mimirheim_helpers/pv/pv_ml_learner/tests/unit/test_trainer.py::def test_insufficient_months_raises` |
| Implementation sequence > Step 10 — Predictor (`predictor.py`) | in-code | `mimirheim_helpers/pv/pv_ml_learner/pv_ml_learner/predictor.py::def predict_forecast`, `mimirheim_helpers/pv/pv_ml_learner/tests/unit/test_predictor.py::def test_predictions_clamped_at_peak_power` |
| Implementation sequence > Step 11 — Publisher (`publisher.py`) | in-code | `mimirheim_helpers/pv/pv_ml_learner/pv_ml_learner/publisher.py::def publish_forecast`, `mimirheim_helpers/pv/pv_ml_learner/tests/unit/test_publisher.py::def test_json_contains_exactly_ts_kw_confidence` |
| Implementation sequence > Step 12 — Main daemon (`__main__.py`) | in-code | `mimirheim_helpers/pv/pv_ml_learner/pv_ml_learner/__main__.py::def run_training_cycle`, `mimirheim_helpers/pv/pv_ml_learner/tests/integration/test_daemon.py::def test_model_not_ready_skips_one_array` |
| Acceptance criteria (full tool) | obsolete | Checks for finished work. The tests cover the cycles with substitutes for the broker and weather service. The accuracy of 0.3 kWh per hour was a one-time manual check and not a requirement. |
| What this plan explicitly does not cover | adr | `mimirheim_helpers/docs/adr/0006-pv-forecast-learned-from-own-production.md::Several models at once`. The limit to the Netherlands is gone since Open-Meteo. |

### plans/done/45_reporter_and_render_improvements.md

| Section | Outcome | Where or why |
|---|---|---|
| Plan 45 — mimirheim reporter: rendering library, analyse improvements, and event-driven reporting daemon | obsolete | Title without text of its own. |
| Motivation | adr | `mimirheim_helpers/docs/adr/0008-reporter-reads-files.md::## Context` |
| Critical design decisions | obsolete | Heading without text of its own; its subsections have their own rows. |
| Critical design decisions > The rendering library is the primary artifact | adr | `mimirheim_helpers/docs/adr/0008-reporter-reads-files.md::All drawing code is in the reporter package` |
| Critical design decisions > Dumps stay on the filesystem; MQTT carries only a notification | adr | `mimirheim_helpers/docs/adr/0008-reporter-reads-files.md::The data goes through a shared directory` |
| Critical design decisions > `reporting:` is decoupled from `debug:` | adr | `mimirheim_helpers/docs/adr/0008-reporter-reads-files.md::is separate from` |
| Critical design decisions > The reporter is a `HelperDaemon` subclass | in-code | The reporter uses the more general base class, because it has no trigger topic: `mimirheim_helpers/reporter/reporter/daemon.py::class ReporterDaemon(MqttDaemon)` |
| Critical design decisions > The output is fully static HTML | adr | `mimirheim_helpers/docs/adr/0008-reporter-reads-files.md::Reports are static files` |
| Relevant source locations | obsolete | File list for finished work. |
| Part A — mimirheim changes | obsolete | Heading without text of its own; its subsections have their own rows. |
| Part A — mimirheim changes > A1. `ReportingConfig` schema | in-code | `mimirheim/config/schema.py::class ReportingConfig(BaseModel)` |
| Part A — mimirheim changes > A2. Notification in `__main__.py` | ticket | 38: Keep the household page after a failed solve. The plan sent no message for an infeasible solve; the code does. The rest is built in `mimirheim/__main__.py::def _publish_reporting_notification` and explained in `mimirheim_helpers/docs/adr/0008-reporter-reads-files.md` |
| Part A — mimirheim changes > A3. `example.yaml` addition | in-code | `mimirheim/config/example.yaml::reporting:` |
| Part A — mimirheim changes > A4. Tests | in-code | `tests/unit/test_main_reporting_notification.py::def test_notification_published_after_successful_solve`. The planned test for an infeasible solve does not exist, see ticket 38. |
| Part B — `reporter/render.py` (rendering library) | obsolete | Heading without text of its own; its subsections have their own rows. |
| Part B — `reporter/render.py` (rendering library) > Package location | in-code | `mimirheim_helpers/reporter/reporter/render.py::def build_report_html` |
| Part B — `reporter/render.py` (rendering library) > Public API | in-code | One figure became a page with several: `mimirheim_helpers/reporter/reporter/render.py::def build_report_html` |
| Part B — `reporter/render.py` (rendering library) > R1 — Grid import/export bars + net exchange line (was Plan 45 Improvement 1) | in-code | `mimirheim_helpers/reporter/reporter/_render_helpers.py::R1: Net exchange line` |
| Part B — `reporter/render.py` (rendering library) > R2 — Summary dashboard panel (was Plan 45 Improvement 2) | in-code | `mimirheim_helpers/reporter/reporter/render.py::def _render_summary_html` |
| Part B — `reporter/render.py` (rendering library) > R3 — Closed-loop shading in SOC chart rows (was Plan 45 Improvement 3) | in-code | `mimirheim_helpers/reporter/reporter/_render_helpers.py::def _closed_loop_shapes_and_annotations` |
| Part B — `reporter/render.py` (rendering library) > R4 — Closed-loop flag columns in data table (was Plan 45 Improvement 4) | in-code | `mimirheim_helpers/reporter/reporter/_render_helpers.py::R4 addition` |
| Part B — `reporter/render.py` (rendering library) > R5 — Table row colour-coding (was Plan 45 Improvement 5) | in-code | `mimirheim_helpers/reporter/reporter/_render_helpers.py::75th-percentile import price threshold` |
| Part B — `reporter/render.py` (rendering library) > R6 — Shared plotly.js (was Plan 45 Improvement 7) | in-code | `mimirheim_helpers/reporter/reporter/render.py::<script src="plotly.min.js"></script>`, `mimirheim_helpers/reporter/tests/unit/test_daemon_install_static.py::def test_installs_plotly_js_when_absent` |
| Part C — `scripts/analyse_dump.py` changes | obsolete | Heading without text of its own; its subsections have their own rows. |
| Part C — `scripts/analyse_dump.py` changes > C1. Replace inline rendering with import | in-code | `scripts/analyse_dump.py::from reporter.render import build_report_html` |
| Part C — `scripts/analyse_dump.py` changes > C2. Batch CLI modes (`--all`, `--last N`) | in-code | `scripts/analyse_dump.py::--all and --last require --dir` |
| Part D — `mimirheim-reporter` daemon | obsolete | Heading without text of its own; its subsections have their own rows. |
| Part D — `mimirheim-reporter` daemon > D1. Package layout | obsolete | File list for finished work. |
| Part D — `mimirheim-reporter` daemon > D2. `pyproject.toml` | obsolete | The reporter has no project file of its own. All helpers are in one package, with an extra per helper in the root pyproject.toml. |
| Part D — `mimirheim-reporter` daemon > D3. `ReporterConfig` schema (`reporter/config.py`) | in-code | `mimirheim_helpers/reporter/reporter/config.py::class ReporterReportingSection(BaseModel)` |
| Part D — `mimirheim-reporter` daemon > D4. `ReporterDaemon` (`reporter/daemon.py`) | in-code | `mimirheim_helpers/reporter/reporter/daemon.py::def _on_notification`, `mimirheim_helpers/reporter/reporter/daemon.py::def _catch_up` |
| Part D — `mimirheim-reporter` daemon > D5. Inventory management (`reporter/inventory.py`) | in-code | `mimirheim_helpers/reporter/reporter/inventory.py::def rebuild_from_disk`, `mimirheim_helpers/reporter/tests/unit/test_inventory.py::def test_update_sorted_newest_first` |
| Part D — `mimirheim-reporter` daemon > D6. `index.html` (`reporter/static/index.html`) | in-code | `mimirheim_helpers/reporter/reporter/static/index.html::id="sparkline"`, `mimirheim_helpers/reporter/tests/unit/test_daemon_install_static.py::def test_does_not_overwrite_existing_index_html` |
| Part D — `mimirheim-reporter` daemon > D7. Garbage collection (`reporter/gc.py`) | in-code | `mimirheim_helpers/reporter/reporter/gc.py::def collect`, `mimirheim_helpers/reporter/tests/unit/test_gc.py::def test_gc_removes_oldest_beyond_limit` |
| Part D — `mimirheim-reporter` daemon > D8. Tests | in-code | `mimirheim_helpers/reporter/tests/unit/test_gc.py::def test_gc_zero_limit_is_unlimited`, `mimirheim_helpers/reporter/tests/integration/test_render_against_fixture.py::def test_render_html_references_plotlyjs` |
| Part E — Docker | adr | There is no separate reporter image. All programs are in one: `docs/adr/0002-one-image-for-docker-and-home-assistant.md` |
| Implementation sequence | obsolete | Order of work for finished work, or a step without content of its own. |
| Acceptance criteria | obsolete | Heading without text of its own; its subsections have their own rows. |
| Acceptance criteria > Part A | ticket | 38: Keep the household page after a failed solve. "No notification on infeasible solve" is the one check that does not hold. The other checks are tested in `tests/unit/test_main_reporting_notification.py` and `tests/unit/test_config_schema.py` |
| Acceptance criteria > Part B + C | obsolete | Checks for finished work. The drawing functions and the command line options are in the code. How the page looks was checked by eye. |
| Acceptance criteria > Part D | obsolete | Checks for finished work, covered by the reporter tests, except opening index.html in a browser, which was a manual check. |

### plans/done/46_helper_stats_and_ha_device.md

| Section | Outcome | Where or why |
|---|---|---|
| Plan 46 — Helper run statistics and extended HA discovery | obsolete | Title without text of its own. |
| Motivation | adr | `mimirheim_helpers/docs/adr/0001-helpers-report-every-run.md::## Context` |
| Critical design decisions | obsolete | Heading without text of its own; its subsections have their own rows. |
| Critical design decisions > `CycleResult` replaces `datetime \| None` as the return type of `_run_cycle()` | adr | `mimirheim_helpers/docs/adr/0001-helpers-report-every-run.md::Keeping the old return type` |
| Critical design decisions > `stats_topic` is a standalone config field, independent of HA discovery | adr | `mimirheim_helpers/docs/adr/0001-helpers-report-every-run.md::The topic does not depend on Home Assistant` |
| Critical design decisions > Timing and stats are collected by `HelperDaemon`, not by the helper | adr | `mimirheim_helpers/docs/adr/0001-helpers-report-every-run.md::The daemon base class measures and publishes` |
| Critical design decisions > Stale discovery cleanup is `HelperDaemon`'s responsibility | adr | `mimirheim_helpers/docs/adr/0003-one-home-assistant-device-per-helper.md::Cleaning up needs no search` |
| Stats payload | in-code | `mimirheim_helpers/common/helper_common/daemon.py::def _publish_stats`. The duration is published without rounding. |
| Relevant source locations | obsolete | File list for finished work. |
| Tests first | obsolete | Order of work for finished work, or a step without content of its own. |
| Tests first > `mimirheim_helpers/common/tests/unit/test_daemon.py` — new test cases | in-code | `mimirheim_helpers/common/tests/unit/test_daemon.py::def test_stats_published_after_unhandled_exception` |
| Tests first > `mimirheim_helpers/common/tests/unit/test_discovery.py` — new file | in-code | `mimirheim_helpers/common/tests/unit/test_discovery.py::def test_stale_sensors_deleted_when_stats_topic_none` |
| Implementation | obsolete | Heading without text of its own; its subsections have their own rows. |
| Implementation > Step 1 — `helper_common/cycle.py` (new file) | in-code | `mimirheim_helpers/common/helper_common/cycle.py::class CycleResult` |
| Implementation > Step 2 — `helper_common/discovery.py` (extend) | in-code | `mimirheim_helpers/common/helper_common/discovery.py::_STATS_SENSOR_IDS` |
| Implementation > Step 3 — `helper_common/daemon.py` (modify) | in-code | `mimirheim_helpers/common/helper_common/daemon.py::result = CycleResult(success=False)` |
| Implementation > Step 4 — Migrate all five concrete helpers | in-code | `mimirheim_helpers/prices/nordpool/nordpool/__main__.py::CycleResult(horizon_hours=len(steps) * step_hours)` |
| Config schema additions | in-code | `mimirheim_helpers/prices/nordpool/nordpool/config.py::stats_topic` |
| Acceptance criteria | obsolete | Commands and manual checks for finished work. Publishing the figures and clearing old entities are covered by the test suite. |

### plans/done/48_reporter_ha_apex_charts.md

| Section | Outcome | Where or why |
|---|---|---|
| Plan 48 — Reporter MQTT topics for HA ApexCharts visualisation | obsolete | Title without text of its own. |
| Motivation | obsolete | Describes the chart and summary topics of the reporter. They were built and later removed (plans 62 and 64). |
| Critical design decisions | obsolete | Heading without text of its own; its subsections have their own rows. |
| Critical design decisions > Why MQTT and not direct HA WebSocket/REST API | adr | `mimirheim_helpers/docs/adr/0008-reporter-reads-files.md::Sending charts to Home Assistant through its own interface` |
| Critical design decisions > One payload per chart topic, replaced after every solve | obsolete | Describes the chart and summary topics of the reporter. They were built and later removed (plans 62 and 64). |
| Critical design decisions > Data format: JSON object with named series arrays | obsolete | Describes the chart and summary topics of the reporter. They were built and later removed (plans 62 and 64). |
| Critical design decisions > Only device types present in the dump are included | obsolete | Describes the chart and summary topics of the reporter. They were built and later removed (plans 62 and 64). |
| Critical design decisions > The summary payload mirrors the render helpers' economic summary | obsolete | Describes the chart and summary topics of the reporter. They were built and later removed (plans 62 and 64). |
| Critical design decisions > HA discovery is optional, controlled by `ha_discovery.enabled` in reporter config | obsolete | Describes the chart and summary topics of the reporter. They were built and later removed (plans 62 and 64). |
| Critical design decisions > The reporter does NOT need `HomeAssistantConfig` from `helper_common` | obsolete | Describes the chart and summary topics of the reporter. They were built and later removed (plans 62 and 64). |
| Critical design decisions > Chart and summary topics are independent of `reporting.enabled` | obsolete | Describes the chart and summary topics of the reporter. They were built and later removed (plans 62 and 64). |
| Relevant source locations | obsolete | File list for finished work. |
| Tests first | obsolete | Heading without text of its own; its subsections have their own rows. |
| Tests first > `tests/unit/test_config_schema.py` — additions | obsolete | Describes the chart and summary topics of the reporter. They were built and later removed (plans 62 and 64). |
| Tests first > `tests/unit/test_chart_publisher.py` — new file | obsolete | Describes the chart and summary topics of the reporter. They were built and later removed (plans 62 and 64). |
| Tests first > `tests/unit/test_daemon_chart.py` — new file | obsolete | Describes the chart and summary topics of the reporter. They were built and later removed (plans 62 and 64). |
| Implementation | obsolete | Heading without text of its own; its subsections have their own rows. |
| Implementation > Step 1 — `reporter/config.py` additions | obsolete | Describes the chart and summary topics of the reporter. They were built and later removed (plans 62 and 64). |
| Implementation > Step 2 — `reporter/chart_publisher.py` (new file) | obsolete | Describes the chart and summary topics of the reporter. They were built and later removed (plans 62 and 64). |
| Implementation > Step 3 — `reporter/daemon.py` modifications | obsolete | Describes the chart and summary topics of the reporter. They were built and later removed (plans 62 and 64). |
| Example HA dashboard | obsolete | Describes the chart and summary topics of the reporter. They were built and later removed (plans 62 and 64). |
| Acceptance criteria | obsolete | Describes the chart and summary topics of the reporter. They were built and later removed (plans 62 and 64). |

### plans/done/51_baseload_ha_db_energy_sensors.md

| Section | Outcome | Where or why |
|---|---|---|
| Plan 51 — Energy sensor support and outlier detection for baseload_ha_db | obsolete | Title without text of its own. |
| Motivation | adr | `mimirheim_helpers/docs/adr/0007-base-load-from-recorder-statistics.md::## Context` |
| Relevant source locations | obsolete | File list for finished work. |
| Design decisions | obsolete | Heading without text of its own; its subsections have their own rows. |
| Design decisions > Sensor type detection — automatic from the database | adr | `mimirheim_helpers/docs/adr/0007-base-load-from-recorder-statistics.md::The unit decides how a sensor is read` |
| Design decisions > Energy sensor delta computation | in-code | `mimirheim_helpers/baseload/homeassistant_db/baseload_ha_db/fetcher.py::def _compute_deltas`, `mimirheim_helpers/baseload/homeassistant_db/tests/unit/test_fetcher.py::def test_energy_entity_fetches_extra_pre_window_row` |
| Design decisions > Outlier detection -- P95 relative threshold | adr | Built with the 99th percentile instead of the 95th: `mimirheim_helpers/docs/adr/0007-base-load-from-recorder-statistics.md::The 95th percentile` |
| Design decisions > Uniform output format | adr | `mimirheim_helpers/docs/adr/0007-base-load-from-recorder-statistics.md::Everything is converted to kWh per hour` |
| Design decisions > Config changes -- minimal | in-code | `mimirheim_helpers/baseload/homeassistant_db/baseload_ha_db/config.py::outlier_factor`. The unit mW was not added: `mimirheim_helpers/baseload/homeassistant_db/tests/unit/test_config.py::def test_mw_unit_rejected` |
| Tests to write first (all must fail before implementation begins) | obsolete | Order of work for finished work, or a step without content of its own. |
| Tests to write first (all must fail before implementation begins) > `tests/unit/test_fetcher.py` additions | in-code | `mimirheim_helpers/baseload/homeassistant_db/tests/unit/test_fetcher.py::def test_energy_sensor_uses_sum_deltas` |
| Tests to write first (all must fail before implementation begins) > `tests/unit/test_forecast.py` additions | in-code | `mimirheim_helpers/baseload/homeassistant_db/tests/unit/test_forecast.py::def test_from_readings_does_not_accept_unit_parameter` |
| Tests to write first (all must fail before implementation begins) > `tests/unit/test_config.py` additions | in-code | `mimirheim_helpers/baseload/homeassistant_db/tests/unit/test_config.py::def test_outlier_factor_defaults_to_ten` |
| Implementation sequence | obsolete | Order of work for finished work, or a step without content of its own. |
| Acceptance criteria | in-code | All 14 unticked boxes were checked. 11 are built as written, for example `mimirheim_helpers/baseload/homeassistant_db/tests/unit/test_fetcher.py::def test_unknown_unit_raises_fetch_error`. Three differ: the fallback for idle devices uses a percentile instead of the highest value, the error for an unknown unit names the unit but not the sensor, and the `dev` directory no longer exists. |

### plans/done/52_ha_addon_repository.md

| Section | Outcome | Where or why |
|---|---|---|
| Home Assistant Add-on Repository — Conversion Plan | obsolete | Title without text of its own. |
| Overview | adr | `docs/adr/0002-one-image-for-docker-and-home-assistant.md::## Context` |
| Reference material | obsolete | Reading list for finished work, without content of its own. |
| Target repository layout | obsolete | Heading without text of its own; its subsections have their own rows. |
| Target repository layout > Source layout (inside `hioo`) | adr | `docs/adr/0002-one-image-for-docker-and-home-assistant.md::The add-on files are kept here` |
| Target repository layout > Published layout (`simonetti/hassio-addons` — user-facing) | obsolete | Layout of the published repository. It is now `jsimonetti/hassio-apps` with a stable and an edge entry, and has no build workflows. |
| Step 1 — Create the GitHub repositories | obsolete | One-time creation of the repository and its key. The key is used in deploy-hassio.yaml. The file repository.yaml is not kept here; the workflow leaves existing files in the target repository alone. |
| Step 2 — Add-on config.yaml | obsolete | Heading without text of its own; its subsections have their own rows. |
| Step 2 — Add-on config.yaml > `mimirheim/config.yaml` (stable) | in-code | `hassio-repository/mimirheim/config.yaml::slug: mimirheim` |
| Step 2 — Add-on config.yaml > `mimirheim-beta/config.yaml` (testing / edge) | adr | Edge replaced beta: `docs/adr/0002-one-image-for-docker-and-home-assistant.md::A fixed version` |
| Step 3 — Dockerfile adaptation | adr | `docs/adr/0002-one-image-for-docker-and-home-assistant.md::A separate image for the add-on` |
| Step 3 — Dockerfile adaptation > Base image change | obsolete | Changes for a separate add-on image. It was not made; the add-on uses the normal image (docs/adr/0002). |
| Step 3 — Dockerfile adaptation > Remove manual s6-overlay installation | obsolete | Changes for a separate add-on image. It was not made; the add-on uses the normal image (docs/adr/0002). |
| Step 3 — Dockerfile adaptation > Replace apt with apk | obsolete | Changes for a separate add-on image. It was not made; the add-on uses the normal image (docs/adr/0002). |
| Step 3 — Dockerfile adaptation > Add required OCI and HA labels | obsolete | Changes for a separate add-on image. It was not made; the add-on uses the normal image (docs/adr/0002). |
| Step 3 — Dockerfile adaptation > Config path — backwards-compatible symlink | in-code | No link is needed, because the add-on directory is mounted at `/config`: `hassio-repository/mimirheim/config.yaml::type: addon_config` |
| Step 3 — Dockerfile adaptation > Non-root user | obsolete | Changes for a separate add-on image. It was not made; the add-on uses the normal image (docs/adr/0002). |
| Step 3 — Dockerfile adaptation > VOLUME directive | obsolete | Changes for a separate add-on image. It was not made; the add-on uses the normal image (docs/adr/0002). |
| Step 3 — Dockerfile adaptation > Full Stage 2 structure after changes | obsolete | Changes for a separate add-on image. It was not made; the add-on uses the normal image (docs/adr/0002). |
| Step 4 — Directory mapping: config, data, and share | adr | `docs/adr/0002-one-image-for-docker-and-home-assistant.md::Files are placed by who needs them` |
| Step 6 — Automatic MQTT injection from the HA broker integration | adr | `docs/adr/0002-one-image-for-docker-and-home-assistant.md::MQTT settings from the environment replace those in the YAML file` |
| Step 6 — Automatic MQTT injection from the HA broker integration > 5.1 — config.yaml: declare the MQTT service dependency | in-code | `hassio-repository/mimirheim/config.yaml::mqtt:need` |
| Step 6 — Automatic MQTT injection from the HA broker integration > 5.2 — cont-init.d script: read credentials and publish to s6 environment | in-code | One script for all Home Assistant settings: `container/etc/s6-overlay/s6-rc.d/hassio-env/hassio-env.sh::MQTT_HOST` |
| Step 6 — Automatic MQTT injection from the HA broker integration > 5.3 — s6 run scripts: use with-contenv | in-code | Every start script reads that environment, for example container/etc/s6-overlay/s6-rc.d/nordpool/run. The values come from `container/etc/s6-overlay/s6-rc.d/hassio-env/hassio-env.sh::/var/run/s6/container_environment` |
| Step 6 — Automatic MQTT injection from the HA broker integration > 5.4 — Python: env var override applied before Pydantic validation | in-code | `mimirheim_helpers/common/helper_common/config.py::def apply_mqtt_env_overrides`, `mimirheim_helpers/common/tests/unit/test_load_helper_config.py::def test_applies_mqtt_env_overrides` |
| Step 6 — Automatic MQTT injection from the HA broker integration > 5.5 — client_id in YAML config remains required | adr | `docs/adr/0002-one-image-for-docker-and-home-assistant.md::The client ID is not supplied` |
| Step 6 — Per-service enable/disable and config-editor ingress | obsolete | Heading without text of its own; its subsections have their own rows. |
| Step 6 — Per-service enable/disable and config-editor ingress > 6.1 — cont-init.d: read options and publish service enable flags | in-code | `container/etc/s6-overlay/s6-rc.d/hassio-env/hassio-env.sh::for SERVICE in` |
| Step 6 — Per-service enable/disable and config-editor ingress > 6.2 — s6 run scripts: check the enable flag | adr | Changed later: a service without a switch does not start, also outside Home Assistant: `mimirheim_shared/docs/adr/0013-container-enablement-env-var-only-fail-closed.md` |
| Step 6 — Per-service enable/disable and config-editor ingress > 6.3 — Config-editor: ingress and IP allowlist | adr | `mimirheim_helpers/docs/adr/0009-config-editor-is-a-small-server-without-login.md::In the Home Assistant add-on, Home Assistant does the login` |
| Step 7 — Shared image, dual-channel tag strategy | adr | `docs/adr/0002-one-image-for-docker-and-home-assistant.md::There is a stable and an edge version` |
| Step 8 — GitHub Actions CI/CD | obsolete | Heading without text of its own; its subsections have their own rows. |
| Step 8 — GitHub Actions CI/CD > `hioo/.github/workflows/deploy-hassio.yaml` — subtree push to `hassio-addons` | in-code | `.github/workflows/deploy-hassio.yaml::cp -r "hassio-repository/$ADDON" publish/` |
| Step 8 — GitHub Actions CI/CD > `hassio-repository/.github/workflows/builder.yaml` — dispatcher | obsolete | Build workflows for the add-on repository. They were not needed, because the image is built in this repository by build-edge.yaml and build-release.yaml. |
| Step 8 — GitHub Actions CI/CD > `hassio-repository/.github/workflows/build-app.yaml` — reusable per-app builder | obsolete | Build workflows for the add-on repository. They were not needed, because the image is built in this repository by build-edge.yaml and build-release.yaml. |
| Step 9 — Version management | in-code | The release workflow writes the version: `.github/workflows/build-release.yaml::hassio-repository/mimirheim/config.yaml` |
| Step 10 — Translations and user-facing text | in-code | `hassio-repository/mimirheim/translations/en.yaml` |
| Step 11 — Documentation files | obsolete | Heading without text of its own; its subsections have their own rows. |
| Step 11 — Documentation files > `DOCS.md` | in-code | `hassio-repository/mimirheim/DOCS.md` |
| Step 11 — Documentation files > `CHANGELOG.md` | obsolete | Asked for a change log in each add-on. Only the edge add-on has one here. Whether the stable entry has one in the target repository cannot be seen from this repository. |
| Step 12 — Icon and logo | obsolete | Asked for an icon and a logo. They are not in this repository. Whether they are in the target repository cannot be seen from here. |
| Step 13 — Migration checklist | obsolete | Order of work for a finished move, with manual checks. Each step has its own section above. |
| Step 14 — Open questions and decisions before implementation | obsolete | Open questions that the current setup answers: account `jsimonetti`, one image with all helpers, built from the same Dockerfile, settings in files, version from the release tag. |
| Summary of files to create | obsolete | File list for finished work. |

### plans/done/53_pv_ml_learner_ha_db_url.md

| Section | Outcome | Where or why |
|---|---|---|
| Plan 53 — Multi-backend HA database support for pv_ml_learner | obsolete | Title without text of its own. |
| Motivation | adr | `mimirheim_helpers/docs/adr/0006-pv-forecast-learned-from-own-production.md::Home Assistant's database is only read` |
| Relevant source locations | obsolete | File list for finished work. |
| IMPLEMENTATION_DETAILS sections | obsolete | Reading list for finished work, without content of its own. |
| Design decisions | obsolete | Heading without text of its own; its subsections have their own rows. |
| Design decisions > Config field: `db_path` → `db_url` | adr | `mimirheim_helpers/docs/adr/0006-pv-forecast-learned-from-own-production.md::A path to the database file` |
| Design decisions > Engine factory: SQLite read-only gate | in-code | `mimirheim_helpers/pv/pv_ml_learner/pv_ml_learner/ha_actuals.py::db_url.startswith("sqlite")`, `mimirheim_helpers/pv/pv_ml_learner/tests/unit/test_ha_actuals.py::def test_build_ha_engine_sqlite_path_url_gets_readonly_flag` |
| Design decisions > `_ingest_pv_actuals_from_ha` signature | in-code | `mimirheim_helpers/pv/pv_ml_learner/pv_ml_learner/__main__.py::cfg.homeassistant.db_url` |
| Design decisions > Driver extras in pyproject.toml | in-code | `pyproject.toml::pv-ml-learner-postgres` |
| TDD workflow | obsolete | Heading without text of its own; its subsections have their own rows. |
| TDD workflow > Step 1 — write failing tests | obsolete | Heading without text of its own; its subsections have their own rows. |
| TDD workflow > Step 1 — write failing tests > `tests/unit/test_config.py` — add to `TestPvLearnerConfig` | in-code | `mimirheim_helpers/pv/pv_ml_learner/tests/unit/test_config.py::def test_homeassistant_rejects_bare_path` |
| TDD workflow > Step 1 — write failing tests > `tests/unit/test_ha_actuals.py` — update existing engine test | in-code | `mimirheim_helpers/pv/pv_ml_learner/tests/unit/test_ha_actuals.py::def test_build_ha_engine_accepts_sqlite_url` |
| TDD workflow > Step 2 — implement | obsolete | Order of work for finished work, or a step without content of its own. |
| TDD workflow > Step 3 — verify | obsolete | Commands and checks for finished work, all covered by the test suite. |
| Acceptance criteria | in-code | All 9 unticked boxes were checked and are built, for example `mimirheim_helpers/pv/pv_ml_learner/tests/unit/test_config.py::def test_homeassistant_rejects_old_db_path_field` |

### plans/done/56_config_editor_comment_preservation.md

| Section | Outcome | Where or why |
|---|---|---|
| Plan 56 — Config editor YAML comment preservation | obsolete | Title without text of its own. |
| Motivation | adr | `mimirheim_shared/docs/adr/0015-saving-keeps-comments.md::## Context` |
| Current behavior | obsolete | Describes the behaviour before the change. |
| Relevant source locations | obsolete | File list for finished work. |
| Design decisions | obsolete | Heading without text of its own; its subsections have their own rows. |
| Design decisions > D1. Use ruamel.yaml for comment-preserving round-trip editing | adr | `mimirheim_shared/docs/adr/0015-saving-keeps-comments.md::## Rejected options` |
| Design decisions > D2. Deep merge strategy preserves existing structure | adr | `mimirheim_shared/docs/adr/0015-saving-keeps-comments.md::The existing file is changed, not replaced` |
| Design decisions > D3. Handle new keys gracefully (no comments on additions) | adr | `mimirheim_shared/docs/adr/0015-saving-keeps-comments.md::New sections get no comments` |
| Design decisions > D4. Atomic writes with temp file remain unchanged | adr | `mimirheim_shared/docs/adr/0015-saving-keeps-comments.md::Writing is atomic` |
| Design decisions > D5. Extract to helper function for reuse | in-code | `mimirheim_shared/mimirheim_shared/atomic_write.py::def write_yaml_preserving_comments` |
| Design decisions > D6. Graceful handling of malformed existing YAML | adr | `mimirheim_shared/docs/adr/0016-an-unreadable-file-is-replaced-only-on-request.md::Overwrite without keeping the old file` |
| Design decisions > D7. Preserve ruamel.yaml formatting preferences | in-code | `mimirheim_shared/mimirheim_shared/atomic_write.py::_yaml.width = 4096` |
| TDD workflow | obsolete | Heading without text of its own; its subsections have their own rows. |
| TDD workflow > Step 1 — Install dependency and import | in-code | `mimirheim_shared/pyproject.toml::ruamel.yaml>=0.18` |
| TDD workflow > Step 2 — Write the helper function | in-code | `mimirheim_shared/mimirheim_shared/atomic_write.py::def overlay_values` |
| TDD workflow > Step 3 — Write failing unit test | in-code | `mimirheim_shared/tests/unit/test_atomic_write.py::def test_preserves_comments_on_update` |
| TDD workflow > Step 4 — Replace yaml.dump() calls with helper | obsolete | Steps in the old server code. The editor no longer writes files; each program writes its own file. |
| TDD workflow > Step 5 — Verify test passes | obsolete | Order of work for finished work, or a step without content of its own. |
| TDD workflow > Step 6 — Manual integration test | obsolete | Order of work for finished work, or a step without content of its own. |
| TDD workflow > Step 7 — Edge case tests | in-code | `mimirheim_shared/tests/unit/test_atomic_write.py::def test_creates_new_file_when_absent` and `mimirheim_shared/tests/unit/test_config_repair.py` |
| Files to modify | obsolete | File list for finished work. |
| Acceptance criteria | obsolete | Checks for finished work. The ticked item about malformed files changed, see mimirheim_shared ADR-0016. The other items hold, in mimirheim_shared instead of the editor. |
| Risks and mitigations | adr | The remaining risk is a changed layout: `mimirheim_shared/docs/adr/0015-saving-keeps-comments.md::Spacing and list layout` |
| Follow-up work (out of scope) | adr | `mimirheim_shared/docs/adr/0015-saving-keeps-comments.md::Comments cannot be edited in the editor` |
| References | obsolete | Reading list for finished work, without content of its own. |

### plans/done/57_config_editor_mqtt_topic_ux.md

| Section | Outcome | Where or why |
|---|---|---|
| Plan 57 — Config editor MQTT topic UX improvements | obsolete | Title without text of its own. |
| Motivation | ticket | 33: Show topics and device names in the config editor. The current editor has none of the three parts. |
| Scope and non-goals | obsolete | Scope of work in the first config editor, which was replaced. |
| Current behaviour | obsolete | Heading without text of its own; its subsections have their own rows. |
| Current behaviour > Problem 1 — Placeholders show templates, not values | adr | `mimirheim_shared/docs/adr/0017-programs-send-the-topics-of-empty-fields.md::The page only fills in the placeholders` |
| Current behaviour > Problem 2 — `mimir_topic_prefix` is per-helper and siloed | ticket | 33: Show topics and device names in the config editor. |
| Current behaviour > Problem 3 — Device names must match but no link is shown | ticket | 33: Show topics and device names in the config editor. |
| Relevant source locations | obsolete | File list for finished work. |
| Design decisions | obsolete | Heading without text of its own; its subsections have their own rows. |
| Design decisions > D1. Phase 1: Resolve placeholders to real values in the frontend | ticket | 33: Show topics and device names in the config editor. |
| Design decisions > D2. Phase 2: Auto-propagate `mimir_topic_prefix` across helpers | ticket | 33: Show topics and device names in the config editor. |
| Design decisions > D3. Phase 3: Device name dropdowns for coupled fields | ticket | 33: Show topics and device names in the config editor. |
| Design decisions > D4. Test coverage strategy | obsolete | Describes the first config editor, a page in JavaScript with a JSON interface. It was replaced by pages that the server renders (mimirheim_shared ADR-0003). |
| Design decisions > D5. Ordering of phases | obsolete | Order of work for finished work, or a step without content of its own. |
| TDD workflow | obsolete | Heading without text of its own; its subsections have their own rows. |
| TDD workflow > Phase 3 — Schema `ui_source` metadata | obsolete | Describes the first config editor, a page in JavaScript with a JSON interface. It was replaced by pages that the server renders (mimirheim_shared ADR-0003). |
| TDD workflow > Phase 1 — Placeholder resolution (JS, manual verification) | obsolete | Describes the first config editor, a page in JavaScript with a JSON interface. It was replaced by pages that the server renders (mimirheim_shared ADR-0003). |
| TDD workflow > Phase 2 — Prefix propagation (JS, manual verification) | obsolete | Describes the first config editor, a page in JavaScript with a JSON interface. It was replaced by pages that the server renders (mimirheim_shared ADR-0003). |
| Files to create or edit | obsolete | Heading without text of its own; its subsections have their own rows. |
| Files to create or edit > Phase 3 (Python) | obsolete | File list for finished work. |
| Files to create or edit > Phase 1 (JavaScript) | obsolete | File list for finished work. |
| Files to create or edit > Phase 2 (JavaScript) | obsolete | File list for finished work. |
| Acceptance criteria | obsolete | Heading without text of its own; its subsections have their own rows. |
| Acceptance criteria > Phase 3 | obsolete | The 3 unticked boxes are about `ui_source`, a field in the JSON schema of the first editor. It is nowhere in the code. The wish behind it is in ticket 33. |
| Acceptance criteria > Phase 1 | ticket | 33: Show topics and device names in the config editor. None of the 4 unticked boxes is built in the current editor. |
| Acceptance criteria > Phase 2 | ticket | 33: Show topics and device names in the config editor. None of the 5 unticked boxes is built in the current editor. |

### plans/done/58_zonneplan_prices_helper.md

| Section | Outcome | Where or why |
|---|---|---|
| Step 58 — Zonneplan prices helper | obsolete | Title without text of its own. |
| Purpose | adr | `mimirheim_helpers/docs/adr/0004-supplier-prices-from-zonneplan.md::## Context` |
| Relevant IMPLEMENTATION_DETAILS sections | obsolete | Reading list for finished work, without content of its own. |
| API reference | in-code | `mimirheim_helpers/prices/zonneplan/zonneplan_prices/api.py::x-app-version` |
| API reference > Authentication flow | in-code | `mimirheim_helpers/prices/zonneplan/zonneplan_prices/api.py::def poll_activation` |
| API reference > Token refresh | in-code | `mimirheim_helpers/prices/zonneplan/zonneplan_prices/api.py::def refresh_token` |
| API reference > Account discovery | obsolete | Looking up the account was removed, because the price charts need no connection ID (plan 65). |
| API reference > Price data | obsolete | The summary per connection was replaced by the price charts (plan 65). The scale of the prices is the same. |
| Package location and layout | adr | `mimirheim_helpers/docs/adr/0004-supplier-prices-from-zonneplan.md::cannot clash with a future` |
| Configuration schema (`config.py`) | in-code | `mimirheim_helpers/prices/zonneplan/zonneplan_prices/config.py::class ZonneplanApiConfig(BaseModel)` |
| Token and pending-auth state (`token.py`) | adr | `mimirheim_helpers/docs/adr/0004-supplier-prices-from-zonneplan.md::The login state is stored in files` |
| API client (`api.py`) | in-code | `mimirheim_helpers/prices/zonneplan/zonneplan_prices/api.py::class ZonneplanClient` |
| In-daemon authentication flow (`auth.py`) | in-code | `mimirheim_helpers/prices/zonneplan/zonneplan_prices/auth.py::class BackgroundLogin` |
| In-daemon authentication flow (`auth.py`) > Logging during auth | in-code | `mimirheim_helpers/prices/zonneplan/zonneplan_prices/__main__.py::Still waiting for Zonneplan activation` |
| Fetcher (`fetcher.py`) | in-code | `mimirheim_helpers/prices/zonneplan/zonneplan_prices/fetcher.py::def fetch_prices` |
| Daemon (`__main__.py`) | in-code | `mimirheim_helpers/prices/zonneplan/zonneplan_prices/__main__.py::class ZonneplanPricesDaemon(HelperDaemon)` |
| Status reporting | in-code | `mimirheim_helpers/prices/zonneplan/zonneplan_prices/auth.py::Login email sent. Check your inbox` |
| Output format | in-code | `mimirheim_helpers/prices/zonneplan/tests/test_fetcher.py::def test_ts_field_is_iso8601_utc` |
| Tests to write first (TDD) | obsolete | Heading without text of its own; its subsections have their own rows. |
| Tests to write first (TDD) > `tests/test_config.py` | in-code | `mimirheim_helpers/prices/zonneplan/tests/test_config.py::def test_invalid_import_formula_rejected`. A missing trigger topic is now derived instead of refused. |
| Tests to write first (TDD) > `tests/test_token.py` | in-code | `mimirheim_helpers/prices/zonneplan/tests/test_token.py::def test_returns_false_when_requested_at_is_6_minutes_ago` |
| Tests to write first (TDD) > `tests/test_fetcher.py` | in-code | `mimirheim_helpers/prices/zonneplan/tests/test_fetcher.py::def test_excl_tax_formula_applied` |
| Tests to write first (TDD) > `tests/test_auth.py` | in-code | `mimirheim_helpers/prices/zonneplan/tests/test_login.py::def test_a_restart_continues_the_pending_login_without_a_trigger` |
| Tests to write first (TDD) > `tests/test_api.py` | in-code | `mimirheim_helpers/prices/zonneplan/tests/test_api.py::def test_returns_none_when_not_activated` |
| Implementation sequence | obsolete | Order of work for finished work, or a step without content of its own. |
| Acceptance criteria | in-code | `mimirheim_helpers/prices/zonneplan/tests/test_login.py::def test_a_late_click_completes_the_login_and_publishes_prices`. "The next trigger cycle completes authentication" is replaced: the login completes in the background, without a trigger. |

### plans/done/59_helper_forecast_sensors.md

| Section | Outcome | Where or why |
|---|---|---|
| Plan 59 — HA forecast sensors for input helpers | obsolete | Title without text of its own. |
| Purpose | adr | `mimirheim_helpers/docs/adr/0003-one-home-assistant-device-per-helper.md::## Context` |
| Relevant IMPLEMENTATION_DETAILS sections | obsolete | Reading list for finished work, without content of its own. |
| Scope | obsolete | Scope of finished work. |
| Decisions | obsolete | Heading without text of its own; its subsections have their own rows. |
| Decisions > What is the sensor state value? | in-code | `mimirheim_helpers/prices/nordpool/nordpool/__main__.py::FORECAST_VALUE_TEMPLATE` |
| Decisions > How is the current step extracted in HA? | adr | `mimirheim_helpers/docs/adr/0003-one-home-assistant-device-per-helper.md::shows the first element of the published list` |
| Decisions > Should the sensor have a device_class? | adr | `mimirheim_helpers/docs/adr/0003-one-home-assistant-device-per-helper.md::Price sensors have no device class` |
| Decisions > Does the sensor history pollute the HA recorder? | adr | Built the other way around: `mimirheim_helpers/docs/adr/0003-one-home-assistant-device-per-helper.md::Sensors that are disabled by default` |
| Decisions > One sensor per helper or one sensor per output topic? | adr | `mimirheim_helpers/docs/adr/0003-one-home-assistant-device-per-helper.md::When an array is removed` |
| Decisions > Stale topic cleanup | in-code | `mimirheim_helpers/common/tests/unit/test_discovery.py::def test_forecast_sensor_deleted_when_disabled` |
| Files to create or edit | obsolete | File list for finished work. |
| TDD workflow | obsolete | Heading without text of its own; its subsections have their own rows. |
| TDD workflow > Step 1 — config.py: add `forecast_sensor` field | in-code | The default became true: `mimirheim_helpers/prices/nordpool/tests/unit/test_config.py::def test_forecast_sensor_defaults_to_true` |
| TDD workflow > Step 2 — discovery.py: publish_forecast_sensor() | in-code | `mimirheim_helpers/common/tests/unit/test_discovery.py::def test_forecast_sensor_published_when_enabled` |
| TDD workflow > Step 3 — concrete helper overrides | in-code | The base class does it for all helpers: `mimirheim_helpers/common/helper_common/daemon.py::FORECAST_VALUE_TEMPLATE`. For the arrays of the PV learner: `mimirheim_helpers/pv/pv_ml_learner/tests/unit/test_discovery.py::def test_multi_array_produces_one_call_per_array` |
| TDD workflow > Step 4 — run full suite | obsolete | Commands and checks for finished work, all covered by the test suite. |
| Acceptance criteria | in-code | All 10 unticked boxes were checked. They are built, with two differences: the sensor is on by default, and Home Assistant shows it without enabling it first. `mimirheim_helpers/common/tests/unit/test_discovery.py::def test_forecast_sensor_enabled_by_default_is_true` |
| Acceptance criteria > Step 5 — documentation updates | obsolete | Instructions for a wiki page. The page exists in the wiki, which is a separate repository. |

### plans/done/60_discovery_multi_button.md

| Section | Outcome | Where or why |
|---|---|---|
| Plan 60 — HA discovery: shared device for multi-button helpers | obsolete | Title without text of its own. |
| Purpose | adr | `mimirheim_helpers/docs/adr/0003-one-home-assistant-device-per-helper.md::Several calls can share a device` |
| Relevant IMPLEMENTATION_DETAILS sections | obsolete | Reading list for finished work, without content of its own. |
| Scope | obsolete | Scope of finished work. |
| Decisions | obsolete | Heading without text of its own; its subsections have their own rows. |
| Decisions > Option A — shared `device_id` parameter (chosen) | in-code | `mimirheim_helpers/common/helper_common/discovery.py::device_id` |
| Decisions > Option B — accept a list of buttons in a single call (rejected) | adr | `mimirheim_helpers/docs/adr/0003-one-home-assistant-device-per-helper.md::One call with a list of buttons` |
| Decisions > Stats sensors under the merged device | in-code | `mimirheim_helpers/pv/pv_ml_learner/tests/unit/test_run_statistics.py::def test_the_sensors_read_their_own_topic_and_keep_their_unique_ids` |
| Decisions > Naming | in-code | `mimirheim_helpers/pv/pv_ml_learner/pv_ml_learner/__main__.py::device_id="pv_ml_learner"` |
| Files to create or edit | obsolete | File list for finished work. |
| TDD workflow | obsolete | Heading without text of its own; its subsections have their own rows. |
| TDD workflow > Step 1 — test_discovery.py: device_id parameter | in-code | `mimirheim_helpers/common/tests/unit/test_discovery.py::def test_device_label_falls_back_to_tool_label_when_not_supplied` |
| TDD workflow > Step 2 — discovery.py: implement device_id parameter | in-code | `mimirheim_helpers/common/tests/unit/test_discovery.py::def test_topic_names_are_still_based_on_tool_name_not_device_id` |
| TDD workflow > Step 3 — pv_ml_learner/tests/unit/test_discovery.py: new test file | in-code | `mimirheim_helpers/pv/pv_ml_learner/tests/unit/test_discovery.py::def test_device_identifier_is_pv_ml_learner` |
| TDD workflow > Step 4 — pv_ml_learner/__main__.py: pass shared device_id | in-code | `mimirheim_helpers/pv/pv_ml_learner/pv_ml_learner/__main__.py::tool_name="pv_ml_learner_infer"` |
| TDD workflow > Step 5 — complete the unit tests in test_discovery.py | in-code | `mimirheim_helpers/pv/pv_ml_learner/tests/unit/test_discovery.py::def test_train_and_infer_buttons_share_device_id` |
| TDD workflow > Step 6 — run the full test suite | obsolete | Commands and checks for finished work, all covered by the test suite. |
| Acceptance criteria | in-code | All 9 unticked boxes were checked and are built, for example `mimirheim_helpers/common/tests/unit/test_discovery.py::def test_two_calls_with_same_device_id_produce_same_device_block` |
| Acceptance criteria > Step 7 — documentation updates | obsolete | Instructions for a wiki page. The page exists in the wiki, which is a separate repository. |

### plans/done/62_reporter_chart_topic_removal.md

| Section | Outcome | Where or why |
|---|---|---|
| Plan 62 — Deprecate and remove reporter chart_topic | obsolete | Title without text of its own. |
| Purpose | adr | `mimirheim_helpers/docs/adr/0008-reporter-reads-files.md::Chart data on MQTT, published by the reporter` |
| Prerequisites | obsolete | Order of plans that are all finished. |
| Semantic differences to document before starting | obsolete | Heading without text of its own; its subsections have their own rows. |
| Semantic differences to document before starting > 1. PV and baseload aggregation | obsolete | Help for users who moved away from the removed chart topic. It is in the wiki page of the reporter. |
| Semantic differences to document before starting > 2. Timestamps | obsolete | Marked as solved in the plan itself: every entry has a timestamp. |
| Semantic differences to document before starting > 3. Battery charge_kw sign convention | obsolete | Help for users who moved away from the removed chart topic. It is in the wiki page of the reporter. |
| Semantic differences to document before starting > 4. Battery SOC series starting point | obsolete | Help for users who moved away from the removed chart topic. It is in the wiki page of the reporter. |
| Relevant IMPLEMENTATION_DETAILS sections | obsolete | Reading list for finished work, without content of its own. |
| Scope | obsolete | Scope of finished work. |
| Decisions | obsolete | Heading without text of its own; its subsections have their own rows. |
| Decisions > Config field removal strategy | adr | `mimirheim_helpers/docs/adr/0008-reporter-reads-files.md::Accepting the removed settings silently` |
| Decisions > HA discovery entity removal | obsolete | Details of a removal that is finished. The reporter no longer publishes any discovery message, and both files are gone. |
| Decisions > chart_publisher.py or summary_publisher.py | obsolete | Details of a removal that is finished. The reporter no longer publishes any discovery message, and both files are gone. |
| Files to delete | obsolete | File list for finished work. |
| TDD workflow | obsolete | Order of work for finished work, or a step without content of its own. |
| TDD workflow > Step 1 — confirm baseline | obsolete | Order of work for finished work, or a step without content of its own. |
| TDD workflow > Step 2 — delete test_daemon_chart.py | obsolete | Order of work for finished work, or a step without content of its own. |
| TDD workflow > Step 3 — remove chart_topic from test_config_schema.py | obsolete | Order of work for finished work, or a step without content of its own. |
| TDD workflow > Step 4 — remove chart_topic from config.py | obsolete | Order of work for finished work, or a step without content of its own. |
| TDD workflow > Step 5 — remove chart methods from daemon.py | obsolete | Order of work for finished work, or a step without content of its own. |
| TDD workflow > Step 6 — remove or rename chart_publisher.py | obsolete | Order of work for finished work, or a step without content of its own. |
| TDD workflow > Step 7 — update wiki and docs | obsolete | Help for users who moved away from the removed chart topic. It is in the wiki page of the reporter. |
| TDD workflow > Step 8 — final test run | obsolete | Order of work for finished work, or a step without content of its own. |
| Acceptance criteria | in-code | All 10 unticked boxes were checked. The chart topic is gone everywhere, and plan 64 later removed the summary topic too, which this list wanted to keep: `mimirheim_helpers/reporter/tests/unit/test_config_schema.py::def test_reporter_config_extra_field_rejected` |

### plans/done/64_reporter_mqtt_removal.md

| Section | Outcome | Where or why |
|---|---|---|
| Plan 64 — Remove all MQTT publishing from the reporter | obsolete | Title without text of its own. |
| Purpose | adr | `mimirheim_helpers/docs/adr/0008-reporter-reads-files.md::The reporter publishes no results` |
| Prerequisites | obsolete | Order of plans that are all finished. |
| Decisions | obsolete | Heading without text of its own; its subsections have their own rows. |
| Decisions > Where the schedule aggregation lives | adr | `mimirheim_helpers/docs/adr/0008-reporter-reads-files.md::are not part of`. All consuming devices are counted now, not only static and deferrable loads. |
| Decisions > HA discovery: `last_solve` attributes | in-code | `mimirheim/io/mqtt_publisher.py::"self_sufficiency_pct": summary["self_sufficiency_pct"]` |
| Decisions > Config field removal strategy | adr | `mimirheim_helpers/docs/adr/0008-reporter-reads-files.md::Accepting the removed settings silently` |
| Decisions > Reporter becomes a pure subscriber | adr | `mimirheim_helpers/docs/adr/0008-reporter-reads-files.md::The reporter publishes no results`. It does publish its settings for the config editor, which came later. |
| Relevant IMPLEMENTATION_DETAILS sections | obsolete | Reading list for finished work, without content of its own. |
| Scope | obsolete | Heading without text of its own; its subsections have their own rows. |
| Scope > In scope (core — `mimirheim/`) | obsolete | Scope of finished work. |
| Scope > In scope (reporter — `mimirheim_helpers/reporter/`) | obsolete | Scope of finished work. |
| Scope > In scope (wiki/docs) | obsolete | Scope of finished work. |
| Scope > Not in scope | obsolete | Scope of finished work. |
| Files to delete | obsolete | File list for finished work. |
| TDD workflow | obsolete | Heading without text of its own; its subsections have their own rows. |
| TDD workflow > Step 1 — confirm baseline | obsolete | Order of work for finished work, or a step without content of its own. |
| TDD workflow > Step 2 — write failing tests for the three new `last_solve` fields | in-code | `tests/unit/test_mqtt_publisher.py::def test_last_solve_status_includes_schedule_metrics_import_heavy` |
| TDD workflow > Step 3 — implement `_schedule_summary()` and update `publish_last_solve_status` | in-code | `mimirheim/io/mqtt_publisher.py::def _schedule_summary` |
| TDD workflow > Step 4 — delete reporter summary tests | obsolete | Order of work for finished work, or a step without content of its own. |
| TDD workflow > Step 5 — remove reporter MQTT code | obsolete | Order of work for finished work, or a step without content of its own. |
| TDD workflow > Step 6 — update wiki and docs | obsolete | Order of work for finished work, or a step without content of its own. |
| TDD workflow > Step 7 — final test run | obsolete | Order of work for finished work, or a step without content of its own. |
| Acceptance criteria | in-code | All 13 unticked boxes were checked and are built. The reporter's own code makes no publish call; the shared config service does. `tests/unit/test_mqtt_publisher.py::def test_last_solve_status_includes_schedule_metrics_fully_local_load` |

### plans/done/65_zonneplan_quarterly_prices.md

| Section | Outcome | Where or why |
|---|---|---|
| Plan 65 — Zonneplan quarterly prices via the consumer-prices chart endpoint | obsolete | Title without text of its own. |
| Purpose | adr | `mimirheim_helpers/docs/adr/0004-supplier-prices-from-zonneplan.md::Prices come from the consumer price charts` |
| Branch | obsolete | Instructions for branches and commits of finished work. |
| Prerequisites | obsolete | Order of work for finished work, or a step without content of its own. |
| Decisions | obsolete | Heading without text of its own; its subsections have their own rows. |
| Decisions > 1. Endpoint and client method | in-code | `mimirheim_helpers/prices/zonneplan/zonneplan_prices/api.py::def get_consumer_prices` |
| Decisions > 2. Response parsing | in-code | `mimirheim_helpers/prices/zonneplan/zonneplan_prices/fetcher.py::_PRICE_SCALE` |
| Decisions > 3. Staleness filter — use `end_date`, not a fixed time-floor | adr | `mimirheim_helpers/docs/adr/0004-supplier-prices-from-zonneplan.md::An entry counts until its own end time` |
| Decisions > 4. Configurable chart source | in-code | `mimirheim_helpers/prices/zonneplan/zonneplan_prices/fetcher.py::_CHART_NAMES` |
| Decisions > 5. `fetch_prices` signature change | in-code | `mimirheim_helpers/prices/zonneplan/zonneplan_prices/fetcher.py::price_interval: str` |
| Decisions > 6. `__main__.py` — remove connection UUID resolution | in-code | `mimirheim_helpers/prices/zonneplan/zonneplan_prices/__main__.py::price_interval=zp_config.price_interval` |
| Decisions > 7. No config migration needed for existing users | adr | `mimirheim_helpers/docs/adr/0004-supplier-prices-from-zonneplan.md::Hourly is the default` |
| Scope | obsolete | Heading without text of its own; its subsections have their own rows. |
| Scope > In scope | obsolete | Scope of finished work. |
| Scope > Not in scope | adr | `mimirheim_helpers/docs/adr/0004-supplier-prices-from-zonneplan.md::does not use conditional requests` |
| Scope > Files deleted | obsolete | File list for finished work. |
| TDD workflow | obsolete | Heading without text of its own; its subsections have their own rows. |
| TDD workflow > Step 0 — safety check before deleting anything | obsolete | Order of work for finished work, or a step without content of its own. |
| TDD workflow > Step 1 — write failing tests for `get_consumer_prices` | in-code | `mimirheim_helpers/prices/zonneplan/tests/test_api.py::def test_calls_correct_url_with_bearer_token_quarter_hourly` |
| TDD workflow > Step 2 — implement `get_consumer_prices`, delete `get_summary`/`get_connection_uuid` | obsolete | Order of work for finished work, or a step without content of its own. |
| TDD workflow > Step 3 — write failing tests for the new fetcher behaviour | in-code | `mimirheim_helpers/prices/zonneplan/tests/test_fetcher.py::def test_in_progress_entry_included` |
| TDD workflow > Step 4 — implement the new fetcher | obsolete | Order of work for finished work, or a step without content of its own. |
| TDD workflow > Step 5 — config field | in-code | `mimirheim_helpers/prices/zonneplan/tests/test_config.py::def test_price_interval_rejects_invalid_value` |
| TDD workflow > Step 6 — wire up `__main__.py` | obsolete | Order of work for finished work, or a step without content of its own. |
| TDD workflow > Step 7 — full helper test run | obsolete | Commands and checks for finished work, all covered by the test suite. |
| TDD workflow > Step 8 — full repo test run | obsolete | Commands and checks for finished work, all covered by the test suite. |
| TDD workflow > Step 9 — documentation | in-code | `mimirheim_helpers/prices/zonneplan/README.md::price_interval` |
| Acceptance criteria | in-code | All 10 unticked boxes were checked. The code is as described, for example `mimirheim_helpers/prices/zonneplan/tests/test_fetcher.py::def test_quarterly_steps_all_returned_distinctly`. The branch was merged. |
| Open risks (updated after live verification) | adr | `mimirheim_helpers/docs/adr/0004-supplier-prices-from-zonneplan.md::The rate limits of the interface are not known` |

### plans/done/69_multi_source_price_merge.md

| Section | Outcome | Where or why |
|---|---|---|
| 69 — Multi-source price merge | obsolete | Title without text of its own. |
| 1. Problem | adr | `mimirheim/docs/adr/0012-merge-price-sources.md::## Context` |
| 2. Decisions | adr | `mimirheim/docs/adr/0012-merge-price-sources.md::## Decision` |
| 3. Merge algorithm | in-code | `mimirheim/core/forecast.py::def merge_price_sources`. The reason for the limit is in `mimirheim/docs/adr/0012-merge-price-sources.md::A source only counts within its own data` |
| 4. Horizon computation must union, not intersect, across price sources | adr | `mimirheim/docs/adr/0012-merge-price-sources.md::The longest source sets the price horizon` |
| 5. Files | obsolete | File list for finished work. |
| 6. Tests first | in-code | `tests/unit/test_forecast.py::def test_merge_prices_short_high_confidence_source_does_not_extrapolate_forward`, `tests/unit/test_readiness.py::def test_readiness_battery_grid_only_driven_by_price_coverage_alone` |
| 7. Acceptance | obsolete | Commands for finished work. The file schema.json, which had to be regenerated, no longer exists. |
| 8. Known and out of scope | adr | `mimirheim/docs/adr/0012-merge-price-sources.md::A helper that makes predictions sets a falling confidence itself`. The prediction helper was built in plan 70. |

### plans/done/70_epexpredictor_prices_helper.md

| Section | Outcome | Where or why |
|---|---|---|
| Step 70 - EpexPredictor prices helper | obsolete | Title without text of its own. |
| Purpose | adr | `mimirheim_helpers/docs/adr/0005-predicted-prices-from-epexpredictor.md::Confidence falls with the distance from the moment of fetching` |
| Relevant IMPLEMENTATION_DETAILS sections | obsolete | Reading list for finished work, without content of its own. |
| API reference | in-code | `mimirheim_helpers/prices/epexpredictor/epexpredictor_prices/config.py::https://epexpredictor.batzill.com` |
| API reference > `GET /prices` | adr | `mimirheim_helpers/docs/adr/0005-predicted-prices-from-epexpredictor.md::The full`. The request is in `mimirheim_helpers/prices/epexpredictor/epexpredictor_prices/fetcher.py::"unit": "EUR_PER_KWH"` |
| Package location and layout | obsolete | File list for finished work. |
| Configuration schema (`config.py`) | in-code | `mimirheim_helpers/prices/epexpredictor/epexpredictor_prices/config.py::class EpexPredictorApiConfig(BaseModel)`. The warning about the shared topic is in `mimirheim_helpers/prices/epexpredictor/README.md::set one of the two` |
| Fetcher (`fetcher.py`) | in-code | `mimirheim_helpers/prices/epexpredictor/epexpredictor_prices/fetcher.py::class FetchResult` |
| Series / confidence (`series.py`) | in-code | `mimirheim_helpers/prices/epexpredictor/epexpredictor_prices/series.py::def build_price_steps` |
| Daemon (`__main__.py`) | in-code | `mimirheim_helpers/prices/epexpredictor/epexpredictor_prices/__main__.py::class EpexPredictorPricesDaemon(HelperDaemon)` |
| Output format | in-code | `mimirheim_helpers/prices/epexpredictor/tests/unit/test_series.py::def test_ts_format_matches_nordpool_isoformat` |
| Tests to write first (TDD) | obsolete | Heading without text of its own; its subsections have their own rows. |
| Tests to write first (TDD) > `tests/unit/test_config.py` | in-code | `mimirheim_helpers/prices/epexpredictor/tests/unit/test_config.py::def test_unknown_area_rejected` |
| Tests to write first (TDD) > `tests/unit/test_fetcher.py` | in-code | `mimirheim_helpers/prices/epexpredictor/tests/unit/test_fetcher.py::def test_never_sends_nonzero_surcharge_or_tax` |
| Tests to write first (TDD) > `tests/unit/test_series.py` | in-code | `mimirheim_helpers/prices/epexpredictor/tests/unit/test_series.py::def test_known_until_confidence_boundary_is_inclusive` |
| Tests to write first (TDD) > `tests/unit/test_publisher.py` | in-code | `mimirheim_helpers/prices/epexpredictor/tests/unit/test_publisher.py::def test_publishes_with_retain_and_qos1` |
| Tests to write first (TDD) > `tests/unit/test_main.py` | in-code | `mimirheim_helpers/prices/epexpredictor/tests/unit/test_main.py::def test_fetch_error_returns_none_and_does_not_publish` |
| Implementation sequence | obsolete | Order of work for finished work, or a step without content of its own. |
| Acceptance criteria | obsolete | Commands and checks for finished work. The tests cover everything except the run against the live interface, which was a manual check. |
| Known and out of scope | obsolete | Two options left out on purpose without a lasting reason: logging `knownUntil`, and the evaluation mode of the interface, which is meant for its operator. |

## implementation-details

### IMPLEMENTATION_DETAILS/01_configuration_parsing_and_validation.md

| Section | Outcome | Where or why |
|---|---|---|
| 1. Configuration parsing & validation | adr | `mimirheim/docs/adr/0014-validated-models-at-the-edges.md::Pydantic models hold both` |
| Rationale | adr | `mimirheim/docs/adr/0014-validated-models-at-the-edges.md::Pydantic models hold both`. The speed argument and the JSON Schema for a form library are not kept. |
| Known limitations | obsolete | About JSON Schema and form libraries. Forms are now rendered on the server from FormSpec: `mimirheim_shared/docs/adr/0003-server-rendered-forms.md`. |
| Usage pattern | in-code | `mimirheim/config/schema.py::def device_names_unique` |
| Unknown fields are forbidden | adr | `mimirheim/docs/adr/0014-validated-models-at-the-edges.md::Unknown fields are an error` |

### IMPLEMENTATION_DETAILS/02_solver_backend.md

| Section | Outcome | Where or why |
|---|---|---|
| 2. Solver backend | adr | `mimirheim/docs/adr/0001-cbc-solver-behind-a-protocol.md::mimirheim solves with CBC` |
| Rationale | adr | `mimirheim/docs/adr/0001-cbc-solver-behind-a-protocol.md::HiGHS command line` |
| Configurable time limit | adr | `mimirheim/docs/adr/0001-cbc-solver-behind-a-protocol.md::covers the whole solve cycle`. The split of the budget: `mimirheim/core/objective.py::solver budget` |
| SolverBackend interface | in-code | `mimirheim/core/solver_backend.py::class SolverBackend(Protocol)` |
| python-mip API mapping | in-code | `mimirheim/core/solver_backend.py::class CBCSolverBackend` |
| SOS2 implementation | adr | `mimirheim/docs/adr/0001-cbc-solver-behind-a-protocol.md::In a list of N weights` |
| CBC tuning parameters | adr | `mimirheim/docs/adr/0001-cbc-solver-behind-a-protocol.md::## Details of the settings` |

### IMPLEMENTATION_DETAILS/03_config_schema_design.md

| Section | Outcome | Where or why |
|---|---|---|
| 3. Config schema design | adr | `mimirheim/docs/adr/0014-validated-models-at-the-edges.md::Each type of device has its own section` |
| Rationale | adr | `mimirheim/docs/adr/0014-validated-models-at-the-edges.md::Each type of device has its own section` |
| Consequence | in-code | `mimirheim/config/schema.py::def device_names_unique`; reasons in `mimirheim/docs/adr/0014-validated-models-at-the-edges.md` |

### IMPLEMENTATION_DETAILS/04_testing_architecture.md

| Section | Outcome | Where or why |
|---|---|---|
| 4. Testing architecture | obsolete | Title without text of its own. |
| Core requirement: `build_and_solve()` is a pure function | adr | `mimirheim/docs/adr/0014-validated-models-at-the-edges.md::The result of a solve depends only on the bundle` |
| Test layers | adr | `docs/adr/0004-test-layers.md` |
| Test layers > Layer 1 — Unit tests (no I/O, no broker) | adr | `docs/adr/0004-test-layers.md::Unit tests need no broker` |
| Test layers > Layer 2 — Solver regression tests with golden files | in-code | `tests/scenarios/test_scenarios.py::Adding a scenario`; generated households: `tests/generated/households.py::What valid means` |
| Test layers > Layer 3 — MQTT integration tests (in-process broker) | adr | `docs/adr/0004-test-layers.md::amqtt` |
| Golden file format | in-code | `tests/golden.py::What a golden cannot detect` |
| Test directory layout | obsolete | Directory listing. `CLAUDE.md` has a shorter one, and the docstrings of the test files say what each does. |
| CI matrix | adr | `docs/adr/0004-test-layers.md::All layers run on every pull request` |

### IMPLEMENTATION_DETAILS/05_debug_solve_dump.md

| Section | Outcome | Where or why |
|---|---|---|
| 5. Debug solve dump | obsolete | Title without text of its own. |
| Decision: structured JSON dump when debug.enabled is True | in-code | `mimirheim/core/model_builder.py::def debug_dump` |
| Output file format | in-code | `mimirheim/core/model_builder.py::Costs and the objective keep 6 decimals`. Turning a dump into a scenario: `tests/scenarios/test_scenarios.py::A debug dump can serve as input` |
| Rationale | adr | `mimirheim/docs/adr/0014-validated-models-at-the-edges.md::Debug dumps are off by default` |
| Configuration | in-code | `mimirheim/config/schema.py::class DebugConfig` |
| Security note | adr | `mimirheim/docs/adr/0014-validated-models-at-the-edges.md::A dump contains prices` |

### IMPLEMENTATION_DETAILS/06_pydantic_config_models_as_device_constructor_arguments.md

| Section | Outcome | Where or why |
|---|---|---|
| 6. Pydantic config models as device constructor arguments | adr | `mimirheim/docs/adr/0014-validated-models-at-the-edges.md::A device takes its configuration model as it is` |
| Rationale | adr | `mimirheim/docs/adr/0014-validated-models-at-the-edges.md::A device takes its configuration model as it is` |
| Boundary rule | in-code | `scripts/import_boundaries.py::devices-not-io`; reason in `mimirheim/docs/adr/0014-validated-models-at-the-edges.md::Devices get their inputs handed to them` |
| Confidence is external, not internal | adr | `mimirheim/docs/adr/0014-validated-models-at-the-edges.md::Confidence comes from the publisher` |

### IMPLEMENTATION_DETAILS/07_solvebundle_and_per_device_input_models.md

| Section | Outcome | Where or why |
|---|---|---|
| 7. SolveBundle and per-device input models | in-code | `mimirheim/core/bundle.py::class SolveBundle`. The models and their rules, such as the totals per household (0.005 kW), are in the same file. |
| Why Pydantic for input models too | adr | `mimirheim/docs/adr/0014-validated-models-at-the-edges.md::Inputs are checked when they arrive` |
| Forecast resampling (`mimirheim/core/forecast.py`) | in-code | `mimirheim/core/forecast.py::def resample_power`; reason in `mimirheim/docs/adr/0014-validated-models-at-the-edges.md::Power forecasts are not interpolated` |
| Forecast resampling (`mimirheim/core/forecast.py`) > Multi-source price merge | adr | `mimirheim/docs/adr/0012-merge-price-sources.md`; details in `mimirheim/core/forecast.py::Leading-edge fallback` |
| Boundary rule for inputs | adr | `mimirheim/docs/adr/0014-validated-models-at-the-edges.md::Devices get their inputs handed to them` |

### IMPLEMENTATION_DETAILS/08_mip_model_design.md

| Section | Outcome | Where or why |
|---|---|---|
| 8. MIP model design: device contract, split variables, piecewise efficiency, and objective builder | obsolete | Title without text of its own. |
| ModelContext | in-code | `mimirheim/core/context.py::class ModelContext` and `mimirheim/core/steps.py::STEP: timedelta` |
| Device method contract | in-code | `mimirheim/devices/contract.py::The order of the calls in a solve is fixed`, `mimirheim/devices/registry.py::The order is that of the solver model`, `mimirheim/core/device_inputs.py::not part of the device contract` and `mimirheim/devices/baseline.py::def from_first_step`. Why a saving can be negative: `mimirheim/core/post_process.py::so it can be out of reach` |
| Grid device | adr | `mimirheim/docs/adr/0004-one-direction-per-step.md::no third constraint is needed`; `mimirheim/devices/grid.py::architecturally different` |
| Split charge/discharge variables | adr | `mimirheim/docs/adr/0004-one-direction-per-step.md::Each direction has its own power` |
| Anti-roundtrip direction binary | adr | `mimirheim/docs/adr/0004-one-direction-per-step.md::A shared direction` |
| Idle-state binary (`active[t]`) | adr | `mimirheim/docs/adr/0004-one-direction-per-step.md::The idle state` |
| Piecewise efficiency (battery and EV) | adr | `mimirheim/docs/adr/0005-storage-model-choices.md::## Efficiency segments`. Corrected: the order in which segments fill. |
| Wear cost in objective terms | in-code | `mimirheim/config/schema.py::twice the expected number of full cycles`; for a hybrid inverter `mimirheim/docs/adr/0005-storage-model-choices.md::Wear of a hybrid inverter` |
| Units of the objective | adr | `mimirheim/docs/adr/0003-objective-strategies.md::## Units of the objective` |
| Vendor capability flags | in-code | `mimirheim/config/schema.py::class EvCapabilitiesConfig` |
| ObjectiveBuilder | adr | `mimirheim/docs/adr/0003-objective-strategies.md::## The solves of one cycle` |
| Power balance constraint | in-code | `mimirheim/core/model_builder.py::# --- Power balance ---` and `README.md::### Power balance (core constraint)` |
| Thermal boiler and DHW tank dynamics | adr | `mimirheim/docs/adr/0007-thermal-device-models.md::## The tank` |
| Which temperatures a tank can reach | adr | `mimirheim/docs/adr/0007-thermal-device-models.md::## Which temperatures a tank can reach` |
| Minimum run | adr | `mimirheim/docs/adr/0007-thermal-device-models.md::## The minimum run` |
| Space heating heat pump model | in-code | `mimirheim/devices/space_heating.py::Power-stage (SOS2) mode`. The rules: `mimirheim/docs/specs/space-heating.md`. The line between stages: `mimirheim/docs/adr/0007-thermal-device-models.md::Between two stages` |
| Combi heat pump model | in-code | `mimirheim/devices/combi_heat_pump.py::Mutual exclusion` |
| Building thermal model (BTM) | adr | `mimirheim/docs/adr/0007-thermal-device-models.md::## The building` |
| Recovery from outside a range | adr | `mimirheim/docs/adr/0013-recovery-from-outside-a-range.md` |
| Full-charge target probe (two-phase witness solve) | adr | `mimirheim/docs/adr/0011-periodic-full-charge.md::## Details of the extra solve` |
| SOC ratchet floor clamp | adr | `mimirheim/docs/adr/0011-periodic-full-charge.md::## The raised minimum` |
| Power derating near SOC extremes | adr | `mimirheim/docs/adr/0005-storage-model-choices.md::## Reduced power near full and near empty` |
| EV charge derating | adr | `mimirheim/docs/adr/0005-storage-model-choices.md::## Reduced power near full and near empty` |
| EV charge derating > EV charge derating floor relaxation | adr | `mimirheim/docs/adr/0005-storage-model-choices.md::## Minimum power of an EV charger near full` |
| EV charge derating > Departure target and minimum charge power | adr | `mimirheim/docs/adr/0005-storage-model-choices.md::## The departure target of a car` |
| EV availability gate | adr | `mimirheim/docs/adr/0005-storage-model-choices.md::## A car that is not plugged in` |
| Hybrid inverter DC bus power balance | adr | `mimirheim/docs/adr/0005-storage-model-choices.md::## The DC bus of a hybrid inverter` |

### IMPLEMENTATION_DETAILS/09_arbitration_engine_and_closed_loop_enforcer_selection.md

| Section | Outcome | Where or why |
|---|---|---|
| 9. Arbitration engine and closed-loop enforcer selection | in-code | `mimirheim/core/control_arbitration.py::def assign_control_authority` |
| Why the solver does not zero out closed-loop device variables | adr | `mimirheim/docs/adr/0008-single-closed-loop-enforcer.md::The solver still plans the power` |
| Enforcer selection | spec | `mimirheim/docs/specs/closed-loop-enforcer.md` |
| Enforcer selection > Equal devices | spec | `mimirheim/docs/specs/closed-loop-enforcer.md::ARB-05`; reasons in `mimirheim/docs/adr/0008-single-closed-loop-enforcer.md::How equal devices are compared` |
| Enforcer selection > Plans exactly on a limit | spec | `mimirheim/docs/specs/closed-loop-enforcer.md::ARB-05`; reasons in `mimirheim/docs/adr/0008-single-closed-loop-enforcer.md::Rounding does not decide` |
| Enforcer selection > Battery eligibility | spec | `mimirheim/docs/specs/closed-loop-enforcer.md::ARB-08`; reasons in `mimirheim/docs/adr/0008-single-closed-loop-enforcer.md::A battery must be able to move both ways` |
| Enforcer selection > Hybrid inverter eligibility | spec | `mimirheim/docs/specs/closed-loop-enforcer.md::ARB-13`; reasons and limitations in `mimirheim/docs/adr/0008-single-closed-loop-enforcer.md::## Known limitations of the choice` |
| Enforcer selection > Protected holds | spec | `mimirheim/docs/specs/closed-loop-enforcer.md::ARB-12`; reasons in `mimirheim/docs/adr/0008-single-closed-loop-enforcer.md::A hold for a full charge is protected` |
| Loadbalance suppression | spec | `mimirheim/docs/specs/closed-loop-enforcer.md::ARB-02` |

### IMPLEMENTATION_DETAILS/10_exchange_shaping_secondary_term.md

| Section | Outcome | Where or why |
|---|---|---|
| 10. Exchange-shaping secondary term | adr | `mimirheim/docs/adr/0003-objective-strategies.md::far below what makes a battery worth using`. Corrected: 0.024 EUR, not 0.096. |

### IMPLEMENTATION_DETAILS/11_concurrency_model.md

| Section | Outcome | Where or why |
|---|---|---|
| 11. Concurrency model | adr | `mimirheim/docs/adr/0015-one-solve-at-a-time-and-keep-the-last-schedule.md` |
| Thread structure | adr | `mimirheim/docs/adr/0015-one-solve-at-a-time-and-keep-the-last-schedule.md::The solver runs on the main thread` |
| Readiness state | in-code | `mimirheim/core/readiness.py::Thread safety` |
| No concurrent solves | adr | `mimirheim/docs/adr/0015-one-solve-at-a-time-and-keep-the-last-schedule.md::One solve at a time`. Corrected: one bundle can wait during a solve. |
| `build_and_solve()` is thread-safe | adr | `mimirheim/docs/adr/0014-validated-models-at-the-edges.md::The result of a solve depends only on the bundle` |

### IMPLEMENTATION_DETAILS/12_fault_resilience.md

| Section | Outcome | Where or why |
|---|---|---|
| 12. Fault resilience | obsolete | Title without text of its own. |
| Infeasible solve | adr | `mimirheim/docs/adr/0015-one-solve-at-a-time-and-keep-the-last-schedule.md::A failed solve does not touch the published schedule` |
| Solver exception | adr | `mimirheim/docs/adr/0015-one-solve-at-a-time-and-keep-the-last-schedule.md::An error during a solve does not end the process` |
| Solve that hangs | adr | `mimirheim/docs/adr/0015-one-solve-at-a-time-and-keep-the-last-schedule.md::## A solve that hangs` |
| Stale inputs | adr | `mimirheim/docs/adr/0002-readiness-by-presence-and-coverage.md::Sensor values need to be present`; retained inputs: `README.md::### Retained messages` |
| MQTT disconnection | adr | `mimirheim/docs/adr/0015-one-solve-at-a-time-and-keep-the-last-schedule.md::After a reconnect` |
| Config load failure | in-code | `README.md::awaiting-configuration state`; reasons in `mimirheim_shared/docs/adr/0011-awaiting-configuration-runs-nothing.md` |
| `mimir/status/last_solve` topic | adr | `mimirheim/docs/adr/0015-one-solve-at-a-time-and-keep-the-last-schedule.md::are separate steps`; the payload: `README.md::Published retained after every solve attempt` |

### IMPLEMENTATION_DETAILS/13_development_environment_and_dependency_management.md

| Section | Outcome | Where or why |
|---|---|---|
| 13. Development environment and dependency management | adr | `docs/adr/0005-uv-with-a-lockfile.md` |
| Rationale | adr | `docs/adr/0005-uv-with-a-lockfile.md::## Rejected options` |
| Common commands | obsolete | List of uv commands. The ones in use are in `CLAUDE.md` and README section 8; the rest is in the manual of uv. |
| Dependency groups | in-code | `pyproject.toml::[dependency-groups]`; the choices in `docs/adr/0005-uv-with-a-lockfile.md::Each helper has its own extra` |
| `.venv` management | obsolete | General behaviour of uv. `.gitignore` lists `.venv/`, and the lockfile is covered by `docs/adr/0005-uv-with-a-lockfile.md`. |

### IMPLEMENTATION_DETAILS/14_mqtt_topic_naming_convention_and_auto_derivation.md

| Section | Outcome | Where or why |
|---|---|---|
| 14. MQTT topic naming convention and auto-derivation | obsolete | Title without text of its own. |
| Motivation | adr | `mimirheim/docs/adr/0009-topics-derived-in-the-config-model.md::## Context` |
| Derivation mechanics | in-code | `mimirheim/config/schema.py::def _derive_device_topics`; the exception for a hybrid inverter: `mimirheim/docs/adr/0008-single-closed-loop-enforcer.md::has no derived topic` |
| Global topic naming convention | generated | `docs/contract/topics.txt` has every topic with its config field. |
| Device-level topic naming convention | generated | `docs/contract/topics.txt` has every topic with its config field. |
| Device-level topic naming convention > Input topics | generated | `docs/contract/topics.txt` has every topic with its config field. All input topics of the table were compared. |
| Device-level topic naming convention > Output topics | generated | `docs/contract/topics.txt` has every topic with its config field. All output topics of the table were compared. |
| Overriding a derived topic | adr | `mimirheim/docs/adr/0009-topics-derived-in-the-config-model.md::An explicit topic always wins`; use in `README.md::To override the derived topic` |
| Minimal configuration pattern | in-code | `README.md::### Minimal example` |

## References to IMPLEMENTATION_DETAILS

Every place outside `CLAUDE.md` that referred to IMPLEMENTATION_DETAILS, with what the reference became before the files were removed (ticket 27). Line numbers are those of the commit that added this table. "ADR" is one of `mimirheim/docs/adr/` unless a path is given, and "Spec" is in `mimirheim/docs/specs/`. The check script does not read this table. ADRs that only say where their text came from are left out, and stay as they are.

| Place | Refers to section | New target |
|---|---|---|
| `.dockerignore`:19 | - | Remove the line. |
| `README.md`:931 | 14 | `docs/contract/topics.txt` and ADR 0009 |
| `container/README.md`:67 | - | `mimirheim_shared/docs/adr/0011-awaiting-configuration-runs-nothing.md` |
| `docs/adr/0001-agent-first-reset.md`:81 | - | History. Leave it, or write "the former IMPLEMENTATION_DETAILS". |
| `docs/adr/0003-rule-ids-and-specs.md`:30 | - | History. Leave it, or write "the former IMPLEMENTATION_DETAILS". |
| `mimirheim/__main__.py`:147 | 12, Solve that hangs | ADR 0015, "A solve that hangs" |
| `mimirheim/config/example.yaml`:7 | 14 | README, "Topic naming convention" |
| `mimirheim/config/schema.py`:3270 | 14 | ADR 0009, and `docs/contract/topics.txt` for the topics |
| `mimirheim/config/schema.py`:3296 | 14 | ADR 0009, and `docs/contract/topics.txt` for the topics |
| `mimirheim/core/building_thermal.py`:96 | 8, Building thermal model (BTM) | ADR 0007, "The building" |
| `mimirheim/core/bundle.py`:310 | 4 | `debug_dump` in `mimirheim/core/model_builder.py`, and `tests/golden.py` |
| `mimirheim/core/bundle.py`:732 | 4 | `tests/golden.py` |
| `mimirheim/core/control_arbitration.py`:88 | 9, Equal devices | Spec `closed-loop-enforcer.md`, ARB-05; ADR 0008, "Why the rules are as they are" |
| `mimirheim/core/control_arbitration.py`:184 | 9, Enforcer selection | Spec `closed-loop-enforcer.md`, ARB-01 to ARB-17; Spec `closed-loop-enforcer.md`, ARB-02; ADR 0008, "Why the rules are as they are" |
| `mimirheim/core/control_arbitration.py`:276 | 9 | Spec `closed-loop-enforcer.md`, ARB-15 and ARB-16 |
| `mimirheim/core/control_arbitration.py`:342 | 9, Loadbalance suppression | Spec `closed-loop-enforcer.md`, ARB-02; ADR 0008, "Why the rules are as they are" |
| `mimirheim/core/enforcement.py`:28 | 9, Plans exactly on a limit | Spec `closed-loop-enforcer.md`, ARB-05; ADR 0008, "Why the rules are as they are" |
| `mimirheim/core/forecast.py`:269 | 7, Multi-source price merge | ADR 0012 |
| `mimirheim/core/model_builder.py`:67 | 8, Full-charge target probe (two-phase witness solve) | ADR 0011, "Details of the extra solve" |
| `mimirheim/core/model_builder.py`:326 | 8, Anti-roundtrip direction binary | ADR 0004, "A shared direction" |
| `mimirheim/core/model_builder.py`:461 | 9, Why the solver does not zero out closed-loop device variables | ADR 0008, "The solver still plans the power of the controlled device" |
| `mimirheim/core/objective.py`:224 | 8, Units of the objective | ADR 0003, "Units of the objective" |
| `mimirheim/core/objective.py`:533 | 10 | ADR 0003, "The size of `exchange_shaping_weight`" |
| `mimirheim/core/readiness.py`:39 | 11 | ADR 0015, "The solver runs on the main thread" |
| `mimirheim/core/recovery.py`:12 | 8, Recovery from outside a range | ADR 0013 |
| `mimirheim/core/solver_backend.py`:181 | 2, SOS2 implementation | ADR 0001, "SOS2" |
| `mimirheim/core/solver_backend.py`:257 | 2, CBC tuning parameters | ADR 0001, "Details of the settings" |
| `mimirheim/core/solver_backend.py`:353 | 2, CBC tuning parameters | ADR 0001, "Details of the settings" |
| `mimirheim/core/solver_backend.py`:448 | 2, CBC tuning parameters | ADR 0001, "Details of the settings" |
| `mimirheim/core/solver_backend.py`:536 | 2, SOS2 implementation | ADR 0001, "SOS2" |
| `mimirheim/devices/battery.py`:98 | 8, Idle-state binary (active[t]) | ADR 0004, "The idle state" |
| `mimirheim/devices/battery.py`:297 | 8, Idle-state binary (active[t]) | ADR 0004, "The idle state" |
| `mimirheim/devices/battery.py`:469 | 8, Idle-state binary (active[t]) | ADR 0004, "The idle state" |
| `mimirheim/devices/battery.py`:532 | 8, Power derating near SOC extremes | ADR 0005, "Reduced power near full and near empty" |
| `mimirheim/devices/battery.py`:596 | 8, SOC ratchet floor clamp | ADR 0011, "The raised minimum" |
| `mimirheim/devices/battery.py`:655 | 8, Full-charge target probe (two-phase witness solve) | ADR 0011, "Details of the extra solve" |
| `mimirheim/devices/battery.py`:686 | 8, Anti-roundtrip direction binary | ADR 0004, "A shared direction" |
| `mimirheim/devices/battery.py`:860 | 9, Battery eligibility | Spec `closed-loop-enforcer.md`, ARB-08 to ARB-11; Spec `closed-loop-enforcer.md`, ARB-12; ADR 0008, "Why the rules are as they are" |
| `mimirheim/devices/combi_heat_pump.py`:164 | 8, Thermal boiler and DHW tank dynamics | ADR 0007, "The tank" |
| `mimirheim/devices/combi_heat_pump.py`:343 | 8, Minimum run | ADR 0007, "The minimum run" |
| `mimirheim/devices/derating.py`:8 | 8, Power derating near SOC extremes | ADR 0005, "Reduced power near full and near empty" |
| `mimirheim/devices/ev.py`:79 | 8, Departure target and minimum charge power | ADR 0005, "The departure target of a car" |
| `mimirheim/devices/ev.py`:253 | 8, Idle-state binary (active[t]) | ADR 0004, "The idle state" |
| `mimirheim/devices/ev.py`:262 | 8, EV charge derating floor relaxation | ADR 0005, "Minimum power of an EV charger near full" |
| `mimirheim/devices/ev.py`:379 | 8, EV availability gate | ADR 0005, "A car that is not plugged in" |
| `mimirheim/devices/ev.py`:491 | 8, Idle-state binary (active[t]) | ADR 0004, "The idle state" |
| `mimirheim/devices/ev.py`:548 | 8, Power derating near SOC extremes | ADR 0005, "Reduced power near full and near empty" |
| `mimirheim/devices/ev.py`:568 | 8, EV charge derating floor relaxation | ADR 0005, "Minimum power of an EV charger near full" |
| `mimirheim/devices/ev.py`:606 | 8, Anti-roundtrip direction binary | ADR 0004, "A shared direction" |
| `mimirheim/devices/grid.py`:12 | 8, Grid device | ADR 0004, "One device or the grid" |
| `mimirheim/devices/grid.py`:96 | 8, Grid device | ADR 0004, "One device or the grid" |
| `mimirheim/devices/hybrid_inverter.py`:100 | 8, Idle-state binary (active[t]) | ADR 0004, "The idle state" |
| `mimirheim/devices/hybrid_inverter.py`:200 | 8, Idle-state binary (active[t]) | ADR 0004, "The idle state" |
| `mimirheim/devices/hybrid_inverter.py`:217 | 8, Hybrid inverter DC bus power balance | ADR 0005, "The DC bus of a hybrid inverter" |
| `mimirheim/devices/hybrid_inverter.py`:283 | 8, Hybrid inverter DC bus power balance | ADR 0005, "The DC bus of a hybrid inverter" |
| `mimirheim/devices/hybrid_inverter.py`:295 | 8, Piecewise efficiency (battery and EV) | ADR 0005, "Efficiency segments" |
| `mimirheim/devices/hybrid_inverter.py`:327 | 8, Hybrid inverter DC bus power balance | ADR 0005, "The DC bus of a hybrid inverter" |
| `mimirheim/devices/hybrid_inverter.py`:347 | 8, Idle-state binary (active[t]) | ADR 0004, "The idle state" |
| `mimirheim/devices/hybrid_inverter.py`:376 | 8, Power derating near SOC extremes | ADR 0005, "Reduced power near full and near empty" |
| `mimirheim/devices/hybrid_inverter.py`:435 | 8, Wear cost in objective terms | ADR 0005, "Wear of a hybrid inverter counts only" |
| `mimirheim/devices/hybrid_inverter.py`:523 | 9, Hybrid inverter eligibility | Spec `closed-loop-enforcer.md`, ARB-13; ADR 0008, "Why the rules are as they are" |
| `mimirheim/devices/minimum_run.py`:37 | 8, Minimum run | ADR 0007, "The minimum run" |
| `mimirheim/devices/storage.py`:135 | 9, Battery eligibility | Spec `closed-loop-enforcer.md`, ARB-08 to ARB-11; ADR 0008, "Why the rules are as they are" |
| `mimirheim/devices/thermal_boiler.py`:106 | 8, Which temperatures a tank can reach | ADR 0007, "Which temperatures a tank can reach" |
| `mimirheim/devices/thermal_boiler.py`:291 | 8, Thermal boiler and DHW tank dynamics | ADR 0007, "The tank"; ADR 0007, "The minimum run" |
| `mimirheim_helpers/baseload/homeassistant/AGENTS.md`:56 | - | ADR 0014 and ADR 0015 |
| `mimirheim_helpers/baseload/homeassistant_db/AGENTS.md`:58 | - | ADR 0014 and ADR 0015 |
| `mimirheim_helpers/baseload/static/AGENTS.md`:18 | - | ADR 0014 and ADR 0015 |
| `mimirheim_helpers/common/AGENTS.md`:18 | - | ADR 0014 and ADR 0015 |
| `mimirheim_helpers/prices/epexpredictor/AGENTS.md`:56 | - | ADR 0014 and ADR 0015 |
| `mimirheim_helpers/prices/nordpool/AGENTS.md`:56 | - | ADR 0014 and ADR 0015 |
| `mimirheim_helpers/prices/zonneplan/AGENTS.md`:21 | - | ADR 0014 and ADR 0015 |
| `mimirheim_helpers/pv/forecast.solar/AGENTS.md`:56 | - | ADR 0014 and ADR 0015 |
| `mimirheim_helpers/pv/open-meteo/AGENTS.md`:60 | - | ADR 0014 and ADR 0015 |
| `mimirheim_helpers/reporter/AGENTS.md`:18 | - | ADR 0014 and ADR 0015 |
| `mimirheim_helpers/scheduler/AGENTS.md`:17 | - | ADR 0014 and ADR 0015 |
| `scripts/check_preservation_ledger.py`:4 | - | The script reads the names of the documents from the ledger. |
| `scripts/check_preservation_ledger.py`:37 | - | The script reads the names of the documents from the ledger. |
| `tests/unit/test_preservation_ledger.py`:6 | - | Same as the script it tests. |
| `tests/unit/test_preservation_ledger.py`:51 | - | Same as the script it tests. |
| `tests/unit/test_preservation_ledger.py`:62 | - | Same as the script it tests. |
| `tests/unit/test_preservation_ledger.py`:152 | - | Same as the script it tests. |
| `tests/validator/rules/arbitration.py`:4 | 9 | Spec `closed-loop-enforcer.md` |
| `tests/validator/rules/battery.py`:225 | 8, SOC ratchet floor clamp | ADR 0011, "The raised minimum" |
| `tests/validator/rules/battery.py`:246 | 8, Known under-enforcement cases | ADR 0011, "Two cases in which a reachable target is missed" |
| `tests/validator/rules/hybrid_inverter.py`:7 | 8, Hybrid inverter DC bus power balance | ADR 0005, "The DC bus of a hybrid inverter" |
| `tests/validator/storage.py`:3 | 8, Piecewise efficiency | ADR 0005, "Efficiency segments"; ADR 0005, "Reduced power near full and near empty" |
| `tests/validator/thermal.py`:3 | 8, Thermal boiler and DHW tank dynamics | ADR 0007, "The tank"; ADR 0007, "The building" |
