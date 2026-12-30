# Preservation ledger

This ledger records what happened to every section of the retired plans (`plans/`) and of `IMPLEMENTATION_DETAILS/`, so that nothing of value is lost when those files are removed. It is a record for the maintainer and for the agents that remove the files, not a description of the software.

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
| Step 01 — Project scaffold | open | |
| References | open | |
| Files to create | open | |
| Tests first | open | |
| Implementation | open | |
| Implementation > pyproject.toml | open | |
| Implementation > __init__.py files | open | |
| Implementation > tests/conftest.py | open | |
| Implementation > .gitignore | open | |
| Acceptance criteria | open | |
| Done | open | |

### plans/done/02_config_schema.md

| Section | Outcome | Where or why |
|---|---|---|
| Step 02 — Config schema | open | |
| References | open | |
| Files to create | open | |
| Tests first | open | |
| Tests first > Happy path | open | |
| Tests first > Sad path | open | |
| Implementation | open | |
| Implementation > Models | open | |
| Implementation > load_config helper | open | |
| Implementation > mimirheim/config/example.yaml | open | |
| Acceptance criteria | open | |
| Done | open | |

### plans/done/03_core_models.md

| Section | Outcome | Where or why |
|---|---|---|
| Step 03 — Core runtime models (SolveBundle and SolveResult) | open | |
| References | open | |
| Files to create | open | |
| Note on SolveBundle fields | open | |
| Tests first | open | |
| Tests first > Happy path | open | |
| Tests first > Sad path | open | |
| Implementation | open | |
| Acceptance criteria | open | |
| Done | open | |

### plans/done/04_solver_backend.md

| Section | Outcome | Where or why |
|---|---|---|
| Step 04 — Solver backend | open | |
| References | open | |
| Files to create | open | |
| Tests first | open | |
| Implementation | open | |
| Implementation > 1. SolverBackend Protocol | open | |
| Implementation > 2. HiGHSSolverBackend | open | |
| Acceptance criteria | open | |
| Done | open | |

### plans/done/05_model_context.md

| Section | Outcome | Where or why |
|---|---|---|
| Step 05 — ModelContext | open | |
| References | open | |
| Files to create | open | |
| Tests first | open | |
| Implementation | open | |
| Acceptance criteria | open | |
| Done | open | |

### plans/done/06_device_grid.md

| Section | Outcome | Where or why |
|---|---|---|
| Step 06 — Grid device | open | |
| References | open | |
| Files to create | open | |
| Tests first | open | |
| Implementation | open | |
| Acceptance criteria | open | |
| Done | open | |

### plans/done/07_device_battery.md

| Section | Outcome | Where or why |
|---|---|---|
| Step 07 — Battery device | open | |
| References | open | |
| Files to create | open | |
| Tests first | open | |
| Implementation | open | |
| Implementation > Variables (declared in `add_variables`) | open | |
| Implementation > Constraints (added in `add_constraints`, receives `BatteryInputs`) | open | |
| Implementation > net_power | open | |
| Implementation > objective_terms | open | |
| Acceptance criteria | open | |
| Done | open | |

### plans/done/08_device_pv.md

| Section | Outcome | Where or why |
|---|---|---|
| Step 08 — PV device | open | |
| References | open | |
| Files to create | open | |
| Tests first | open | |
| Implementation | open | |
| Acceptance criteria | open | |
| Done | open | |

### plans/done/09_device_ev.md

| Section | Outcome | Where or why |
|---|---|---|
| Step 09 — EV charger device | open | |
| References | open | |
| Files to create | open | |
| Tests first | open | |
| Implementation | open | |
| Acceptance criteria | open | |
| Done | open | |

### plans/done/10_device_deferrable_load.md

| Section | Outcome | Where or why |
|---|---|---|
| Step 10 — Deferrable load device | open | |
| References | open | |
| Files to create | open | |
| Tests first | open | |
| Implementation | open | |
| Implementation > Variables (declared in `add_variables`) | open | |
| Implementation > Constraints (added in `add_constraints`, receives `DeferrableWindow \| None`) | open | |
| Acceptance criteria | open | |
| Done | open | |

### plans/done/11_device_static_load.md

| Section | Outcome | Where or why |
|---|---|---|
| Step 11 — Static load device | open | |
| References | open | |
| Files to create | open | |
| Tests first | open | |
| Implementation | open | |
| Acceptance criteria | open | |
| Done | open | |

### plans/done/12_objective_builder.md

| Section | Outcome | Where or why |
|---|---|---|
| Step 12 — ObjectiveBuilder and confidence helpers | open | |
| References | open | |
| Files to create | open | |
| Tests first | open | |
| Implementation | open | |
| Implementation > mimirheim/core/confidence.py | open | |
| Implementation > mimirheim/core/objective.py | open | |
| Implementation > mimirheim/core/objective.py > minimize_cost | open | |
| Implementation > mimirheim/core/objective.py > minimize_consumption | open | |
| Implementation > mimirheim/core/objective.py > balanced | open | |
| Implementation > mimirheim/core/objective.py > Hard cap constraints (all strategies) | open | |
| Acceptance criteria | open | |
| Done | open | |

### plans/done/13_model_builder.md

| Section | Outcome | Where or why |
|---|---|---|
| Step 13 — build_and_solve() and golden file scenarios | open | |
| References | open | |
| Files to create | open | |
| Tests first | open | |
| Tests first > tests/unit/test_horizon.py | open | |
| Tests first > Scenario tests | open | |
| Implementation | open | |
| Implementation > mimirheim/core/model_builder.py | open | |
| Implementation > Scenario input files | open | |
| Implementation > Golden file workflow | open | |
| Acceptance criteria | open | |
| Done | open | |

### plans/done/14_readiness.md

| Section | Outcome | Where or why |
|---|---|---|
| Step 14 — ReadinessState | open | |
| References | open | |
| Files to create | open | |
| Tests first | open | |
| Implementation | open | |
| Implementation > Internal state | open | |
| Implementation > Strategy handling | open | |
| Implementation > Staleness | open | |
| Implementation > snapshot() | open | |
| Acceptance criteria | open | |
| Done | open | |

### plans/done/15_io_layer.md

| Section | Outcome | Where or why |
|---|---|---|
| Step 15 — IO layer (input parser, MQTT publisher, MQTT client) | open | |
| References | open | |
| Files to create | open | |
| Tests first | open | |
| Tests first > tests/unit/test_input_parser.py | open | |
| Tests first > tests/unit/test_mqtt_publisher.py | open | |
| Implementation | open | |
| Implementation > mimirheim/io/input_parser.py | open | |
| Implementation > mimirheim/io/mqtt_publisher.py | open | |
| Implementation > mimirheim/io/mqtt_client.py | open | |
| Acceptance criteria | open | |
| Done | open | |

### plans/done/16_entrypoint_and_integration.md

| Section | Outcome | Where or why |
|---|---|---|
| Step 16 — Entry point and integration tests | open | |
| References | open | |
| Files to create | open | |
| Tests first | open | |
| Tests first > tests/conftest.py — amqtt broker fixture | open | |
| Tests first > tests/integration/test_mqtt_roundtrip.py | open | |
| Tests first > tests/integration/test_readiness_mqtt.py | open | |
| Implementation | open | |
| Implementation > mimirheim/__main__.py | open | |
| Acceptance criteria | open | |
| Done | open | |

### plans/done/17_minimize_consumption_phase2.md

| Section | Outcome | Where or why |
|---|---|---|
| Step 17 — `minimize_consumption` phase-2 cost optimisation | open | |
| References | open | |
| Files to modify | open | |
| Background | open | |
| Tests first | open | |
| Implementation | open | |
| Implementation > `mimirheim/core/objective.py` — `_minimize_consumption` | open | |
| Acceptance criteria | open | |
| Done | open | |

### plans/done/18_variable_pv_production.md

| Section | Outcome | Where or why |
|---|---|---|
| Step 18 — Variable PV production with solver control | open | |
| References | open | |
| Files to modify | open | |
| Background | open | |
| Files to create | open | |
| Tests first | open | |
| Implementation | open | |
| Implementation > `mimirheim/config/schema.py` — `PvCapabilitiesConfig` | open | |
| Implementation > `mimirheim/devices/pv.py` — `PvDevice` | open | |
| Implementation > `mimirheim/core/model_builder.py` | open | |
| Implementation > `mimirheim/io/mqtt_publisher.py` | open | |
| Acceptance criteria | open | |
| Done | open | |

### plans/done/19_grid_import_export_binary.md

| Section | Outcome | Where or why |
|---|---|---|
| Step 19 — Grid simultaneous import/export binary guard | open | |
| References | open | |
| Files to modify | open | |
| Background | open | |
| Tests first | open | |
| Implementation | open | |
| Implementation > `mimirheim/config/schema.py` — `GridConfig` | open | |
| Implementation > `mimirheim/devices/grid.py` — `Grid` | open | |
| Acceptance criteria | open | |
| Done | open | |

### plans/done/20_naive_cost_pv_export_credit.md

| Section | Outcome | Where or why |
|---|---|---|
| Step 20 — Fix PV export credit in naive cost baseline | open | |
| References | open | |
| Files to modify | open | |
| Background | open | |
| Tests first | open | |
| Implementation | open | |
| Implementation > `mimirheim/core/model_builder.py` — `_compute_naive_cost` | open | |
| Implementation > Golden file updates | open | |
| Acceptance criteria | open | |
| Done | open | |

### plans/done/21_battery_soc_penalty.md

| Section | Outcome | Where or why |
|---|---|---|
| Step 21 — Battery optimal SOC penalty | open | |
| References | open | |
| Files to modify | open | |
| Background | open | |
| Tests first | open | |
| Tests first > Config tests (`test_config_schema.py`) | open | |
| Tests first > Solver-behaviour tests (`test_battery_constraints.py`) | open | |
| Implementation | open | |
| Implementation > `mimirheim/config/schema.py` — `BatteryConfig` | open | |
| Implementation > `mimirheim/devices/battery.py` — `Battery` | open | |
| Acceptance criteria | open | |
| Done | open | |

### plans/done/22_battery_power_derating.md

| Section | Outcome | Where or why |
|---|---|---|
| Step 22 — Battery power derating near SOC extremes | open | |
| References | open | |
| Files to modify | open | |
| Background | open | |
| Tests first | open | |
| Tests first > Config tests (`test_config_schema.py`) | open | |
| Tests first > Solver tests (`test_battery_constraints.py`) | open | |
| Implementation | open | |
| Implementation > `mimirheim/config/schema.py` — `BatteryConfig` | open | |
| Implementation > `mimirheim/devices/battery.py` — `Battery.add_constraints` | open | |
| Acceptance criteria | open | |
| Done | open | |

### plans/done/23_battery_sos2_efficiency.md

| Section | Outcome | Where or why |
|---|---|---|
| Step 23 — Battery SOS2 piecewise-linear efficiency interpolation | open | |
| References | open | |
| Files to modify | open | |
| Background | open | |
| New config model | open | |
| Tests first | open | |
| Tests first > Config tests (`test_config_schema.py`) | open | |
| Tests first > Solver backend tests (`test_solver_backend.py`) | open | |
| Tests first > Battery solver tests (`test_battery_constraints.py`) | open | |
| Implementation | open | |
| Implementation > `mimirheim/config/schema.py` — new model and `BatteryConfig` changes | open | |
| Implementation > `mimirheim/core/solver_backend.py` — `SolverBackend` Protocol | open | |
| Implementation > `mimirheim/devices/battery.py` — `Battery` | open | |
| Acceptance criteria | open | |
| Done | open | |

### plans/done/24_hybrid_inverter_device.md

| Section | Outcome | Where or why |
|---|---|---|
| Step 24 — DC-coupled Hybrid Inverter device | open | |
| References | open | |
| Files to create | open | |
| Files to modify | open | |
| Background | open | |
| Tests first | open | |
| Implementation | open | |
| Implementation > `mimirheim/config/schema.py` | open | |
| Implementation > `mimirheim/devices/hybrid_inverter.py` | open | |
| Implementation > `mimirheim/core/model_builder.py` | open | |
| Acceptance criteria | open | |
| Done | open | |

### plans/done/25_thermal_boiler.md

| Section | Outcome | Where or why |
|---|---|---|
| Step 25 — Thermal boiler device (immersion heater and heat pump DHW) | open | |
| Architectural note | open | |
| References | open | |
| Files to create | open | |
| Files to modify | open | |
| Tests first | open | |
| Implementation | open | |
| Implementation > `mimirheim/config/schema.py` — new models | open | |
| Implementation > `mimirheim/core/bundle.py` — new input model | open | |
| Implementation > `mimirheim/devices/thermal_boiler.py` | open | |
| Implementation > `mimirheim/core/model_builder.py` | open | |
| Implementation > `mimirheim/io/mqtt_publisher.py` | open | |
| Acceptance criteria | open | |
| Done | open | |

### plans/done/26_space_heating.md

| Section | Outcome | Where or why |
|---|---|---|
| Step 26 — Space heating heat pump device | open | |
| Architectural note: why no building thermal model | open | |
| References | open | |
| Files to create | open | |
| Files to modify | open | |
| Tests first | open | |
| Implementation | open | |
| Implementation > `mimirheim/config/schema.py` — new models | open | |
| Implementation > `mimirheim/core/bundle.py` — new input model | open | |
| Implementation > `mimirheim/devices/space_heating.py` | open | |
| Acceptance criteria | open | |
| Done | open | |

### plans/done/27_combi_heat_pump.md

| Section | Outcome | Where or why |
|---|---|---|
| Step 27 — Combined DHW and space heating heat pump device | open | |
| Prerequisites | open | |
| Architectural note: why a separate device class | open | |
| References | open | |
| Files to create | open | |
| Files to modify | open | |
| Tests first | open | |
| Implementation | open | |
| Implementation > `mimirheim/config/schema.py` — new models | open | |
| Implementation > `mimirheim/core/bundle.py` — new input model | open | |
| Implementation > `mimirheim/devices/combi_heat_pump.py` | open | |
| Acceptance criteria | open | |
| Done | open | |

### plans/done/28_building_thermal_model.md

| Section | Outcome | Where or why |
|---|---|---|
| Step 28 — Building thermal model for space heating and combi heat pump | open | |
| Architectural note: extending the degree-days demand model | open | |
| MILP formulation | open | |
| MILP formulation > Variables (new, per step `t` in the horizon) | open | |
| MILP formulation > Parameters (per step `t`, supplied as inputs) | open | |
| MILP formulation > Dynamics constraint (for each step `t`) | open | |
| MILP formulation > Comfort constraints | open | |
| MILP formulation > Replacement of the degree-days constraint | open | |
| MILP formulation > Terminal value | open | |
| References | open | |
| Files to create | open | |
| Files to modify | open | |
| Tests first | open | |
| Tests first > Shared fixture | open | |
| Tests first > `test_btm_dynamics_no_hp` | open | |
| Tests first > `test_btm_dynamics_with_hp` | open | |
| Tests first > `test_btm_comfort_min_enforced` | open | |
| Tests first > `test_btm_comfort_max_enforced` | open | |
| Tests first > `test_btm_preheat_shifts_hp_to_cheap_steps` | open | |
| Tests first > `test_btm_outdoor_forecast_shorter_than_horizon_raises` | open | |
| Tests first > `test_btm_sp_on_off_replaces_heat_needed_constraint` | open | |
| Tests first > `test_btm_sp_sos2_mode_applies_btm` | open | |
| Tests first > `test_btm_combi_hp_sh_mode_applies_btm` | open | |
| Tests first > `test_btm_combi_hp_dhw_and_sh_both_satisfied` | open | |
| Tests first > `test_btm_degree_days_path_unchanged_when_btm_not_set` | open | |
| Implementation | open | |
| Implementation > `mimirheim/config/schema.py` — new models | open | |
| Implementation > `mimirheim/core/bundle.py` — extend existing input models | open | |
| Implementation > `mimirheim/devices/space_heating.py` — BTM branch | open | |
| Implementation > `mimirheim/devices/combi_heat_pump.py` — BTM branch | open | |
| Implementation > `mimirheim/io/input_parser.py` — new parsing functions | open | |
| Implementation > `mimirheim/io/mqtt_client.py` — subscribe to BTM topics | open | |
| Implementation > `mimirheim/core/readiness.py` — track BTM topics and assemble bundle | open | |
| Implementation > `mimirheim/io/ha_discovery.py` — input sensors for BTM | open | |
| Implementation > `mimirheim/config/example.yaml` — BTM configuration example | open | |
| Acceptance criteria | open | |
| Done | open | |

### plans/done/29_zero_export_flags.md

| Section | Outcome | Where or why |
|---|---|---|
| Step 29 — Zero-export mode flags for PV and EV devices | open | |
| References | open | |
| Background | open | |
| What this plan does NOT do | open | |
| Config design | open | |
| Config design > Why a dedicated `EvCapabilitiesConfig` | open | |
| Config design > New `EvOutputsConfig` | open | |
| `apply_zero_export_flags` logic | open | |
| Call order in `__main__.py` | open | |
| Publisher changes | open | |
| `model_builder.py` changes | open | |
| `ha_discovery.py` changes | open | |
| Config validation warning | open | |
| Files to modify | open | |
| Files to create | open | |
| Tests first | open | |
| Tests first > `tests/unit/test_post_process.py` (new file) | open | |
| Tests first > `tests/unit/test_config_schema.py` additions | open | |
| Acceptance criteria | open | |
| Move to done | open | |

### plans/done/30_pv_staged_power.md

| Section | Outcome | Where or why |
|---|---|---|
| Step 30 — Staged power output for PV inverters | open | |
| References | open | |
| Background | open | |
| What this plan does NOT do | open | |
| Config design | open | |
| Config design > New field: `production_stages` | open | |
| Config design > Validation rules (model_validator on `PvConfig`) | open | |
| Config design > Published setpoint | open | |
| Solver formulation | open | |
| Solver formulation > Variables | open | |
| Solver formulation > Exactly-one constraint (selection) | open | |
| Solver formulation > Effective output and power balance | open | |
| Solver formulation > Consequence for `net_power` | open | |
| Solver formulation > Setting `power_limit_kw` in the setpoint | open | |
| Interaction with `on_off` and `power_limit` | open | |
| Files to modify | open | |
| Files to create | open | |
| Tests first | open | |
| Tests first > `tests/unit/test_pv_constraints.py` additions | open | |
| Tests first > `tests/unit/test_config_schema.py` additions | open | |
| Acceptance criteria | open | |
| Move to done | open | |

### plans/done/32_solver_rewrite_docs.md

| Section | Outcome | Where or why |
|---|---|---|
| Step 32 — Update IMPLEMENTATION_DETAILS and README for CBC backend | open | |
| References | open | |
| Files to modify | open | |
| Background | open | |
| Changes to IMPLEMENTATION_DETAILS.md | open | |
| Changes to IMPLEMENTATION_DETAILS.md > Section 2 — Solver backend | open | |
| Changes to README.md | open | |
| Changes to README.md > Section 2 — Mathematical model, Solver paragraph | open | |
| Acceptance criteria | open | |

### plans/done/33_cbc_solver_backend.md

| Section | Outcome | Where or why |
|---|---|---|
| Step 33 — Implement CBCSolverBackend (TDD) | open | |
| References | open | |
| Files to modify | open | |
| Background | open | |
| TDD workflow | open | |
| TDD workflow > 1. Write the new tests first (must fail because CBCSolverBackend does not exist) | open | |
| TDD workflow > 2. Add `mip` to pyproject.toml | open | |
| TDD workflow > 3. Implement CBCSolverBackend in solver_backend.py | open | |
| TDD workflow > 4. Run the new tests | open | |
| TDD workflow > 5. Run the full unit test suite to confirm no regression | open | |
| Critical implementation notes | open | |
| Critical implementation notes > `mip.minimize` and `mip.maximize` require an expression, not a scalar | open | |
| Critical implementation notes > `var.x` returns `None` before the first solve | open | |
| Critical implementation notes > `mip.INTEGER` with lb=0.0, ub=1.0 is equivalent to `mip.BINARY` | open | |
| Critical implementation notes > The SOS2 emulation is identical to HiGHSSolverBackend | open | |
| Acceptance criteria | open | |

### plans/done/34_migrate_unit_tests.md

| Section | Outcome | Where or why |
|---|---|---|
| Step 34 — Migrate unit test fixtures and model_builder to CBCSolverBackend | open | |
| References | open | |
| Files to modify | open | |
| Files to modify > Production code (1 line each) | open | |
| Files to modify > Unit test files (14 files) | open | |
| Background | open | |
| Changes | open | |
| Changes > In every affected test file | open | |
| Changes > In `mimirheim/core/model_builder.py` | open | |
| Note on test_solver_backend.py | open | |
| Verification procedure | open | |
| Verification procedure > 1. Run unit tests only (no scenario tests) | open | |
| Verification procedure > 2. Run scenario tests to observe expected failures | open | |
| Verification procedure > 3. Run benchmark tests | open | |
| Critical checks before signing off this step | open | |
| Acceptance criteria | open | |

### plans/done/35_golden_file_regen.md

| Section | Outcome | Where or why |
|---|---|---|
| Step 35 — Regenerate golden files with CBC | open | |
| References | open | |
| Files to modify | open | |
| Background | open | |
| Procedure | open | |
| Procedure > 1. Confirm all unit tests still pass before touching golden files | open | |
| Procedure > 2. Observe the current golden file failures | open | |
| Procedure > 3. Regenerate | open | |
| Procedure > 4. Review each diff | open | |
| Procedure > 5. Commit the regenerated golden files | open | |
| Procedure > 6. Run the full test suite to confirm a clean baseline | open | |
| If a scenario solve_status is "infeasible" in the new golden file | open | |
| Acceptance criteria | open | |

### plans/done/36_remove_highs.md

| Section | Outcome | Where or why |
|---|---|---|
| Step 36 — Remove HiGHS and clean up | open | |
| References | open | |
| Files to modify | open | |
| Background | open | |
| Changes | open | |
| Changes > 1. Remove `highspy` from pyproject.toml | open | |
| Changes > 2. Remove `HiGHSSolverBackend` from solver_backend.py | open | |
| Changes > 3. Update test_solver_backend.py | open | |
| Changes > 4. Delete benchmark diagnostic scripts | open | |
| Changes > 5. Verify no remaining highspy references | open | |
| Final verification procedure | open | |
| Final verification procedure > 1. Full clean reinstall | open | |
| Final verification procedure > 2. Full test suite | open | |
| Final verification procedure > 3. Application smoke test | open | |
| Acceptance criteria | open | |

### plans/done/37_benchmark_verification.md

| Section | Outcome | Where or why |
|---|---|---|
| Step 37 — Benchmark verification and performance baseline | open | |
| References | open | |
| Files to modify | open | |
| Background | open | |
| Benchmark scenarios | open | |
| Procedure | open | |
| Procedure > 1. Run all three benchmarks | open | |
| Procedure > 2. Evaluate worst_case_7d completion | open | |
| Procedure > 3. Run the full test suite one final time | open | |
| Procedure > 4. Record the new performance baseline | open | |
| Procedure > 5. Commit | open | |
| If worst_case_7d is slower than expected | open | |
| Acceptance criteria | open | |

### plans/done/38_schema_ui_annotations.md

| Section | Outcome | Where or why |
|---|---|---|
| Step 38 — Schema UI annotations and coverage test | open | |
| Purpose | open | |
| References | open | |
| Design: annotation keys | open | |
| Design: annotation keys > Named-map device key annotation (`ui_instance_name_description`) | open | |
| Grouping guide | open | |
| Grouping guide > `BatteryConfig` | open | |
| Files to modify | open | |
| Files to create | open | |
| Tests first | open | |
| Tests first > Coverage test: every field has a `ui_label` | open | |
| Tests first > Coverage test: every field has a `ui_group` | open | |
| Tests first > Coverage test: named-map models have `ui_instance_name_description` | open | |
| Tests first > Schema file freshness test | open | |
| Tests first > Round-trip test: a minimal valid config validates cleanly | open | |
| Tests first > Round-trip test: deliberately invalid values are rejected | open | |
| Implementation | open | |
| Implementation > 1. Annotate `mimirheim/config/schema.py` | open | |
| Implementation > 2. Add `ui_instance_name_description` to named-map model configs | open | |
| Implementation > 3. Write `scripts/generate_schema_json.py` | open | |
| Implementation > 4. Annotate all helper config modules | open | |
| Implementation > 5. Generate `schema.json` | open | |
| Acceptance criteria | open | |
| Commit | open | |

### plans/done/38_zero_export_enforcer_and_system_constraints.md

| Section | Outcome | Where or why |
|---|---|---|
| Plan 38 — Zero-export enforcer selection and system-level dispatch constraints | open | |
| Motivation | open | |
| Motivation > Issue 1 — Broadcasting zero_export_mode to all capable devices is wrong | open | |
| Motivation > Issue 2 — Inter-battery roundtrip energy waste (and same for EVs) | open | |
| Motivation > Issue 3 — EV minimum charge power not enforced | open | |
| Relevant IMPLEMENTATION_DETAILS sections | open | |
| Part A — Zero-export enforcer selection (post-process, no solver change) | open | |
| Part A — Zero-export enforcer selection (post-process, no solver change) > Design | open | |
| Part A — Zero-export enforcer selection (post-process, no solver change) > Files to create/edit | open | |
| Part A — Zero-export enforcer selection (post-process, no solver change) > Tests to write first (in `tests/unit/test_post_process.py`) | open | |
| Part A — Zero-export enforcer selection (post-process, no solver change) > Acceptance criteria | open | |
| Part B — System-direction constraints: anti-roundtrip (solver change) | open | |
| Part B — System-direction constraints: anti-roundtrip (solver change) > Design | open | |
| Part B — System-direction constraints: anti-roundtrip (solver change) > Implication for `mode[t]` variable ownership | open | |
| Part B — System-direction constraints: anti-roundtrip (solver change) > Files to create/edit | open | |
| Part B — System-direction constraints: anti-roundtrip (solver change) > Tests to write first | open | |
| Part B — System-direction constraints: anti-roundtrip (solver change) > Acceptance criteria | open | |
| Part C — Device minimum operating power (solver change) | open | |
| Part C — Device minimum operating power (solver change) > Motivation | open | |
| Part C — Device minimum operating power (solver change) > Design | open | |
| Part C — Device minimum operating power (solver change) > Files to create/edit | open | |
| Part C — Device minimum operating power (solver change) > Tests to write first | open | |
| Part C — Device minimum operating power (solver change) > Acceptance criteria | open | |
| Sequencing | open | |
| Acceptance criteria (all parts combined) | open | |

### plans/done/39_pv_control_mode_simplification.md

| Section | Outcome | Where or why |
|---|---|---|
| Plan 39 — PV control mode simplification | open | |
| Motivation | open | |
| Design | open | |
| Design > Schema changes | open | |
| Design > Solver changes in `pv.py` | open | |
| Design > `ha_discovery.py` | open | |
| Design > Documentation | open | |
| Relevant IMPLEMENTATION_DETAILS sections | open | |
| Files to create/edit | open | |
| Tests to write first | open | |
| Acceptance criteria | open | |
| Sequencing | open | |

### plans/done/42_mode_semantics_and_matrix.md

| Section | Outcome | Where or why |
|---|---|---|
| Plan 42 — Formalize mode semantics, activation triggers, and replace legacy fields | open | |
| Motivation | open | |
| Relevant IMPLEMENTATION_DETAILS sections | open | |
| Scope | open | |
| Mode taxonomy | open | |
| Mode taxonomy > 1. Two-layer architecture | open | |
| Mode taxonomy > 2. Capability flags per device class | open | |
| Mode taxonomy > 2. Capability flags per device class > Battery | open | |
| Mode taxonomy > 2. Capability flags per device class > EV charger | open | |
| Mode taxonomy > 2. Capability flags per device class > PV | open | |
| Activation trigger per device class | open | |
| Activation trigger per device class > Battery and EV `zero_exchange` activation | open | |
| Activation trigger per device class > EV `loadbalance` activation | open | |
| Field replacement (breaking change, no compat layer) | open | |
| Field replacement (breaking change, no compat layer) > Battery | open | |
| Field replacement (breaking change, no compat layer) > EV charger | open | |
| Field replacement (breaking change, no compat layer) > PV | open | |
| Field replacement (breaking change, no compat layer) > DeviceSetpoint | open | |
| Mode compatibility matrix (normative) | open | |
| Files to create/edit | open | |
| Files to create/edit > Tests (write first — all must fail before implementation) | open | |
| Files to create/edit > Implementation | open | |
| Acceptance criteria | open | |
| Notes for follow-up plans | open | |

### plans/done/43_mode_arbitration_and_authority_engine.md

| Section | Outcome | Where or why |
|---|---|---|
| Plan 43 — Arbitration engine, enforcer selection, and numeric robustness | open | |
| Motivation | open | |
| Relevant IMPLEMENTATION_DETAILS sections | open | |
| Prerequisites | open | |
| Design | open | |
| Design > 1. New module: `mimirheim/core/control_arbitration.py` | open | |
| Design > 2. Solve loop integration | open | |
| Design > 3. Delete `apply_zero_export_flags` | open | |
| Design > 4. Step classification | open | |
| Design > 5. Candidate eligibility | open | |
| Design > 6. Scoring eligible candidates | open | |
| Design > 7. Hysteresis and dwell | open | |
| Design > 8. `loadbalance` mode for EV | open | |
| Design > 9. Config additions | open | |
| Design > 10. EV `zero_exchange` unplugged fallback | open | |
| Files to create/edit | open | |
| Files to create/edit > Tests (write first — all must fail before implementation) | open | |
| Files to create/edit > Implementation | open | |
| Acceptance criteria | open | |

### plans/done/44_mode_aware_solver_integration.md

| Section | Outcome | Where or why |
|---|---|---|
| Plan 44 — Solver accuracy documentation and exchange-shaping secondary term | open | |
| Motivation | open | |
| Relevant IMPLEMENTATION_DETAILS sections | open | |
| Prerequisites | open | |
| Design | open | |
| Design > 1. No solver variable changes for closed-loop steps | open | |
| Design > 2. Optional exchange-shaping secondary term | open | |
| Design > 3. SOC continuity documentation | open | |
| Files to create/edit | open | |
| Files to create/edit > Tests (write first — all must fail before implementation) | open | |
| Files to create/edit > Implementation | open | |
| Acceptance criteria | open | |

### plans/done/47_hioo_ha_discovery_device_json.md

| Section | Outcome | Where or why |
|---|---|---|
| Plan 47 — Rework mimirheim main app HA discovery to single-topic device JSON | open | |
| Motivation | open | |
| Critical design decisions | open | |
| Critical design decisions > Home Assistant version requirement | open | |
| Critical design decisions > Single discovery topic per mimirheim instance | open | |
| Critical design decisions > Availability is optional inside device JSON | open | |
| Critical design decisions > The payload size concern is manageable | open | |
| Relevant source locations | open | |
| Tests first | open | |
| Tests first > New test cases to add (replace old format-specific tests): | open | |
| Tests first > Existing tests to update | open | |
| Implementation | open | |
| Implementation > `mimirheim/io/ha_discovery.py` — rewrite `publish_discovery()` | open | |
| Example config note | open | |
| Acceptance criteria | open | |

### plans/done/49_topic_autoderiv_global.md

| Section | Outcome | Where or why |
|---|---|---|
| Plan 49 — Auto-derive global system topics from `mqtt.topic_prefix` | open | |
| Motivation | open | |
| Relevant IMPLEMENTATION_DETAILS sections | open | |
| New convention: IMPLEMENTATION_DETAILS §12 | open | |
| Critical design decisions | open | |
| Critical design decisions > Derivation in the schema, not the IO layer | open | |
| Critical design decisions > `model_validator(mode="after")` can mutate Pydantic v2 models | open | |
| Critical design decisions > `OutputsConfig` fields change from required `str` to `str \| None` | open | |
| Critical design decisions > `OutputsConfig` validator remains in `MimirheimConfig`, not inside `OutputsConfig` | open | |
| Critical design decisions > `reporting.notify_topic` default is fixed | open | |
| Naming convention (global topics) | open | |
| Relevant source locations | open | |
| Tests first | open | |
| Implementation | open | |
| Implementation > `mimirheim/config/schema.py` | open | |
| Implementation > `mimirheim/config/schema.py` > `OutputsConfig` | open | |
| Implementation > `mimirheim/config/schema.py` > `ReportingConfig` | open | |
| Implementation > `mimirheim/config/schema.py` > `MimirheimConfig` — new validator | open | |
| Implementation > `mimirheim/config/schema.py` > `MimirheimConfig.__doc__` and field docstrings | open | |
| Implementation > `mimirheim/io/mqtt_client.py` | open | |
| Implementation > `mimirheim/config/example.yaml` | open | |
| Implementation > `IMPLEMENTATION_DETAILS.md` — new §12 | open | |
| Implementation > `README.md` | open | |
| Acceptance criteria | open | |

### plans/done/50_topic_autoderiv_devices.md

| Section | Outcome | Where or why |
|---|---|---|
| Plan 50 — Auto-derive all device-level topics — the MQTT topic naming convention | open | |
| Motivation | open | |
| Relevant IMPLEMENTATION_DETAILS sections | open | |
| Prerequisites | open | |
| Critical design decisions | open | |
| Critical design decisions > Derivation is the only change; readiness and IO are unaffected | open | |
| Critical design decisions > Per-device capability validators are removed | open | |
| Critical design decisions > `SocTopicConfig.topic` becomes `str \| None` | open | |
| Critical design decisions > `DeferrableLoadConfig` required topic fields become optional | open | |
| Critical design decisions > Why "owning" the input namespace matters | open | |
| Complete device-level topic naming convention | open | |
| Complete device-level topic naming convention > Input topics | open | |
| Complete device-level topic naming convention > Output topics | open | |
| Relevant source locations | open | |
| Tests first | open | |
| Implementation | open | |
| Implementation > `mimirheim/config/schema.py` — field changes | open | |
| Implementation > `mimirheim/config/schema.py` — field changes > `SocTopicConfig` | open | |
| Implementation > `mimirheim/config/schema.py` — field changes > `EvInputsConfig` | open | |
| Implementation > `mimirheim/config/schema.py` — field changes > `BatteryOutputsConfig` | open | |
| Implementation > `mimirheim/config/schema.py` — field changes > `EvOutputsConfig` | open | |
| Implementation > `mimirheim/config/schema.py` — field changes > `PvConfig` | open | |
| Implementation > `mimirheim/config/schema.py` — field changes > `StaticLoadConfig` | open | |
| Implementation > `mimirheim/config/schema.py` — field changes > `HybridInverterConfig` | open | |
| Implementation > `mimirheim/config/schema.py` — field changes > `DeferrableLoadConfig` | open | |
| Implementation > `mimirheim/config/schema.py` — field changes > `ThermalBoilerInputsConfig` | open | |
| Implementation > `mimirheim/config/schema.py` — field changes > `SpaceHeatingInputsConfig` | open | |
| Implementation > `mimirheim/config/schema.py` — field changes > `CombiHeatPumpInputsConfig` | open | |
| Implementation > `mimirheim/config/schema.py` — field changes > `BuildingThermalInputsConfig` | open | |
| Implementation > `mimirheim/config/schema.py` — remove per-device validators | open | |
| Implementation > `mimirheim/config/schema.py` — new `_derive_device_topics` validator | open | |
| Implementation > `mimirheim/config/example.yaml` — rewrite device sections | open | |
| Implementation > `IMPLEMENTATION_DETAILS.md` — extend §12 | open | |
| Implementation > `README.md` | open | |
| Golden files and scenario configs | open | |
| Acceptance criteria | open | |

### plans/done/54_hybrid_inverter_feature_parity.md

| Section | Outcome | Where or why |
|---|---|---|
| Plan 54 — Hybrid inverter feature parity with Battery and PV devices | open | |
| Motivation | open | |
| Relevant source locations | open | |
| IMPLEMENTATION_DETAILS sections | open | |
| Design decisions | open | |
| Design decisions > 1. `terminal_soc_var()` is a one-liner | open | |
| Design decisions > 2. `optimal_lower_soc_kwh` and `_soc_low` variables follow Battery exactly | open | |
| Design decisions > 3. SOC derating constraints are DC-bus side, not AC side | open | |
| Design decisions > 4. Min power floors follow Battery exactly | open | |
| Design decisions > 5. `capabilities` and `outputs` config classes are new, minimal | open | |
| Design decisions > 6. `model_builder` adds `zero_exchange_active` to hybrid setpoints | open | |
| Design decisions > 7. Publisher adds a hybrid inverter `exchange_mode` publishing block | open | |
| Design decisions > 8. `objective_terms()` wear cost uses AC net power | open | |
| Design decisions > 9. Config validators follow Battery's `_validate_derating` | open | |
| TDD workflow | open | |
| TDD workflow > Step 1 — write failing tests | open | |
| TDD workflow > Step 1 — write failing tests > `tests/unit/test_config_schema.py` — new class `TestHybridInverterConfig` | open | |
| TDD workflow > Step 1 — write failing tests > `tests/unit/test_hybrid_inverter_constraints.py` — add new test functions | open | |
| TDD workflow > Step 1 — write failing tests > `tests/unit/test_mqtt_publisher.py` — add hybrid inverter zero-exchange test | open | |
| TDD workflow > Step 2 — implement | open | |
| TDD workflow > Step 2 — implement > 2a. `mimirheim/config/schema.py` | open | |
| TDD workflow > Step 2 — implement > 2b. `mimirheim/devices/hybrid_inverter.py` | open | |
| TDD workflow > Step 2 — implement > 2c. `mimirheim/core/model_builder.py` | open | |
| TDD workflow > Step 2 — implement > 2d. `mimirheim/io/mqtt_publisher.py` | open | |
| TDD workflow > Step 3 — verify | open | |
| Acceptance criteria | open | |
| Out of scope | open | |

### plans/done/55_hybrid_inverter_post_solve_integration.md

| Section | Outcome | Where or why |
|---|---|---|
| Plan 55 — Hybrid inverter post-solve integration gaps | open | |
| Motivation | open | |
| Relevant source locations | open | |
| IMPLEMENTATION_DETAILS sections | open | |
| Design decisions | open | |
| Design decisions > D1. Hybrid inverter type priority sits between EV and PV in arbitration | open | |
| Design decisions > D2. `_max_charge_kw` for hybrid inverters uses `max_charge_kw` from config | open | |
| Design decisions > D3. `_efficiency_at_power` for hybrid inverters uses `inverter_efficiency` | open | |
| Design decisions > D4. Wear cost lookup in `_build_candidates` adds a hybrid inverter branch | open | |
| Design decisions > D5. `_build_idle_result` must zero hybrid inverter kW | open | |
| Design decisions > D6. `_compute_soc_credit` uses `hybrid_inverter_inputs` SOC delta | open | |
| Design decisions > D7. F4 and F5 are mechanical changes, no design risk | open | |
| TDD workflow | open | |
| TDD workflow > Step 1 — Run the baseline | open | |
| TDD workflow > Step 2 — Write failing tests | open | |
| TDD workflow > Step 2 — Write failing tests > `tests/unit/test_control_arbitration.py` | open | |
| TDD workflow > Step 2 — Write failing tests > `tests/unit/test_post_process.py` | open | |
| TDD workflow > Step 2 — Write failing tests > `tests/unit/test_model_builder.py` | open | |
| TDD workflow > Step 3 — Implement F4 and F5 (mqtt_client.py) | open | |
| TDD workflow > Step 4 — Implement F2 (`post_process.py`) | open | |
| TDD workflow > Step 5 — Implement F3 (`model_builder.py` + `bundle.py`) | open | |
| TDD workflow > Step 5 — Implement F3 (`model_builder.py` + `bundle.py`) > 5a. Extend `ScheduleStep` in `bundle.py` | open | |
| TDD workflow > Step 5 — Implement F3 (`model_builder.py` + `bundle.py`) > 5b. Populate `device_soc_kwh` in `build_and_solve` | open | |
| TDD workflow > Step 5 — Implement F3 (`model_builder.py` + `bundle.py`) > 5c. Rewrite `_compute_soc_credit` to use `device_soc_kwh` | open | |
| TDD workflow > Step 6 — Implement F1 (`control_arbitration.py`) | open | |
| TDD workflow > Step 6 — Implement F1 (`control_arbitration.py`) > 6a. `_TYPE_PRIORITY` | open | |
| TDD workflow > Step 6 — Implement F1 (`control_arbitration.py`) > 6b. `_max_charge_kw` — add hybrid inverter branch | open | |
| TDD workflow > Step 6 — Implement F1 (`control_arbitration.py`) > 6c. `_efficiency_at_power` — add hybrid inverter branch | open | |
| TDD workflow > Step 6 — Implement F1 (`control_arbitration.py`) > 6d. Wear cost in `_build_candidates` — add hybrid inverter branch | open | |
| TDD workflow > Step 6 — Implement F1 (`control_arbitration.py`) > 6e. `_collect_zex_capable` — add hybrid inverter iteration | open | |
| TDD workflow > Step 7 — Full test suite | open | |
| Files to create or edit | open | |
| Acceptance criteria | open | |

### plans/done/61_setpoint_forecast_attributes.md

| Section | Outcome | Where or why |
|---|---|---|
| Plan 61 — Solver forecast attributes on HA setpoint sensors | open | |
| Purpose | open | |
| Relevant IMPLEMENTATION_DETAILS sections | open | |
| Scope | open | |
| Decisions | open | |
| Decisions > Source topic | open | |
| Decisions > Template strategy | open | |
| Decisions > Template shape per device type | open | |
| Decisions > Device type classification in ha_discovery.py | open | |
| Decisions > `enabled_by_default` | open | |
| Decisions > HA recorder and attribute size | open | |
| Files to create or edit | open | |
| TDD workflow | open | |
| TDD workflow > Step 0 — add jinja2 as a dev dependency | open | |
| TDD workflow > Step 1 — write failing tests | open | |
| TDD workflow > Step 2 — implement in ha_discovery.py | open | |
| TDD workflow > Step 3 — run the full test suite | open | |
| TDD workflow > Step 4 — documentation updates | open | |
| Acceptance criteria | open | |

### plans/done/63_config_output_capability_properties.md

| Section | Outcome | Where or why |
|---|---|---|
| Plan 63 — Computed output-capability properties on device config models | open | |
| Purpose | open | |
| Relevant IMPLEMENTATION_DETAILS sections | open | |
| Scope | open | |
| Properties to add | open | |
| Properties to add > `BatteryConfig` | open | |
| Properties to add > `EvConfig` | open | |
| Properties to add > `PvConfig` | open | |
| Properties to add > `HybridInverterConfig` | open | |
| Callers to update | open | |
| Callers to update > `mimirheim/io/mqtt_publisher.py` | open | |
| Callers to update > `mimirheim/io/ha_discovery.py` | open | |
| TDD workflow | open | |
| TDD workflow > Step 1 — Confirm baseline | open | |
| TDD workflow > Step 2 — Write tests (red) | open | |
| TDD workflow > Step 3 — Implement properties (green) | open | |
| TDD workflow > Step 4 — Update callers | open | |
| TDD workflow > Step 5 — Final check | open | |
| Acceptance criteria | open | |

### plans/done/66_battery_soc_ratchet.md

| Section | Outcome | Where or why |
|---|---|---|
| 66 — Periodic climb to 100% SOC (battery care) | open | |
| 1. Ground truth: what BatteryLife actually does | open | |
| 2. What we keep, what we change, and why | open | |
| 2. What we keep, what we change, and why > The deviation that matters: floor plus deadline | open | |
| 2. What we keep, what we change, and why > Where the deadline step comes from | open | |
| 2. What we keep, what we change, and why > Infeasibility trap in the floor | open | |
| 3. Where the state lives | open | |
| 4. Config sketch | open | |
| 5. Tests required | open | |
| 6. The open question, and how it was settled | open | |
| 7. Known limitations, accepted deliberately | open | |
| 8. What was built | open | |

### plans/done/67_soc_ratchet_hold.md

| Section | Outcome | Where or why |
|---|---|---|
| 67 — Hold at the top, and plan for 100% (soc_ratchet) | open | |
| 1. Ground truth | open | |
| 2. Decisions | open | |
| 3. Tests first | open | |
| 4. Files | open | |
| 5. Acceptance | open | |
| 6. Known and out of scope | open | |

### plans/done/68_condense_code_comments.md

| Section | Outcome | Where or why |
|---|---|---|
| Step 68 — Condense code comments and docstrings | open | |
| Why | open | |
| Relevant IMPLEMENTATION_DETAILS sections | open | |
| Step 0 — Split IMPLEMENTATION_DETAILS.md into an index + per-section files (done) | open | |
| Step 1 — Update CLAUDE.md's comment rule (done) | open | |
| Step 2 — Per-file condensation pass (done) | open | |
| Deferred (out of scope for this step) | open | |
| Results | open | |
| Acceptance criteria | open | |

## helpers

### plans/done/39_config_editor_service.md

| Section | Outcome | Where or why |
|---|---|---|
| Step 39 — Config editor service: foundation, CRUD component, batteries, PV proof | open | |
| Purpose | open | |
| References | open | |
| Architecture overview | open | |
| Architecture overview > Why stdlib `http.server` rather than FastAPI | open | |
| Architecture overview > No build step for the frontend | open | |
| Files to create | open | |
| Files to modify | open | |
| Editor service config model (`config.py`) | open | |
| HTTP API | open | |
| HTTP API > `GET /` | open | |
| HTTP API > `GET /static/<filename>` | open | |
| HTTP API > `GET /api/schema` | open | |
| HTTP API > `GET /api/config` | open | |
| HTTP API > `POST /api/config` | open | |
| Frontend architecture (`app.js`) | open | |
| Frontend architecture (`app.js`) > Schema reader | open | |
| Frontend architecture (`app.js`) > Form builder | open | |
| Frontend architecture (`app.js`) > CRUD component | open | |
| Frontend architecture (`app.js`) > Tab bar | open | |
| s6 service (`container/etc/s6-overlay/s6-rc.d/config-editor/run`) | open | |
| Tests | open | |
| Tests > `tests/unit/test_config_editor_server.py` | open | |
| Tests > `tests/unit/test_config_editor_crud_generic.py` | open | |
| Wiki page (`wiki/Helpers/Config-Editor.md`) | open | |
| Acceptance criteria | open | |
| Commit | open | |

### plans/done/40_config_editor_completion.md

| Section | Outcome | Where or why |
|---|---|---|
| Step 40 — Config editor completion: remaining devices and helper tabs | open | |
| Purpose | open | |
| References | open | |
| Remaining device tabs | open | |
| Helper tabs | open | |
| Helper tabs > Helper tabs | open | |
| Helper tabs > Baseload tab — variant selector | open | |
| New API endpoints | open | |
| New API endpoints > `GET /api/helper-configs` | open | |
| New API endpoints > `POST /api/helper-config/<filename>` | open | |
| New API endpoints > `GET /api/helper-schemas` | open | |
| Files to modify | open | |
| Tests | open | |
| Tests > `tests/unit/test_config_editor_server.py` additions | open | |
| Tab ordering in the UI | open | |
| Wiki updates | open | |
| Wiki updates > `wiki/Helpers/Config-Editor.md` extension | open | |
| Wiki updates > `wiki/Quick-Start.md` addition | open | |
| Acceptance criteria | open | |
| Commit | open | |

### plans/done/40_scheduler_apscheduler_rewrite.md

| Section | Outcome | Where or why |
|---|---|---|
| Plan 40 — Rewrite scheduler to use APScheduler | open | |
| Motivation | open | |
| Relevant documentation | open | |
| Decision: APScheduler version | open | |
| Decision: config format | open | |
| Files to create or modify | open | |
| New `scheduler/loop.py` design | open | |
| New tests in `tests/unit/test_loop.py` | open | |
| New tests in `tests/unit/test_loop.py` > Tests to write (before implementing) | open | |
| APScheduler logging | open | |
| Acceptance criteria | open | |
| TDD workflow | open | |

### plans/done/41_pv_ml_forecast_helper.md

| Section | Outcome | Where or why |
|---|---|---|
| Plan 41 — ML-based PV forecast helper (pv_ml_learner) | open | |
| Overview | open | |
| Critical concerns — read before implementing anything | open | |
| Critical concerns — read before implementing anything > 1. Meteoserver API | open | |
| Critical concerns — read before implementing anything > 2. KNMI data access via knmi-py | open | |
| Critical concerns — read before implementing anything > 3. Training window and Home Assistant database access | open | |
| Critical concerns — read before implementing anything > 4. Cold start and minimum seasonal coverage | open | |
| Critical concerns — read before implementing anything > 5. Night-hour detection via measured irradiance | open | |
| Critical concerns — read before implementing anything > 6. Feature alignment between training and inference | open | |
| Critical concerns — read before implementing anything > 7. Inverter on/off and production-limiting state | open | |
| Critical concerns — read before implementing anything > 8. Model persistence and daemon restart safety | open | |
| Critical concerns — read before implementing anything > 9. Confidence values | open | |
| Dependencies | open | |
| Implementation sequence | open | |
| Implementation sequence > Step 1 — Scaffold | open | |
| Implementation sequence > Step 2 — Config schema (`config.py`) | open | |
| Implementation sequence > Step 3 — Persistent storage (`storage.py`) | open | |
| Implementation sequence > Step 4 — KNMI fetcher (`knmi_fetcher.py`) | open | |
| Implementation sequence > Step 5 — HA actuals ingester (`ha_actuals.py`) | open | |
| Implementation sequence > Step 6 — Meteoserver fetcher (`meteoserver_fetcher.py`) | open | |
| Implementation sequence > Step 7 — Dataset builder (`dataset_builder.py`) | open | |
| Implementation sequence > Step 8 — Feature engineering (`features.py`) | open | |
| Implementation sequence > Step 9 — Model trainer (`trainer.py`) | open | |
| Implementation sequence > Step 10 — Predictor (`predictor.py`) | open | |
| Implementation sequence > Step 11 — Publisher (`publisher.py`) | open | |
| Implementation sequence > Step 12 — Main daemon (`__main__.py`) | open | |
| Acceptance criteria (full tool) | open | |
| What this plan explicitly does not cover | open | |

### plans/done/45_reporter_and_render_improvements.md

| Section | Outcome | Where or why |
|---|---|---|
| Plan 45 — mimirheim reporter: rendering library, analyse improvements, and event-driven reporting daemon | open | |
| Motivation | open | |
| Critical design decisions | open | |
| Critical design decisions > The rendering library is the primary artifact | open | |
| Critical design decisions > Dumps stay on the filesystem; MQTT carries only a notification | open | |
| Critical design decisions > `reporting:` is decoupled from `debug:` | open | |
| Critical design decisions > The reporter is a `HelperDaemon` subclass | open | |
| Critical design decisions > The output is fully static HTML | open | |
| Relevant source locations | open | |
| Part A — mimirheim changes | open | |
| Part A — mimirheim changes > A1. `ReportingConfig` schema | open | |
| Part A — mimirheim changes > A2. Notification in `__main__.py` | open | |
| Part A — mimirheim changes > A3. `example.yaml` addition | open | |
| Part A — mimirheim changes > A4. Tests | open | |
| Part B — `reporter/render.py` (rendering library) | open | |
| Part B — `reporter/render.py` (rendering library) > Package location | open | |
| Part B — `reporter/render.py` (rendering library) > Public API | open | |
| Part B — `reporter/render.py` (rendering library) > R1 — Grid import/export bars + net exchange line (was Plan 45 Improvement 1) | open | |
| Part B — `reporter/render.py` (rendering library) > R2 — Summary dashboard panel (was Plan 45 Improvement 2) | open | |
| Part B — `reporter/render.py` (rendering library) > R3 — Closed-loop shading in SOC chart rows (was Plan 45 Improvement 3) | open | |
| Part B — `reporter/render.py` (rendering library) > R4 — Closed-loop flag columns in data table (was Plan 45 Improvement 4) | open | |
| Part B — `reporter/render.py` (rendering library) > R5 — Table row colour-coding (was Plan 45 Improvement 5) | open | |
| Part B — `reporter/render.py` (rendering library) > R6 — Shared plotly.js (was Plan 45 Improvement 7) | open | |
| Part C — `scripts/analyse_dump.py` changes | open | |
| Part C — `scripts/analyse_dump.py` changes > C1. Replace inline rendering with import | open | |
| Part C — `scripts/analyse_dump.py` changes > C2. Batch CLI modes (`--all`, `--last N`) | open | |
| Part D — `mimirheim-reporter` daemon | open | |
| Part D — `mimirheim-reporter` daemon > D1. Package layout | open | |
| Part D — `mimirheim-reporter` daemon > D2. `pyproject.toml` | open | |
| Part D — `mimirheim-reporter` daemon > D3. `ReporterConfig` schema (`reporter/config.py`) | open | |
| Part D — `mimirheim-reporter` daemon > D4. `ReporterDaemon` (`reporter/daemon.py`) | open | |
| Part D — `mimirheim-reporter` daemon > D5. Inventory management (`reporter/inventory.py`) | open | |
| Part D — `mimirheim-reporter` daemon > D6. `index.html` (`reporter/static/index.html`) | open | |
| Part D — `mimirheim-reporter` daemon > D7. Garbage collection (`reporter/gc.py`) | open | |
| Part D — `mimirheim-reporter` daemon > D8. Tests | open | |
| Part E — Docker | open | |
| Implementation sequence | open | |
| Acceptance criteria | open | |
| Acceptance criteria > Part A | open | |
| Acceptance criteria > Part B + C | open | |
| Acceptance criteria > Part D | open | |

### plans/done/46_helper_stats_and_ha_device.md

| Section | Outcome | Where or why |
|---|---|---|
| Plan 46 — Helper run statistics and extended HA discovery | open | |
| Motivation | open | |
| Critical design decisions | open | |
| Critical design decisions > `CycleResult` replaces `datetime \| None` as the return type of `_run_cycle()` | open | |
| Critical design decisions > `stats_topic` is a standalone config field, independent of HA discovery | open | |
| Critical design decisions > Timing and stats are collected by `HelperDaemon`, not by the helper | open | |
| Critical design decisions > Stale discovery cleanup is `HelperDaemon`'s responsibility | open | |
| Stats payload | open | |
| Relevant source locations | open | |
| Tests first | open | |
| Tests first > `mimirheim_helpers/common/tests/unit/test_daemon.py` — new test cases | open | |
| Tests first > `mimirheim_helpers/common/tests/unit/test_discovery.py` — new file | open | |
| Implementation | open | |
| Implementation > Step 1 — `helper_common/cycle.py` (new file) | open | |
| Implementation > Step 2 — `helper_common/discovery.py` (extend) | open | |
| Implementation > Step 3 — `helper_common/daemon.py` (modify) | open | |
| Implementation > Step 4 — Migrate all five concrete helpers | open | |
| Config schema additions | open | |
| Acceptance criteria | open | |

### plans/done/48_reporter_ha_apex_charts.md

| Section | Outcome | Where or why |
|---|---|---|
| Plan 48 — Reporter MQTT topics for HA ApexCharts visualisation | open | |
| Motivation | open | |
| Critical design decisions | open | |
| Critical design decisions > Why MQTT and not direct HA WebSocket/REST API | open | |
| Critical design decisions > One payload per chart topic, replaced after every solve | open | |
| Critical design decisions > Data format: JSON object with named series arrays | open | |
| Critical design decisions > Only device types present in the dump are included | open | |
| Critical design decisions > The summary payload mirrors the render helpers' economic summary | open | |
| Critical design decisions > HA discovery is optional, controlled by `ha_discovery.enabled` in reporter config | open | |
| Critical design decisions > The reporter does NOT need `HomeAssistantConfig` from `helper_common` | open | |
| Critical design decisions > Chart and summary topics are independent of `reporting.enabled` | open | |
| Relevant source locations | open | |
| Tests first | open | |
| Tests first > `tests/unit/test_config_schema.py` — additions | open | |
| Tests first > `tests/unit/test_chart_publisher.py` — new file | open | |
| Tests first > `tests/unit/test_daemon_chart.py` — new file | open | |
| Implementation | open | |
| Implementation > Step 1 — `reporter/config.py` additions | open | |
| Implementation > Step 2 — `reporter/chart_publisher.py` (new file) | open | |
| Implementation > Step 3 — `reporter/daemon.py` modifications | open | |
| Example HA dashboard | open | |
| Acceptance criteria | open | |

### plans/done/51_baseload_ha_db_energy_sensors.md

| Section | Outcome | Where or why |
|---|---|---|
| Plan 51 — Energy sensor support and outlier detection for baseload_ha_db | open | |
| Motivation | open | |
| Relevant source locations | open | |
| Design decisions | open | |
| Design decisions > Sensor type detection — automatic from the database | open | |
| Design decisions > Energy sensor delta computation | open | |
| Design decisions > Outlier detection -- P95 relative threshold | open | |
| Design decisions > Uniform output format | open | |
| Design decisions > Config changes -- minimal | open | |
| Tests to write first (all must fail before implementation begins) | open | |
| Tests to write first (all must fail before implementation begins) > `tests/unit/test_fetcher.py` additions | open | |
| Tests to write first (all must fail before implementation begins) > `tests/unit/test_forecast.py` additions | open | |
| Tests to write first (all must fail before implementation begins) > `tests/unit/test_config.py` additions | open | |
| Implementation sequence | open | |
| Acceptance criteria | open | |

### plans/done/52_ha_addon_repository.md

| Section | Outcome | Where or why |
|---|---|---|
| Home Assistant Add-on Repository — Conversion Plan | open | |
| Overview | open | |
| Reference material | open | |
| Target repository layout | open | |
| Target repository layout > Source layout (inside `hioo`) | open | |
| Target repository layout > Published layout (`simonetti/hassio-addons` — user-facing) | open | |
| Step 1 — Create the GitHub repositories | open | |
| Step 2 — Add-on config.yaml | open | |
| Step 2 — Add-on config.yaml > `mimirheim/config.yaml` (stable) | open | |
| Step 2 — Add-on config.yaml > `mimirheim-beta/config.yaml` (testing / edge) | open | |
| Step 3 — Dockerfile adaptation | open | |
| Step 3 — Dockerfile adaptation > Base image change | open | |
| Step 3 — Dockerfile adaptation > Remove manual s6-overlay installation | open | |
| Step 3 — Dockerfile adaptation > Replace apt with apk | open | |
| Step 3 — Dockerfile adaptation > Add required OCI and HA labels | open | |
| Step 3 — Dockerfile adaptation > Config path — backwards-compatible symlink | open | |
| Step 3 — Dockerfile adaptation > Non-root user | open | |
| Step 3 — Dockerfile adaptation > VOLUME directive | open | |
| Step 3 — Dockerfile adaptation > Full Stage 2 structure after changes | open | |
| Step 4 — Directory mapping: config, data, and share | open | |
| Step 6 — Automatic MQTT injection from the HA broker integration | open | |
| Step 6 — Automatic MQTT injection from the HA broker integration > 5.1 — config.yaml: declare the MQTT service dependency | open | |
| Step 6 — Automatic MQTT injection from the HA broker integration > 5.2 — cont-init.d script: read credentials and publish to s6 environment | open | |
| Step 6 — Automatic MQTT injection from the HA broker integration > 5.3 — s6 run scripts: use with-contenv | open | |
| Step 6 — Automatic MQTT injection from the HA broker integration > 5.4 — Python: env var override applied before Pydantic validation | open | |
| Step 6 — Automatic MQTT injection from the HA broker integration > 5.5 — client_id in YAML config remains required | open | |
| Step 6 — Per-service enable/disable and config-editor ingress | open | |
| Step 6 — Per-service enable/disable and config-editor ingress > 6.1 — cont-init.d: read options and publish service enable flags | open | |
| Step 6 — Per-service enable/disable and config-editor ingress > 6.2 — s6 run scripts: check the enable flag | open | |
| Step 6 — Per-service enable/disable and config-editor ingress > 6.3 — Config-editor: ingress and IP allowlist | open | |
| Step 7 — Shared image, dual-channel tag strategy | open | |
| Step 8 — GitHub Actions CI/CD | open | |
| Step 8 — GitHub Actions CI/CD > `hioo/.github/workflows/deploy-hassio.yaml` — subtree push to `hassio-addons` | open | |
| Step 8 — GitHub Actions CI/CD > `hassio-repository/.github/workflows/builder.yaml` — dispatcher | open | |
| Step 8 — GitHub Actions CI/CD > `hassio-repository/.github/workflows/build-app.yaml` — reusable per-app builder | open | |
| Step 9 — Version management | open | |
| Step 10 — Translations and user-facing text | open | |
| Step 11 — Documentation files | open | |
| Step 11 — Documentation files > `DOCS.md` | open | |
| Step 11 — Documentation files > `CHANGELOG.md` | open | |
| Step 12 — Icon and logo | open | |
| Step 13 — Migration checklist | open | |
| Step 14 — Open questions and decisions before implementation | open | |
| Summary of files to create | open | |

### plans/done/53_pv_ml_learner_ha_db_url.md

| Section | Outcome | Where or why |
|---|---|---|
| Plan 53 — Multi-backend HA database support for pv_ml_learner | open | |
| Motivation | open | |
| Relevant source locations | open | |
| IMPLEMENTATION_DETAILS sections | open | |
| Design decisions | open | |
| Design decisions > Config field: `db_path` → `db_url` | open | |
| Design decisions > Engine factory: SQLite read-only gate | open | |
| Design decisions > `_ingest_pv_actuals_from_ha` signature | open | |
| Design decisions > Driver extras in pyproject.toml | open | |
| TDD workflow | open | |
| TDD workflow > Step 1 — write failing tests | open | |
| TDD workflow > Step 1 — write failing tests > `tests/unit/test_config.py` — add to `TestPvLearnerConfig` | open | |
| TDD workflow > Step 1 — write failing tests > `tests/unit/test_ha_actuals.py` — update existing engine test | open | |
| TDD workflow > Step 2 — implement | open | |
| TDD workflow > Step 3 — verify | open | |
| Acceptance criteria | open | |

### plans/done/56_config_editor_comment_preservation.md

| Section | Outcome | Where or why |
|---|---|---|
| Plan 56 — Config editor YAML comment preservation | open | |
| Motivation | open | |
| Current behavior | open | |
| Relevant source locations | open | |
| Design decisions | open | |
| Design decisions > D1. Use ruamel.yaml for comment-preserving round-trip editing | open | |
| Design decisions > D2. Deep merge strategy preserves existing structure | open | |
| Design decisions > D3. Handle new keys gracefully (no comments on additions) | open | |
| Design decisions > D4. Atomic writes with temp file remain unchanged | open | |
| Design decisions > D5. Extract to helper function for reuse | open | |
| Design decisions > D6. Graceful handling of malformed existing YAML | open | |
| Design decisions > D7. Preserve ruamel.yaml formatting preferences | open | |
| TDD workflow | open | |
| TDD workflow > Step 1 — Install dependency and import | open | |
| TDD workflow > Step 2 — Write the helper function | open | |
| TDD workflow > Step 3 — Write failing unit test | open | |
| TDD workflow > Step 4 — Replace yaml.dump() calls with helper | open | |
| TDD workflow > Step 5 — Verify test passes | open | |
| TDD workflow > Step 6 — Manual integration test | open | |
| TDD workflow > Step 7 — Edge case tests | open | |
| Files to modify | open | |
| Acceptance criteria | open | |
| Risks and mitigations | open | |
| Follow-up work (out of scope) | open | |
| References | open | |

### plans/done/57_config_editor_mqtt_topic_ux.md

| Section | Outcome | Where or why |
|---|---|---|
| Plan 57 — Config editor MQTT topic UX improvements | open | |
| Motivation | open | |
| Scope and non-goals | open | |
| Current behaviour | open | |
| Current behaviour > Problem 1 — Placeholders show templates, not values | open | |
| Current behaviour > Problem 2 — `mimir_topic_prefix` is per-helper and siloed | open | |
| Current behaviour > Problem 3 — Device names must match but no link is shown | open | |
| Relevant source locations | open | |
| Design decisions | open | |
| Design decisions > D1. Phase 1: Resolve placeholders to real values in the frontend | open | |
| Design decisions > D2. Phase 2: Auto-propagate `mimir_topic_prefix` across helpers | open | |
| Design decisions > D3. Phase 3: Device name dropdowns for coupled fields | open | |
| Design decisions > D4. Test coverage strategy | open | |
| Design decisions > D5. Ordering of phases | open | |
| TDD workflow | open | |
| TDD workflow > Phase 3 — Schema `ui_source` metadata | open | |
| TDD workflow > Phase 1 — Placeholder resolution (JS, manual verification) | open | |
| TDD workflow > Phase 2 — Prefix propagation (JS, manual verification) | open | |
| Files to create or edit | open | |
| Files to create or edit > Phase 3 (Python) | open | |
| Files to create or edit > Phase 1 (JavaScript) | open | |
| Files to create or edit > Phase 2 (JavaScript) | open | |
| Acceptance criteria | open | |
| Acceptance criteria > Phase 3 | open | |
| Acceptance criteria > Phase 1 | open | |
| Acceptance criteria > Phase 2 | open | |

### plans/done/58_zonneplan_prices_helper.md

| Section | Outcome | Where or why |
|---|---|---|
| Step 58 — Zonneplan prices helper | open | |
| Purpose | open | |
| Relevant IMPLEMENTATION_DETAILS sections | open | |
| API reference | open | |
| API reference > Authentication flow | open | |
| API reference > Token refresh | open | |
| API reference > Account discovery | open | |
| API reference > Price data | open | |
| Package location and layout | open | |
| Configuration schema (`config.py`) | open | |
| Token and pending-auth state (`token.py`) | open | |
| API client (`api.py`) | open | |
| In-daemon authentication flow (`auth.py`) | open | |
| In-daemon authentication flow (`auth.py`) > Logging during auth | open | |
| Fetcher (`fetcher.py`) | open | |
| Daemon (`__main__.py`) | open | |
| Status reporting | open | |
| Output format | open | |
| Tests to write first (TDD) | open | |
| Tests to write first (TDD) > `tests/test_config.py` | open | |
| Tests to write first (TDD) > `tests/test_token.py` | open | |
| Tests to write first (TDD) > `tests/test_fetcher.py` | open | |
| Tests to write first (TDD) > `tests/test_auth.py` | open | |
| Tests to write first (TDD) > `tests/test_api.py` | open | |
| Implementation sequence | open | |
| Acceptance criteria | open | |

### plans/done/59_helper_forecast_sensors.md

| Section | Outcome | Where or why |
|---|---|---|
| Plan 59 — HA forecast sensors for input helpers | open | |
| Purpose | open | |
| Relevant IMPLEMENTATION_DETAILS sections | open | |
| Scope | open | |
| Decisions | open | |
| Decisions > What is the sensor state value? | open | |
| Decisions > How is the current step extracted in HA? | open | |
| Decisions > Should the sensor have a device_class? | open | |
| Decisions > Does the sensor history pollute the HA recorder? | open | |
| Decisions > One sensor per helper or one sensor per output topic? | open | |
| Decisions > Stale topic cleanup | open | |
| Files to create or edit | open | |
| TDD workflow | open | |
| TDD workflow > Step 1 — config.py: add `forecast_sensor` field | open | |
| TDD workflow > Step 2 — discovery.py: publish_forecast_sensor() | open | |
| TDD workflow > Step 3 — concrete helper overrides | open | |
| TDD workflow > Step 4 — run full suite | open | |
| Acceptance criteria | open | |
| Acceptance criteria > Step 5 — documentation updates | open | |

### plans/done/60_discovery_multi_button.md

| Section | Outcome | Where or why |
|---|---|---|
| Plan 60 — HA discovery: shared device for multi-button helpers | open | |
| Purpose | open | |
| Relevant IMPLEMENTATION_DETAILS sections | open | |
| Scope | open | |
| Decisions | open | |
| Decisions > Option A — shared `device_id` parameter (chosen) | open | |
| Decisions > Option B — accept a list of buttons in a single call (rejected) | open | |
| Decisions > Stats sensors under the merged device | open | |
| Decisions > Naming | open | |
| Files to create or edit | open | |
| TDD workflow | open | |
| TDD workflow > Step 1 — test_discovery.py: device_id parameter | open | |
| TDD workflow > Step 2 — discovery.py: implement device_id parameter | open | |
| TDD workflow > Step 3 — pv_ml_learner/tests/unit/test_discovery.py: new test file | open | |
| TDD workflow > Step 4 — pv_ml_learner/__main__.py: pass shared device_id | open | |
| TDD workflow > Step 5 — complete the unit tests in test_discovery.py | open | |
| TDD workflow > Step 6 — run the full test suite | open | |
| Acceptance criteria | open | |
| Acceptance criteria > Step 7 — documentation updates | open | |

### plans/done/62_reporter_chart_topic_removal.md

| Section | Outcome | Where or why |
|---|---|---|
| Plan 62 — Deprecate and remove reporter chart_topic | open | |
| Purpose | open | |
| Prerequisites | open | |
| Semantic differences to document before starting | open | |
| Semantic differences to document before starting > 1. PV and baseload aggregation | open | |
| Semantic differences to document before starting > 2. Timestamps | open | |
| Semantic differences to document before starting > 3. Battery charge_kw sign convention | open | |
| Semantic differences to document before starting > 4. Battery SOC series starting point | open | |
| Relevant IMPLEMENTATION_DETAILS sections | open | |
| Scope | open | |
| Decisions | open | |
| Decisions > Config field removal strategy | open | |
| Decisions > HA discovery entity removal | open | |
| Decisions > chart_publisher.py or summary_publisher.py | open | |
| Files to delete | open | |
| TDD workflow | open | |
| TDD workflow > Step 1 — confirm baseline | open | |
| TDD workflow > Step 2 — delete test_daemon_chart.py | open | |
| TDD workflow > Step 3 — remove chart_topic from test_config_schema.py | open | |
| TDD workflow > Step 4 — remove chart_topic from config.py | open | |
| TDD workflow > Step 5 — remove chart methods from daemon.py | open | |
| TDD workflow > Step 6 — remove or rename chart_publisher.py | open | |
| TDD workflow > Step 7 — update wiki and docs | open | |
| TDD workflow > Step 8 — final test run | open | |
| Acceptance criteria | open | |

### plans/done/64_reporter_mqtt_removal.md

| Section | Outcome | Where or why |
|---|---|---|
| Plan 64 — Remove all MQTT publishing from the reporter | open | |
| Purpose | open | |
| Prerequisites | open | |
| Decisions | open | |
| Decisions > Where the schedule aggregation lives | open | |
| Decisions > HA discovery: `last_solve` attributes | open | |
| Decisions > Config field removal strategy | open | |
| Decisions > Reporter becomes a pure subscriber | open | |
| Relevant IMPLEMENTATION_DETAILS sections | open | |
| Scope | open | |
| Scope > In scope (core — `mimirheim/`) | open | |
| Scope > In scope (reporter — `mimirheim_helpers/reporter/`) | open | |
| Scope > In scope (wiki/docs) | open | |
| Scope > Not in scope | open | |
| Files to delete | open | |
| TDD workflow | open | |
| TDD workflow > Step 1 — confirm baseline | open | |
| TDD workflow > Step 2 — write failing tests for the three new `last_solve` fields | open | |
| TDD workflow > Step 3 — implement `_schedule_summary()` and update `publish_last_solve_status` | open | |
| TDD workflow > Step 4 — delete reporter summary tests | open | |
| TDD workflow > Step 5 — remove reporter MQTT code | open | |
| TDD workflow > Step 6 — update wiki and docs | open | |
| TDD workflow > Step 7 — final test run | open | |
| Acceptance criteria | open | |

### plans/done/65_zonneplan_quarterly_prices.md

| Section | Outcome | Where or why |
|---|---|---|
| Plan 65 — Zonneplan quarterly prices via the consumer-prices chart endpoint | open | |
| Purpose | open | |
| Branch | open | |
| Prerequisites | open | |
| Decisions | open | |
| Decisions > 1. Endpoint and client method | open | |
| Decisions > 2. Response parsing | open | |
| Decisions > 3. Staleness filter — use `end_date`, not a fixed time-floor | open | |
| Decisions > 4. Configurable chart source | open | |
| Decisions > 5. `fetch_prices` signature change | open | |
| Decisions > 6. `__main__.py` — remove connection UUID resolution | open | |
| Decisions > 7. No config migration needed for existing users | open | |
| Scope | open | |
| Scope > In scope | open | |
| Scope > Not in scope | open | |
| Scope > Files deleted | open | |
| TDD workflow | open | |
| TDD workflow > Step 0 — safety check before deleting anything | open | |
| TDD workflow > Step 1 — write failing tests for `get_consumer_prices` | open | |
| TDD workflow > Step 2 — implement `get_consumer_prices`, delete `get_summary`/`get_connection_uuid` | open | |
| TDD workflow > Step 3 — write failing tests for the new fetcher behaviour | open | |
| TDD workflow > Step 4 — implement the new fetcher | open | |
| TDD workflow > Step 5 — config field | open | |
| TDD workflow > Step 6 — wire up `__main__.py` | open | |
| TDD workflow > Step 7 — full helper test run | open | |
| TDD workflow > Step 8 — full repo test run | open | |
| TDD workflow > Step 9 — documentation | open | |
| Acceptance criteria | open | |
| Open risks (updated after live verification) | open | |

### plans/done/69_multi_source_price_merge.md

| Section | Outcome | Where or why |
|---|---|---|
| 69 — Multi-source price merge | open | |
| 1. Problem | open | |
| 2. Decisions | open | |
| 3. Merge algorithm | open | |
| 4. Horizon computation must union, not intersect, across price sources | open | |
| 5. Files | open | |
| 6. Tests first | open | |
| 7. Acceptance | open | |
| 8. Known and out of scope | open | |

### plans/done/70_epexpredictor_prices_helper.md

| Section | Outcome | Where or why |
|---|---|---|
| Step 70 - EpexPredictor prices helper | open | |
| Purpose | open | |
| Relevant IMPLEMENTATION_DETAILS sections | open | |
| API reference | open | |
| API reference > `GET /prices` | open | |
| Package location and layout | open | |
| Configuration schema (`config.py`) | open | |
| Fetcher (`fetcher.py`) | open | |
| Series / confidence (`series.py`) | open | |
| Daemon (`__main__.py`) | open | |
| Output format | open | |
| Tests to write first (TDD) | open | |
| Tests to write first (TDD) > `tests/unit/test_config.py` | open | |
| Tests to write first (TDD) > `tests/unit/test_fetcher.py` | open | |
| Tests to write first (TDD) > `tests/unit/test_series.py` | open | |
| Tests to write first (TDD) > `tests/unit/test_publisher.py` | open | |
| Tests to write first (TDD) > `tests/unit/test_main.py` | open | |
| Implementation sequence | open | |
| Acceptance criteria | open | |
| Known and out of scope | open | |

## implementation-details

### IMPLEMENTATION_DETAILS/01_configuration_parsing_and_validation.md

| Section | Outcome | Where or why |
|---|---|---|
| 1. Configuration parsing & validation | open | |
| Rationale | open | |
| Known limitations | open | |
| Usage pattern | open | |
| Unknown fields are forbidden | open | |

### IMPLEMENTATION_DETAILS/02_solver_backend.md

| Section | Outcome | Where or why |
|---|---|---|
| 2. Solver backend | open | |
| Rationale | open | |
| Configurable time limit | open | |
| SolverBackend interface | open | |
| python-mip API mapping | open | |
| SOS2 implementation | open | |
| CBC tuning parameters | open | |

### IMPLEMENTATION_DETAILS/03_config_schema_design.md

| Section | Outcome | Where or why |
|---|---|---|
| 3. Config schema design | open | |
| Rationale | open | |
| Consequence | open | |

### IMPLEMENTATION_DETAILS/04_testing_architecture.md

| Section | Outcome | Where or why |
|---|---|---|
| 4. Testing architecture | open | |
| Core requirement: `build_and_solve()` is a pure function | open | |
| Test layers | open | |
| Test layers > Layer 1 — Unit tests (no I/O, no broker) | open | |
| Test layers > Layer 2 — Solver regression tests with golden files | open | |
| Test layers > Layer 3 — MQTT integration tests (in-process broker) | open | |
| Golden file format | open | |
| Test directory layout | open | |
| CI matrix | open | |

### IMPLEMENTATION_DETAILS/05_debug_solve_dump.md

| Section | Outcome | Where or why |
|---|---|---|
| 5. Debug solve dump | open | |
| Decision: structured JSON dump when debug.enabled is True | open | |
| Output file format | open | |
| Rationale | open | |
| Configuration | open | |
| Security note | open | |

### IMPLEMENTATION_DETAILS/06_pydantic_config_models_as_device_constructor_arguments.md

| Section | Outcome | Where or why |
|---|---|---|
| 6. Pydantic config models as device constructor arguments | open | |
| Rationale | open | |
| Boundary rule | open | |
| Confidence is external, not internal | open | |

### IMPLEMENTATION_DETAILS/07_solvebundle_and_per_device_input_models.md

| Section | Outcome | Where or why |
|---|---|---|
| 7. SolveBundle and per-device input models | open | |
| Why Pydantic for input models too | open | |
| Forecast resampling (`mimirheim/core/forecast.py`) | open | |
| Forecast resampling (`mimirheim/core/forecast.py`) > Multi-source price merge | open | |
| Boundary rule for inputs | open | |

### IMPLEMENTATION_DETAILS/08_mip_model_design.md

| Section | Outcome | Where or why |
|---|---|---|
| 8. MIP model design: device contract, split variables, piecewise efficiency, and objective builder | open | |
| ModelContext | open | |
| Device method contract | open | |
| Grid device | open | |
| Split charge/discharge variables | open | |
| Anti-roundtrip direction binary | open | |
| Idle-state binary (`active[t]`) | open | |
| Piecewise efficiency (battery and EV) | open | |
| Wear cost in objective terms | open | |
| Units of the objective | open | |
| Vendor capability flags | open | |
| ObjectiveBuilder | open | |
| Power balance constraint | open | |
| Thermal boiler and DHW tank dynamics | open | |
| Space heating heat pump model | open | |
| Combi heat pump model | open | |
| Building thermal model (BTM) | open | |
| Full-charge target probe (two-phase witness solve) | open | |
| SOC ratchet floor clamp | open | |
| Power derating near SOC extremes | open | |
| EV charge derating | open | |
| EV charge derating > EV charge derating floor relaxation | open | |
| EV availability gate | open | |
| Hybrid inverter DC bus power balance | open | |

### IMPLEMENTATION_DETAILS/09_arbitration_engine_and_closed_loop_enforcer_selection.md

| Section | Outcome | Where or why |
|---|---|---|
| 9. Arbitration engine and closed-loop enforcer selection | open | |
| Why the solver does not zero out closed-loop device variables | open | |
| Enforcer selection | open | |
| Enforcer selection > Battery eligibility | open | |
| Enforcer selection > Hybrid inverter eligibility | open | |
| Enforcer selection > Protected holds | open | |
| Loadbalance suppression | open | |

### IMPLEMENTATION_DETAILS/10_exchange_shaping_secondary_term.md

| Section | Outcome | Where or why |
|---|---|---|
| 10. Exchange-shaping secondary term | open | |

### IMPLEMENTATION_DETAILS/11_concurrency_model.md

| Section | Outcome | Where or why |
|---|---|---|
| 11. Concurrency model | open | |
| Thread structure | open | |
| Readiness state | open | |
| No concurrent solves | open | |
| `build_and_solve()` is thread-safe | open | |

### IMPLEMENTATION_DETAILS/12_fault_resilience.md

| Section | Outcome | Where or why |
|---|---|---|
| 12. Fault resilience | open | |
| Infeasible solve | open | |
| Solver exception | open | |
| Stale inputs | open | |
| MQTT disconnection | open | |
| Config load failure | open | |
| `mimir/status/last_solve` topic | open | |

### IMPLEMENTATION_DETAILS/13_development_environment_and_dependency_management.md

| Section | Outcome | Where or why |
|---|---|---|
| 13. Development environment and dependency management | open | |
| Rationale | open | |
| Common commands | open | |
| Dependency groups | open | |
| `.venv` management | open | |

### IMPLEMENTATION_DETAILS/14_mqtt_topic_naming_convention_and_auto_derivation.md

| Section | Outcome | Where or why |
|---|---|---|
| 14. MQTT topic naming convention and auto-derivation | open | |
| Motivation | open | |
| Derivation mechanics | open | |
| Global topic naming convention | open | |
| Device-level topic naming convention | open | |
| Device-level topic naming convention > Input topics | open | |
| Device-level topic naming convention > Output topics | open | |
| Overriding a derived topic | open | |
| Minimal configuration pattern | open | |
