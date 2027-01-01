# Mimirheim: agent instructions

Mimirheim plans the energy use of a house: it reads prices, forecasts and device states over MQTT, solves a mixed-integer linear program (MIP), and publishes a schedule. This file holds commands, a map, and the rules that no check enforces. [ADR-0001](docs/adr/0001-agent-first-reset.md) takes precedence over it.

## What decides

- **The check command** decides whether a change is acceptable.
- **Specs** in `<package>/docs/specs/` hold binding rules with IDs. A spec that is merged to `main` wins over the code. If one looks wrong, stop and ask. To change a rule, change its spec and the test marked with its ID, and break the rule in the code once to see that test fail. To write a new spec, read `docs/adr/0003-rule-ids-and-specs.md`.
- **README.md** describes external behaviour: configuration, topics, output and strategies. **ADRs** hold reasons and known limitations: `docs/adr/` for the whole repository, `<package>/docs/adr/` per package. In code, "ADR 0004" without a package means `mimirheim/docs/adr/`.
- Where prose and code conflict and no spec covers it, ask the maintainer which is right.

Before you change behaviour, read the README section, the spec and the ADRs on that subject. If the request deviates from them, name the conflict and wait for confirmation.

## Commands

```bash
uv sync --all-extras                      # set up, and again after dependencies change
uv run python scripts/check.py core       # after every edit
uv run python scripts/check.py            # full tier, before every commit; the same as CI
uv run pytest path/to/tests               # one part of the tests
uv run pytest tests/generated --seeds 1000:2000    # more random households, after a change to the solver model
uv run pytest tests/scenarios/ --update-golden     # see "Tests"
uv run python scripts/contract_snapshot.py         # after an intended contract change; fix the code if it was not intended
uv run python scripts/type_check.py --prune        # after fixing a listed type error
uv run python -m mimirheim --config config.yaml    # run the application
```

- Prefix every Python command with `uv run`. Change dependencies with `uv add`; `uv.lock` is never edited by hand.
- The full output of a failed step is in `.check-logs/`. The core tier leaves out the helpers, the integration tests and the generated households, so after editing a helper also run `uv run pytest` on its `tests` directory.

## Where to look

The docstring at the top of each module says what it does and what it leaves out.

| Path | Content |
|---|---|
| `mimirheim/__main__.py` | Entry point and solve loop |
| `mimirheim/config/` | `schema.py`: all configuration models. `formspec.py`: labels for the config editor. `example.yaml` |
| `mimirheim/core/` | `model_builder.py`: `build_and_solve` and the power balance. `objective.py`: strategies. `bundle.py`: inputs and result of a solve. `readiness.py`, `forecast.py`, `device_inputs.py`: from messages to a bundle. `solver_backend.py`: HiGHS. `control_arbitration.py`, `post_process.py`: after the solve. `recovery.py`, `start_plan.py`, `battery_care.py`: special policies |
| `mimirheim/devices/` | One module per device type. Start at `contract.py` (what each device implements) and `registry.py` (all types). Shared physics: `storage.py`, `derating.py`, `efficiency.py`, `minimum_run.py`, `baseline.py` |
| `mimirheim/io/` | MQTT client, parser, publisher, Home Assistant discovery, config service |
| `mimirheim_shared/` | Config service protocol and helpers for all daemons |
| `mimirheim_helpers/` | Separate daemons for prices, PV, base load, reports, scheduling and the config editor. If the directory of a helper has an `AGENTS.md`, read it before you edit the helper |
| `tests/` | `unit/`, `scenarios/` (goldens), `validator/` (independent rules for a schedule), `generated/` (random households), `integration/` (MQTT broker in the process), `benchmarks/` (in neither tier). Layers: `docs/adr/0004-test-layers.md` |
| `scripts/` | The check command and its steps. `docs/contract/`: the recorded public contract |
| `docs/agents/` | Ticket workflow, triage labels and domain documentation |
| Git tags `plans-archive`, `implementation-details-archive` | Retired documents that some ADRs name as their source. Find a plan with `git ls-tree -r --name-only plans-archive plans`, and read it with `git show plans-archive:plans/done/<file>` |

## Working with the maintainer

- **Be critical.** If a request is vague, contradictory or likely to cause a regression, say so and why before you start. If several approaches differ in their consequences, present them.
- **Ask before you assume** scope, names or expected behaviour. Ask one question at a time, the most important one first.
- **Stay in scope.** Mention other improvements after the work is done, as a separate suggestion.
- **Leave merging and `main` to the maintainer.** Merge a pull request or push to `main` only when asked.
- **Sign off every commit** with `git commit -s`, never with `--no-verify`. Run `scripts/install_hooks.sh` once per clone, and repair commits with `git rebase --signoff`.
- **Ask before you relax a check:** a new entry in `scripts/type_baseline.txt`, a `# type: ignore`, or an exception in `scripts/import_boundaries.py`. If code with a listed type error only moved, edit its entry. Fix a lint finding instead of adding `# noqa`.
- **Start the pull request with what the maintainer must judge:** changed specs, goldens, validator rules, and the public contract (topics, payloads, configuration), each with the reason.

## Architecture

- The result of `build_and_solve()` depends only on its arguments. It writes no files, uses no MQTT and leaves its inputs unchanged. It may log, and may read the clock only for the time budget of the solver.
- `ModelContext` carries neither the `SolveBundle` nor the configuration. Pass those on explicitly, so that the data flow stays visible.
- `build_and_solve()` assembles the power balance. A device uses only its own variables.
- Confidence values come from outside, in the `SolveBundle`.
- Reasons: ADR 0014 and ADR 0015. Keep to the modules in the map, or say why a new one is needed.

## Code

- Every Pydantic model has `model_config = ConfigDict(extra="forbid")`.
- Annotate every public function completely. The type check covers `mimirheim/` and `mimirheim_shared/`, not the helpers, and solver expressions are `Any`, so it does not verify the solver model.
- Catch the most specific exception. `except Exception:` must re-raise or log the full traceback, so that faults reach the solve loop.
- Public classes and functions have Google-style docstrings. A module docstring gives the purpose, the place in the hierarchy, and what the module does not do.
- Document a configuration field in its `Field(description=...)`, and a topic in `mimirheim_helpers/common/helper_common/topics.py`. The reference pages of the wiki (`Topics-Mimirheim`, `Config-*`) are generated from those, so do not edit them.

### Comment every non-trivial constraint and variable

The reader is a Python developer who knows energy (kW and kWh, state of charge, losses) but has never worked with a MIP. Explain terms such as decision variable, Big-M or incumbent in plain words beside the notation. State for each variable and constraint the physical quantity with its unit, and in one or two lines why the bound or constraint exists. An explanation of more than about three lines goes into the ADR on the subject, with a pointer:

```python
# charge_seg[t, i]: power in kW into the battery during step t through efficiency
# segment i. The segment limits together are the maximum charge power, so there is
# no separate limit. See ADR 0005, "Efficiency segments".
```

## Tests

- **Write the test first** and see it fail. Before a substantial change (constraints, objective, topics, configuration, solve loop), run the full check. If it already fails, stop and report. Fix a regression before you write more code.
- **Every substantial change has new tests** in the matching layer: device constraints in `tests/unit/test_<device>_constraints.py`, configuration fields in `test_config_schema.py`, topics in `test_mqtt_publisher.py`, solve behaviour in a golden scenario. Test the sad paths too: invalid input is rejected, and after an infeasible solve, stale input or a lost connection the last schedule stays and the process goes on. Integration tests come last, in `tests/integration/`.
- **Goldens change only after an intended change in behaviour.** Know why the outcome changed before you use `--update-golden`, and work out from the inputs that the new values are right. A solver upgrade or a reordered schedule should not need it. Steps for a new scenario: `tests/scenarios/test_scenarios.py`. What a golden cannot detect: `tests/golden.py`.

## Tickets

Work is tracked in `.scratch/<feature>/issues/NN-slug.md`, which is not in git. `docs/agents/issue-tracker.md` has the conventions. Take the lowest ticket that is open, unclaimed and not blocked. Set `Status: claimed` and read it in full before you write code. When done, write the outcome under `## Answer`, set `Status: resolved`, and add a pointer to "Decisions so far" in the `map.md` of the feature. Finish one ticket before you open the next.

## Writing

Documentation, comments and commit messages use complete, short sentences in the active voice, without filler, rhetorical questions, emoji or needless hedging.
