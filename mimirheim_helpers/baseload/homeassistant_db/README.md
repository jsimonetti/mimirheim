# homeassistant_db — Base load forecast from the Home Assistant recorder database

**homeassistant_db** is a standalone daemon that derives a base load forecast by querying the Home Assistant recorder database directly (without using the REST API) and publishes it to the mimirheim static load forecast topic.

It supports any database backend that HA supports — SQLite (the default), PostgreSQL, and MariaDB — via a standard [SQLAlchemy](https://www.sqlalchemy.org/) connection URL. No HA API token is required; only read access to the database is needed.

Use this tool instead of `mimirheim_helpers/baseload/homeassistant/` when:

- The HA REST API is unavailable or you prefer not to generate a Long-Lived Access Token.
- The HA instance and this tool run on the same host (or share a network-accessible database).
- You use PostgreSQL or MariaDB as the HA recorder backend and want direct database access.

---

## Contents

1. [Purpose](#1-purpose)
2. [How it works](#2-how-it-works)
3. [Configuration](#3-configuration)
4. [Output format](#4-output-format)
5. [Running](#5-running)
6. [Fault tolerance](#6-fault-tolerance)
7. [Scheduling](#7-scheduling)
8. [Database prerequisites](#8-database-prerequisites)

---

## 1. Purpose

mimirheim requires a per-step base load forecast for each configured `static_loads` entry before each solve. The base load is the household's uncontrollable power consumption that mimirheim must account for but cannot influence — fridge, lighting, standby, cooking, etc.

This tool generates that forecast by reading the HA recorder's long-term statistics tables directly. It computes a "typical" load profile by averaging the same time-of-day readings across several recent days, then publishes the result in the mimirheim timestamped-steps format.

---

## 2. How it works

### Trigger model

The tool subscribes to a single MQTT trigger topic and acts on every message. It queries the database on demand — it does not poll continuously. Because base load patterns are stable on daily timescales, triggering once per day (e.g. at midnight) is usually sufficient to keep the forecast current.

### Sensor type detection

Each configured entity is classified as a **power sensor** or an **energy sensor** by looking at its unit of measurement in `statistics_meta.unit_of_measurement`:

| Unit | Sensor type | HA column | Conversion |
|------|------------|-----------|------------|
| `mW`, `W`, `kW`, `MW`, `GW` | power | `mean` | multiply by power-unit multiplier |
| `Wh`, `kWh`, `MWh` | energy | `sum` delta | multiply by energy-unit multiplier |

**Power sensors** use the `mean` column — the HA recorder writes the average value over the hour. A reading of 500 W becomes 0.5 kWh/h.

**Energy sensors** use the `sum` column — the HA recorder writes the cumulative count of energy absorbed. The per-hour energy is the consecutive difference between adjacent rows. To ensure the first bucket in the lookback window can be computed, one extra row before the window start is fetched. Negative deltas (which can only result from recorder data corruption, since HA normalises counter resets internally) are discarded.

When a `unit` override is set in the entity config (see below), that value takes precedence over the database unit for type detection.

An entity whose unit is not in either table raises an error that names the unsupported unit.

An entity that is absent from `statistics_meta` is skipped and logged at WARNING level. This usually means the entity ID is misspelled, the sensor was renamed, or the sensor has no `state_class` and therefore no long-term statistics. A skipped entity contributes nothing to the formula, so a missing battery or export term can distort the profile or drive hours negative.

### Outlier detection

After extracting values, each entity's readings are passed through a **P99-based outlier filter** before being averaged:

1. All extracted values for the entity are collected across the full lookback window.
2. If the entity has **fewer than 24 valid samples**, detection is skipped and all values are passed through unchanged. A warning is logged. With fewer than one full day of data the statistical threshold would be unreliable.
3. The **99th percentile (P99)** is computed. P99 is used rather than P95 because sensors with infrequent high-consumption cycles (e.g. a washing machine idle at 0.5 Wh/h, active at 1 kWh/h) can have P95 fall deep in the idle range, causing legitimate wash cycle readings to be flagged as outliers. P99 is still robust against genuinely corrupt values: with 1344 hourly readings (56 days), two corrupt values represent just 0.15% of the data and do not influence P99.
    4. **Zero-inflation guard**: if P99 == 0.0 — device idle ≥99% of the time — the P99 of only the non-zero values is used instead. This prevents a threshold of 0 from flagging all non-zero readings as outliers.
    5. `threshold = P99_effective × outlier_factor` (default `outlier_factor` is **10.0**). At this factor, a Marstek battery with P99 ≈ 2 kWh/h gives threshold = 20 kWh/h, catching the 250 kWh/h and 119 kWh/h corrupt readings with an order-of-magnitude margin.
6. Any reading exceeding the threshold is **dropped** (not clamped). Dropping makes the decision explicit; clamping would silently corrupt the hour-of-day average.
7. Every dropped reading is logged at WARNING level with entity ID, timestamp, actual value, and threshold.

### Forecasting method

After outlier filtering, all readings are in kWh/h regardless of the original sensor type. The tool computes a **same-hour-of-day average over recent days** as the base load forecast:

1. Merge all entities into one net series per timestamp: `net(t) = sum(sum_entities at t) − sum(subtract_entities at t)`. An entity with no reading at `t` contributes zero at `t`. Timestamps at which no `sum_entities` entry has a reading are skipped, so a subtract entity never produces a purely negative hour on its own.
2. Group the net series by hour-of-day (0–23) and compute the weighted mean kWh/h at each hour across the lookback window. When `lookback_decay > 1.0`, more recent days contribute more weight.
3. Clamp each hourly mean to zero: `net_kw[h] = max(0, mean(net(t) for t at hour h))`.
4. Tile the 24-hour profile to fill the full `horizon_hours` window starting from the current wall-clock hour.

Merging before averaging is what makes a sensor handover work. When a sensor is renamed or replaced, list both the old and the new entity in `sum_entities`: the old one carries the early part of the lookback window, the new one the recent part, and together they read as one continuous series. Averaging each entity on its own over the days it has data and then summing would count both at full strength even though they never overlapped.

This is a simple but robust approach. It produces reasonable forecasts without requiring machine learning and degrades gracefully when some historical data is missing.

### Database access

The tool opens a read-only connection via SQLAlchemy and executes `SELECT` queries only. It queries two tables:

- `statistics_meta` — maps entity IDs to integer primary keys and stores `unit_of_measurement`.
- `statistics` — one row per entity per hour, with a Unix timestamp (`start_ts`), a `mean` column (power sensors), and a `sum` column (energy sensors).

Both tables are present in all HA recorder backends (SQLite, PostgreSQL, MariaDB) from HA 2023.3 onwards. The SQL used is standard and runs without modification across all three backends.

---

## 3. Configuration

```yaml
mqtt:
  host: localhost
  port: 1883
  client_id: ha-baseload-db
  # username: user
  # password: secret

trigger_topic: mimir/input/tools/baseload/trigger
output_topic: mimir/input/base    # must match static_loads.*.topic_forecast in mimirheim config

homeassistant:
  # SQLAlchemy connection URL for the HA recorder database.
  # See "Database URL formats" below for examples.
  db_url: sqlite:////config/home-assistant_v2.db

  sum_entities:                           # entities whose readings are summed
    - entity_id: sensor.energy_consumption_tarif_1   # kWh entity — auto-detected
    - entity_id: sensor.energy_consumption_tarif_2
    - entity_id: sensor.keuken_vaatwasser_energy
  subtract_entities:                      # entities subtracted from the sum
    - entity_id: sensor.marstek_total_discharging_energy
      outlier_factor: 5.0               # tighter threshold for a 2.5 kW inverter
  lookback_days: 56                       # number of days of history to average over
  horizon_hours: 48                       # how many hours of forecast to publish

signal_mimir: false
mimir_trigger_topic: mimir/input/trigger   # required only when signal_mimir: true
```

Each entry in `sum_entities` and `subtract_entities` requires only `entity_id`. The tool auto-detects the unit from `statistics_meta.unit_of_measurement`. Two optional fields are available per entity:

```yaml
sum_entities:
  - entity_id: sensor.power_phase_l1_w
    unit: W                    # override the detected unit (use when DB unit is wrong)
    outlier_factor: 5.0        # tighten the P99 threshold (default 10.0)
```

### Database URL formats

The `db_url` field is a standard SQLAlchemy connection URL.

| Backend | URL format | Notes |
|---------|-----------|-------|
| SQLite | `sqlite:////absolute/path/to/home-assistant_v2.db` | Four slashes: three for the URL scheme, one to start the absolute path. The typical path inside HA OS is `/config/home-assistant_v2.db` |
| PostgreSQL | `postgresql+psycopg2://user:pass@host/dbname` | Requires `psycopg2-binary`. Install with `uv pip install "mimirheim[baseload-ha-db-postgres]"` |
| MariaDB / MySQL | `mysql+pymysql://user:pass@host/dbname` | Requires `pymysql`. Install with `uv pip install "mimirheim[baseload-ha-db-mysql]"` |

SQLite is the HA default and requires no extra driver.

### Field reference

| Field | Type | Description |
|-------|------|-------------|
| `mqtt.host` | string | MQTT broker hostname or IP address |
| `mqtt.port` | integer | MQTT broker port. Default: `1883` |
| `mqtt.client_id` | string | MQTT client identifier. Must be unique on the broker |
| `mqtt.username` | string | Optional broker username |
| `mqtt.password` | string | Optional broker password |
| `trigger_topic` | string | MQTT topic that triggers a fetch-and-publish cycle |
| `output_topic` | string | MQTT topic to publish the base load forecast to (retained). Must match the corresponding `static_loads.*.topic_forecast` in mimirheim config |
| `homeassistant.db_url` | string | SQLAlchemy database URL. See table above for format by backend |
| `homeassistant.sum_entities` | list of entity objects | Entities whose hourly kWh/h values are summed to form the gross load. At least one entity is required |
| `homeassistant.subtract_entities` | list of entity objects | Entities whose hourly kWh/h values are subtracted from the sum. Use this to remove steered loads (battery, PV, deferred loads) that mimirheim already schedules. May be empty |
| `entity.entity_id` | string | Home Assistant entity ID, e.g. `sensor.energy_consumption` |
| `entity.unit` | string, optional | Unit override. When set, used instead of the database-stored unit. Accepted power units: `mW`, `W`, `kW`, `MW`, `GW`. Accepted energy units: `Wh`, `kWh`, `MWh`. Omit to auto-detect |
| `entity.outlier_factor` | float > 0, optional | P99 threshold multiplier for outlier detection. Default: `10.0`. Lower to tighten the threshold for sensors with a known physical maximum |
| `homeassistant.lookback_days` | integer 1–112 | Number of recent days to average. Default: `7` |
| `homeassistant.lookback_decay` | float ≥ 1.0 | Recency weighting. `1.0` is a plain average; `2.0` weights the most recent day twice as heavily as the oldest. Default: `1.0` |
| `homeassistant.horizon_hours` | integer 1–168 | Number of hours of forecast to publish. The 24-hour day profile is repeated to fill the horizon. Default: `48` |
| `signal_mimir` | boolean | Publish to `mimir_trigger_topic` after publishing the base load payload. Default: `false` |
| `mimir_trigger_topic` | string | mimirheim's trigger topic. Required when `signal_mimir: true` |

---

## 4. Output format

Published retained to `output_topic`. Steps are hourly. mimirheim resamples to its 15-minute solver grid using linear interpolation.

```json
[
  {"ts": "2026-03-30T14:00:00+00:00", "kw": 0.42},
  {"ts": "2026-03-30T15:00:00+00:00", "kw": 0.38},
  {"ts": "2026-03-30T16:00:00+00:00", "kw": 0.51},
  {"ts": "2026-03-30T17:00:00+00:00", "kw": 0.89},
  {"ts": "2026-03-30T18:00:00+00:00", "kw": 1.23}
]
```

- `ts` is UTC ISO 8601 with `+00:00` offset, marking the start of each hour.
- `kw` is the net forecast power in kilowatts: sum of `sum_entities` minus sum of `subtract_entities`, clamped to zero.
- No `confidence` field is included. mimirheim treats absent confidence as 1.0.
- The forecast covers `horizon_hours` hours from the current wall-clock hour. If `horizon_hours` exceeds 24, the 24-hour day profile is tiled to fill the full window.

---

## 5. Running

Install dependencies and run from the tool directory:

```bash
cd mimirheim_helpers/baseload/homeassistant_db
uv sync --group dev
uv run python -m baseload_ha_db --config config.yaml
```

For PostgreSQL or MariaDB, install the matching driver extra first:

```bash
uv pip install "mimirheim[baseload-ha-db-postgres]"   # PostgreSQL
uv pip install "mimirheim[baseload-ha-db-mysql]"      # MariaDB/MySQL
```

---

## 6. Fault tolerance

- **Database unreachable**: If the database file does not exist, the connection is refused, or a SQL error occurs, the cycle is aborted and the error is logged at `ERROR` level with full traceback. The last retained payload on `output_topic` remains unchanged.
- **Insufficient history**: If fewer than `lookback_days` days of data are available (e.g. on first run), the tool computes the average over however many days are available. If no history exists at all for a given hour, it falls back to the mean across all available readings.
- **Missing hours**: HA statistics can have gaps. An hour at which no `sum_entities` entry has a reading is absent from the average. An hour at which some entities have a reading and others do not is kept, with the missing entities counted as zero for that hour. This also applies to readings removed by the outlier filter.
- **MQTT disconnect**: Reconnects automatically.

---

## 7. Scheduling

Once daily at midnight is the standard cadence. If your household load is highly variable, a longer `lookback_days` is a better approach than updating more frequently.

Example scheduler entry:

```yaml
schedules:
  baseload:
    cron: "0 0 * * *"
    trigger_topic: mimir/input/tools/baseload/trigger
```

---

## 8. Database prerequisites

### HA recorder must be enabled

The recorder integration is enabled by default in HA. It writes long-term statistics to the database automatically for sensors with `state_class: measurement` (the correct class for power sensors).

### HA version

The `statistics` and `statistics_meta` tables with the `start_ts` (Unix float) column schema were introduced in **HA 2023.3**. Earlier versions stored timestamps differently. This tool requires HA 2023.3 or later.

### SQLite access

When HA runs on the same host, mount or copy `/config/home-assistant_v2.db` to a path this tool can read. For Home Assistant OS running on a separate device, you can:

- Mount the HA `/config` volume via NFS or SSHFS.
- Copy the database periodically with `scp` or `rsync` (a stale copy is still useful for the daily baseload average).
- Run this tool inside the same container as HA, with the database path mounted.

### Database user permissions (PostgreSQL / MariaDB)

The database user in `db_url` requires only `SELECT` on the `statistics` and `statistics_meta` tables. No write access is needed.

```sql
-- PostgreSQL example
GRANT SELECT ON statistics, statistics_meta TO ha_reader;

-- MariaDB example
GRANT SELECT ON homeassistant.statistics TO 'ha_reader'@'%';
GRANT SELECT ON homeassistant.statistics_meta TO 'ha_reader'@'%';
```
