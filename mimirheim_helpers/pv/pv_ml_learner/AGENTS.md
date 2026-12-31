# pv_ml_learner — Agent Instructions

This tool is a helper package inside the mimirheim repository. It ships in the
single `mimirheim` wheel, alongside the solver and every other helper, and it
runs as its own daemon process communicating over MQTT.

---

## Source of truth

Read these before making any changes to this tool:

- [GLOSSARY.md](GLOSSARY.md) — the domain terms (weather history, forecast
  snapshot, weather model, PV actuals, training cycle, inference cycle). Code,
  comments, and docs use these names.
- [wiki/Helpers/PV-ML-Learner.md](../../../wiki/Helpers/PV-ML-Learner.md) —
  setup guide, scheduling, and the weather data: why training uses archived
  forecasts, the variable mapping, and the ingest window.
- `.scratch/pv-ml-learner-open-meteo/spec.md`, when present in your checkout
  — the full specification for using Open-Meteo, including HTTP mechanics. It
  lives in the local issue tracker (see `docs/agents/issue-tracker.md`) and is
  not committed; where it and the wiki disagree, the code and the wiki win.
- [wiki/Developer/Helper-API.md](../../../wiki/Developer/Helper-API.md) — MQTT contract for all mimirheim input topics.

The design decisions and their reasons are in [ADR-0006](../../docs/adr/0006-pv-forecast-learned-from-own-production.md).

---

## Dependencies

There is one `pyproject.toml`, at the repo root. This tool has no `pyproject.toml`
of its own and must not be given one: the build only reads the root file, so a
local one would be silently ignored.

Runtime dependencies belong in the root `pyproject.toml`, under this tool's extra:

```toml
[project.optional-dependencies]
pv-ml-learner = [
    "sqlalchemy>=2.1.8", "xgboost>=3.4.1", "scikit-learn>=1.9.1",
    "joblib>=1.6.0", "pandas>=3.1.1", "aiohttp>=3.14.5",
]
```

`aiohttp` is required because `open_meteo_fetcher.py` imports
`helper_common.open_meteo_http`, and `aiohttp` is not a core dependency.

Anything added there must also be added to the `helpers` meta-extra, which the
container build and full developer environments install.
Two further extras exist for the optional database drivers:
`pv-ml-learner-postgres` and `pv-ml-learner-mysql`.

`helper_common` is a deliberate shared dependency, not a violation of anything.
`__main__.py` builds on `MqttDaemon` rather than `HelperDaemon`, because
this daemon has two independent trigger topics (train and infer) instead of
one.

---

## Environment

There is one lockfile and one virtual environment, both at the repo root. Run
every command from there, not from this directory:

```bash
uv sync --all-extras                          # core plus every helper dependency
uv run pytest                                 # the whole suite, this package included
uv run pytest mimirheim_helpers/pv/pv_ml_learner/tests
uv run ruff check .                           # must be clean before a change is done
uv run python -m pv_ml_learner --config config.yaml
```

The module path is `pv_ml_learner`, not a dotted path under
`mimirheim_helpers`. The package is published at the top level by
`[tool.hatch.build.targets.wheel]` in the root `pyproject.toml`, and the
container's s6 service invokes it the same way.

---

## Module boundaries

- `config.py` — Pydantic schema only. No imports from any other pv_ml_learner module.
- `storage.py` — SQLAlchemy Core schema and repository functions. No MQTT, no HTTP.
- `open_meteo_fetcher.py` — Open-Meteo weather history and forecast snapshots only. No HA, no MQTT.
- `ha_actuals.py` — Home Assistant database reader. Read-only. No MQTT.
- `dataset_builder.py` — Joins storage data into training rows. No I/O.
- `features.py` — Builds feature matrices from training rows and ForecastRow objects. No I/O.
- `solar_position.py` — Sun elevation and azimuth for a site and instant. Pure computation, no imports from other pv_ml_learner modules.
- `trainer.py` — XGBoost training. Reads from storage, writes model file. No MQTT.
- `predictor.py` — Loads model, produces forecast steps. No MQTT.
- `publisher.py` — Publishes forecast via MQTT. No training, no DB writes.
- `__main__.py` — Daemon: schedules, MQTT loop, orchestrates all modules.

---

## Run statistics

With `stats_topic` set, every training run is reported on `{stats_topic}/train` and every triggered prediction on `{stats_topic}/infer`, retained. A training run that starts by itself, because a model is missing when the daemon connects, is reported too. The prediction at the end of a training run is part of that run and has no report of its own. A training run is reported with `success: false` if new data could not be read, if at least one array got no new model, or if its prediction failed. A prediction is reported with `success: false` without a weather forecast, or if an array that has a model got no forecast. Start every run through `_run_and_report`. The daemon publishes nothing on `stats_topic` itself and clears it on each connect. The reasons are in [ADR-0001](../../docs/adr/0001-helpers-report-every-run.md). The unique IDs of the sensors in Home Assistant must not change, because their history depends on them.

---

## Code standards

All rules from the root `AGENTS.md` apply here:
- All public functions and methods must have complete type annotations.
- All Pydantic models use `ConfigDict(extra="forbid")`.
- Never use bare `except:` or `except Exception:` without re-raising or logging.
- No emoticons anywhere.
- Google-style docstrings on all public classes and functions.
- Module-level docstrings on every module.

---

## Testing discipline

Write the test first, confirm it fails, implement, confirm it passes. Keep the
suite green before moving on to further changes. Run the commands listed under
"Environment" from the repo root.
