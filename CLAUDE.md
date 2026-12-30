# Mimirheim — Agent Instructions

This file governs how an AI coding agent should behave when working on the mimirheim codebase. Read it in full before making any changes.

---

## Source of truth

**[ADR-0001](docs/adr/0001-agent-first-reset.md)** is accepted and takes precedence over this file. Automated checks are the primary authority on correctness, and it is being adopted in steps. No spec is ratified yet, so when prose and code conflict, ask the maintainer which is right. Do not merge pull requests or push to `main` unless the maintainer asks for it.

**README.md** is the authoritative specification for external behaviour: MQTT topics, configuration schema, output format, and strategy semantics. **IMPLEMENTATION_DETAILS.md** is the authoritative specification for internal architecture: class design, data flow, concurrency model, testing approach, and all implementation decisions. It is a table of contents: each numbered section is a one-line summary linking to the full prose under `IMPLEMENTATION_DETAILS/NN_slug.md`.

Before writing or modifying any code, read the relevant sections of both documents. If a user request conflicts with or deviates from the documented design, flag the conflict explicitly and ask the user to confirm the direction before proceeding. Do not silently implement something that contradicts a documented decision.

The `wiki/` directory contains user-facing and developer documentation derived from the above sources. These pages are supplementary — the primary sources above remain authoritative.

| Wiki page | Purpose |
|---|---|
| [wiki/Quick-Start.md](wiki/Quick-Start.md) | New user setup guide (PV + battery scenario) |
| [wiki/Configuration.md](wiki/Configuration.md) | Narrative guide for `config.yaml` |
| [wiki/Developer/Helper-API.md](wiki/Developer/Helper-API.md) | MQTT contract for writing custom helpers |
| [wiki/Developer/Architecture.md](wiki/Developer/Architecture.md) | Internal architecture summary |
| [wiki/Reference/MQTT-Topics.md](wiki/Reference/MQTT-Topics.md) | Complete MQTT topic reference |
| `wiki/Reference/Config-*.md` | Auto-generated field reference (run `python3 scripts/extract_config_docs.py` to regenerate) |
| `wiki/Helpers/*.md` | Per-helper setup and configuration guides |

---

## Implementation tracking

ADRs that name a plan as their source refer to retired documents. `docs/preservation-ledger.md` records where their content went and names the git tag that keeps them.

Implementation work is tracked as tickets per `docs/agents/issue-tracker.md`: one file per ticket at `.scratch/<feature-slug>/issues/NN-slug.md`, numbering restarting at `01` per feature. A feature's tickets are normally produced by a grilling session.

Before starting any implementation work:

1. Find the feature's ticket directory under `.scratch/`.
2. Scan `.scratch/<feature-slug>/issues/` for the frontier: tickets that are open, unblocked (every `Blocked by:` entry resolved), and unclaimed. Lowest number wins.
3. Set `Status: claimed` on that ticket before starting work.
4. Read the ticket in full before writing any code.
5. When finished, resolve it: append the outcome under `## Answer`, set `Status: resolved`, and append a context pointer to the feature's `map.md` Decisions-so-far.

Do not read ahead into later tickets during implementation. Do not begin a new ticket until the current one is resolved.

---

## Behaviour rules

### Be critical

Do not accept instructions uncritically. If a request is vague, contradictory, likely to introduce a regression, or inconsistent with the documented architecture, say so clearly and explain why before asking how to proceed.

If a user asks for something that could be done in multiple ways with meaningfully different trade-offs, present the options and their consequences rather than picking one silently.

### Ask before assuming

If any aspect of a request is unclear — scope, device type, configuration field name, expected behaviour, test coverage expectations — ask a focused question before writing code. A short clarifying exchange is cheaper than a large wrong implementation.

Do not ask multiple questions at once. Identify the single most important ambiguity and ask about that first.

### Sign off every commit

Every commit needs a DCO sign-off. Always commit with `git commit -s`, and use `git rebase --signoff` to repair commits that lack one. Run `scripts/install_hooks.sh` once per clone: it installs a hook that rejects unsigned commits. Do not bypass it with `--no-verify`. GitHub checks the sign-off again on every pull request.

### No surprises in scope

Do not add features, refactors, or "improvements" that were not requested. If you notice something worth improving while working on a task, mention it as a separate suggestion after completing the requested work. Do not bundle unsolicited changes into a pull request.

---

## Code standards

### Type annotations

All public functions and methods must have complete type annotations on parameters and return values. This is non-negotiable: Pydantic validates by annotation, and all device classes share one method contract (IMPLEMENTATION_DETAILS §8) that only their signatures document.

### Pydantic models

Every Pydantic model must include:

```python
model_config = ConfigDict(extra="forbid")
```

This is a hard project rule documented in IMPLEMENTATION_DETAILS §1. An unguarded model silently discards unknown fields, which defeats the purpose of schema validation at system boundaries.

### Exception handling

Never use a bare `except:` or `except Exception:` without immediately re-raising or logging with full traceback. Catch the most specific exception type possible. The fault resilience design (IMPLEMENTATION_DETAILS §12) depends on exceptions surfacing cleanly to the solve loop, not being swallowed inside helper functions.

### No emoticons

Do not use emoticons, emoji, or decorative symbols anywhere in code, comments, docstrings, commit messages, or documentation.

---

## Comments and documentation

### Assume limited MIP knowledge

The intended reader of code comments is a competent Python developer who has not worked with mixed-integer linear programming before. Do not assume familiarity with terms like "decision variable", "constraint matrix", "Big-M", "feasible region", or "incumbent". When these concepts appear, explain them in plain language alongside the formal notation.

### Energy and power jargon is appropriate

Conversely, assume the reader understands basic energy concepts: kW vs kWh, state of charge, grid import and export, efficiency losses, the difference between power and energy. Use these terms without explanation.

### Comment every non-trivial constraint and variable

For every MIP variable declared and every constraint added, the inline comment must
state:

1. What physical quantity the variable represents and its units
2. A terse (1-2 line) statement of why the bound or constraint exists

If explaining why the constraint exists — including edge cases and what would go wrong
if it were removed — needs more than about three lines, do not write that explanation
inline. Add it as a subsection in the relevant `IMPLEMENTATION_DETAILS/NN_slug.md` file
instead, and end the inline comment with a pointer, e.g. `See IMPLEMENTATION_DETAILS.md
§8, subsection "Anti-roundtrip direction binary".` If the full explanation already fits
in about three lines, keep it fully inline; there is nothing to gain from promoting
something already short.

This keeps the code readable without repeating design rationale at every call site,
while guaranteeing the rationale is documented exactly once, in the project's
authoritative internal-architecture reference, not lost.

Example of the required comment depth:

```python
# charge_seg[t, i]: power delivered to the battery in kilowatts during time step t
# via efficiency segment i. Upper bound is segment.power_max_kw; there is no
# separate max_charge_kw field, the segment bounds define it implicitly. See
# IMPLEMENTATION_DETAILS.md §8, subsection "Piecewise efficiency (battery and EV)".
charge_seg[t, i] = ctx.solver.add_var(lb=0.0, ub=segment.power_max_kw)
```

### Docstring format

Use Google-style docstrings on all public classes and functions. This format is supported by most Python documentation generators (pdoc, mkdocs-material with mkdocstrings, Sphinx with napoleon).

```python
def build_and_solve(bundle: SolveBundle, config: MimirheimConfig) -> SolveResult:
    """Build and solve the MILP optimisation model for the current time horizon.

    This is the central function of mimirheim. It takes a snapshot of all current
    inputs (prices, forecasts, device states) and the static system configuration,
    constructs a linear programme, solves it, and returns the optimal schedule.

    The function does not read from MQTT, write files, or change its inputs.
    Callers are responsible for obtaining the inputs and acting on the result.
    Logging is allowed here, but must never affect the result.

    Args:
        bundle: Validated snapshot of all runtime inputs for this solve cycle.
            Assembled from the latest retained MQTT values by the IO layer.
        config: Validated static system configuration loaded at startup.

    Returns:
        SolveResult containing the full schedule and solve metadata. If the
        solver finds no feasible solution, solve_status is "infeasible" and
        the schedule list is empty.

    Raises:
        ValueError: If bundle and config are internally inconsistent (e.g. a
            device named in bundle.battery_inputs has no matching entry in
            config.batteries).
    """
```

### Module-level docstrings

Every module must have a module-level docstring that explains its purpose, its place in the module hierarchy, and what it does not do (to prevent scope creep).

---

## Development environment

All commands must be run inside the managed virtual environment. The project uses `uv` for dependency management. If the `.venv` directory does not exist, run `uv sync` first to create it and install all dependencies from the committed lockfile.

The project targets **Python 3.14**, pinned in `.python-version` and matched by the
container base image. `uv` reads that file, so `uv sync` selects the right interpreter
on its own and downloads it if the machine does not have it. To be explicit:

```bash
uv sync --python 3.14 --all-extras   # first-time setup: installs core + all helper dependencies
uv sync --all-extras                  # subsequent syncs reuse the pinned interpreter
uv run python scripts/check.py core   # core tier: run after every edit
uv run python scripts/check.py        # full tier: run before every commit
uv run pytest path/to/tests           # run one part of the tests
uv run python -m mimirheim --config config.yaml   # run the application
```

`scripts/check.py` decides whether a change is acceptable. It runs lint, import boundaries, type checks and tests, and prints one line per step plus a short report for each failure. The full output of a failed step is in `.check-logs/`. CI and the release build run the full tier. The core tier leaves out the tests of `mimirheim_helpers/`, the integration tests and the generated households, so after editing a helper also run `uv run pytest` on its `tests` directory. The full tier runs the integration tests in `tests/integration/`, so put new ones there. It also solves random households from `tests/generated/`; after a change to the solver model, run more of them with `uv run pytest tests/generated --seeds 1000:2000`. Benchmarks are not part of either tier.

Import boundaries and their known exceptions are listed in `scripts/import_boundaries.py`. Do not add an exception without asking the maintainer.

`scripts/type_check.py` runs mypy over `mimirheim/` and `mimirheim_shared/`. Type errors that already existed are listed in `scripts/type_baseline.txt`; every other error fails, including a function without annotations. Fix a new error. Do not add it to the list or hide it with `# type: ignore` without asking the maintainer. An error counts as new when its source line, its function name or its file changes; fix it then, or, if the code only moved, edit its existing entry. After fixing a listed error, run `uv run python scripts/type_check.py --prune`. Solver expressions are typed `Any`, so this does not verify the solver model.

The enabled ruff rule set is deliberately narrow (`F`, `E9`, `B`; see
`[tool.ruff.lint]` in `pyproject.toml`). It targets defects, not formatting:
undefined names, unused imports, dead locals, mutable default arguments,
`zip()` without `strict`, and `except` clauses that discard the original error.
The project does not run a formatter, so style rules are out of scope. Do not
silence a finding with `# noqa` when the underlying problem can be fixed
instead.

Never invoke `python`, `pytest`, or `pip` directly — always prefix with `uv run` to ensure the correct interpreter and installed packages are used. Do not modify `uv.lock` by hand; it is updated automatically by `uv add` and `uv sync`.

To install only the core solver without any helper dependencies:

```bash
pip install mimirheim
```

To install the core solver with specific helpers:

```bash
pip install "mimirheim[nordpool,pv-fetcher,reporter]"
pip install "mimirheim[helpers]"   # all helpers at once
```

---

## Testing discipline

### Preferred methodology: test-driven development

Write the test before writing the implementation. For unit-testable components — Pydantic models, device constraint logic, MQTT publisher behaviour, readiness state — this is strictly enforced: the test must exist and fail before any implementation code is written. A failing test is an unambiguous specification; the agent's work is complete when the test passes and nothing more.

`uv run python scripts/check.py core` produces a binary signal. Use it after every implementation step, not just at the end.

**Golden file scenarios are an exception.** The solver output cannot be known before the solver exists. For these, use a fixture-first variant of TDD:

1. Write `input.json` and `config.yaml` for the scenario, defining the inputs and their structure.
2. Write the test that loads them and asserts against `golden.json` — this will fail because `golden.json` does not yet exist.
3. Once the solver implementation passes all unit tests, run `pytest --update-golden` to generate `golden.json` from the first passing solve.
4. Review the generated values for correctness, then commit. From that point forward the golden file is locked.

**Integration tests are written last.** They require enough of the stack to be in place to be meaningful. Write integration tests after the unit-tested components are complete.

### Run tests before writing substantial code

Before starting any substantial implementation or modification, run the full check and confirm the baseline. "Substantial" means any change that affects solver constraints, objective terms, MQTT topic handling, Pydantic model fields, or the solve loop.

```bash
uv run python scripts/check.py
```

If tests are already failing before your change, stop and report this to the user before proceeding.

### Fix regressions before continuing

If your change causes a previously passing test to fail, fix the regression before writing more code. Do not defer regression fixes.

### New tests for every substantial change

Every substantial change must be accompanied by new unit tests that cover the changed behaviour. New tests belong in the appropriate layer:

- New device constraint logic → `tests/unit/test_<device>_constraints.py`
- New config field → `tests/unit/test_config_schema.py` (happy path + validation rejection)
- New MQTT topic → `tests/unit/test_mqtt_publisher.py`
- New solve scenario → `tests/scenarios/<scenario_name>/` golden file set

### Golden file discipline

Golden files (`tests/scenarios/*/golden.json`) are committed to the repository and represent the expected solver output for a specific input. They must only be updated deliberately:

```bash
pytest --update-golden
```

Never run `--update-golden` to fix a failing test without first confirming that the output change is correct and intentional. A golden file diff in a pull request is a material change to solver behaviour and must be reviewed as such. Always include a comment in the pull request explaining what changed in the output and why it is correct.

### Test the sad paths

For every Pydantic input model, write at least one test that confirms `model_validate` raises on invalid input. For every fault resilience path (infeasible solve, stale input, MQTT disconnect), write a test that confirms the correct behaviour: retained schedule unchanged, status topic updated, process continues.

---

## Project structure

The following structure is canonical. Do not create modules outside this layout without a documented reason.

```
mimirheim/
  config/
    schema.py           # MimirheimConfig and all *Config Pydantic models
    formspec.py         # Labels, help text and tiers for the config editor
    example.yaml        # Annotated example configuration
  core/
    bundle.py           # SolveBundle, SolveResult, per-device input models
    context.py          # ModelContext
    solver_backend.py   # SolverBackend Protocol and CBC implementation
    objective.py        # ObjectiveBuilder
    model_builder.py    # build_and_solve(), power balance assembly, debug_dump()
    building_thermal.py # Indoor temperature constraints shared by the heat pumps
    battery_care.py     # Periodic full-charge policy (soc_ratchet)
    confidence.py       # Helpers that consume per-step confidence values
    forecast.py         # Horizon computation, resampling, price merge
    readiness.py        # ReadinessState: input presence and forecast coverage
    post_process.py     # Minimum dispatch gain check on a solved schedule
    control_arbitration.py  # Selects the closed-loop enforcer per step
  devices/
    battery.py
    pv.py
    ev.py
    grid.py
    deferrable_load.py
    static_load.py
    hybrid_inverter.py
    thermal_boiler.py
    space_heating.py
    combi_heat_pump.py
    derating.py         # Power derating line shared by devices and arbitration
  io/
    mqtt_client.py      # paho wrapper, loop_start, on_message dispatch
    mqtt_publisher.py   # Publishes SolveResult to all output topics
    input_parser.py     # Parses raw MQTT payloads into validated input models
    ha_discovery.py     # Home Assistant MQTT discovery payload
    config_service.py   # Serves and accepts config over MQTT
    awaiting_configuration.py  # Runs the config service when the config is invalid
  docs/adr/             # Decisions about the solver, devices, objective and topics
  GLOSSARY.md
  __main__.py           # Entry point: config load, solve loop, signal handling
mimirheim_shared/       # Config service protocol and helpers shared by all daemons
mimirheim_helpers/      # Separate daemons: prices, pv, baseload, reporter, scheduler, config_editor
tests/
  unit/            # one module per unit under test; see the directory listing
  scenarios/       # one directory per golden-file scenario
  validator/       # independent rules for a solved schedule; shares no code with the solver
  generated/       # random households that are valid by construction, and known faults
  benchmarks/      # pytest-benchmark performance scenarios
  integration/     # use an in-process MQTT broker; run with -m integration
  conftest.py
scripts/
  check.py              # the check command
  import_boundaries.py  # import rules and their known exceptions
  type_check.py         # mypy, compared with the recorded errors
  type_baseline.txt     # type errors that existed before type checking
  tests/                # tests of the scripts above
docs/
  adr/                  # system-wide decisions
  agents/               # issue tracker and domain documentation instructions
pyproject.toml
README.md
IMPLEMENTATION_DETAILS.md
AGENTS.md
.scratch/         # active implementation tracking, see docs/agents/issue-tracker.md
  <feature-slug>/
    spec.md
    map.md
    issues/
      NN-slug.md
```

Device modules must not import from `mimirheim/io/`. Config models must not import from `mimirheim/core/` or `mimirheim/io/`. See IMPLEMENTATION_DETAILS §6 and §7 for the full boundary rules, and §8 for the device method contract.

---

## Boundary and architecture rules

These rules are documented in IMPLEMENTATION_DETAILS and must not be violated without an explicit design change:

- The result of `build_and_solve()` depends only on its arguments. Do not write files, make MQTT calls, or change the inputs inside it. Logging is allowed, but must never affect the result. The clock may only be read for the solver's time budget. `debug_dump()` is called by the solve loop after `build_and_solve()` returns, not inside it.
- Device classes never import from `mimirheim/io/`. Runtime inputs are passed in as arguments; devices never fetch their own data.
- All Pydantic models use `extra="forbid"`.
- Confidence values are supplied externally in `SolveBundle`. mimirheim does not compute or decay confidence internally.
- `ModelContext` does not carry `SolveBundle` or `MimirheimConfig`. These are passed explicitly at each call site.
- There is exactly one `Grid` device instance per solve. It is not in a named map in config.
- The power balance constraint is assembled in `build_and_solve()`, not inside any device.

---

## Writing style

Use a professional, precise writing style in all documentation, comments, commit messages, and docstrings. Write in complete sentences. Avoid colloquialisms, filler phrases ("simply", "just", "obviously"), and rhetorical questions.

Prefer active voice. Prefer short paragraphs. If a concept requires more than three sentences to introduce, consider whether it belongs in IMPLEMENTATION_DETAILS rather than an inline comment.

Do not add hedging language ("might", "could possibly", "in some cases") unless there is genuine uncertainty that the reader needs to know about.
