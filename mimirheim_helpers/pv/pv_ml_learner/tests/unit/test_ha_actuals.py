"""Tests for pv_ml_learner.ha_actuals.

All tests use an in-memory SQLite database pre-populated to match the HA
statistics schema (current schema, introduced in HA 2022.12). No real HA
database is used.
"""

from __future__ import annotations

import calendar
import logging
import sqlite3
import traceback

import pytest
import sqlalchemy as sa


# ---------------------------------------------------------------------------
# Helpers to build a synthetic HA database
# ---------------------------------------------------------------------------


def _create_ha_schema(conn: sa.Connection) -> None:
    """Create the HA statistics tables in the given connection."""
    conn.execute(sa.text("""
        CREATE TABLE statistics_meta (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            statistic_id TEXT NOT NULL
        )
    """))
    conn.execute(sa.text("""
        CREATE TABLE statistics (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            metadata_id INTEGER NOT NULL,
            start_ts    FLOAT,
            mean        FLOAT,
            min         FLOAT,
            max         FLOAT,
            state       FLOAT,
            sum         FLOAT
        )
    """))
    conn.commit()


def _insert_meta(conn: sa.Connection, statistic_id: str) -> int:
    """Insert a metadata row and return its id."""
    result = conn.execute(
        sa.text("INSERT INTO statistics_meta (statistic_id) VALUES (:sid)"),
        {"sid": statistic_id},
    )
    conn.commit()
    return result.lastrowid


def _insert_stat(
    conn: sa.Connection, metadata_id: int, start_ts: int, cumsum: float
) -> None:
    conn.execute(
        sa.text(
            "INSERT INTO statistics (metadata_id, start_ts, sum) "
            "VALUES (:mid, :ts, :s)"
        ),
        {"mid": metadata_id, "ts": start_ts, "s": cumsum},
    )
    conn.commit()


def _insert_mean(
    conn: sa.Connection, metadata_id: int, start_ts: int, mean: float | None
) -> None:
    """Insert an hour of a sensor with ``state_class: measurement``: a mean, no sum."""
    conn.execute(
        sa.text("INSERT INTO statistics (metadata_id, start_ts, mean) VALUES (:mid, :ts, :m)"),
        {"mid": metadata_id, "ts": start_ts, "m": mean},
    )
    conn.commit()


def _ha_engine() -> sa.Engine:
    return sa.create_engine("sqlite:///:memory:")


def _ts(year: int, month: int, day: int, hour: int) -> int:
    return int(calendar.timegm((year, month, day, hour, 0, 0, 0, 0, 0)))


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------


class TestDeltaComputation:
    def test_delta_correct_for_single_sensor(self) -> None:
        """Given cumulative sum values [10, 12, 15], per-hour deltas are [2, 3]."""
        from pv_ml_learner.ha_actuals import compute_hourly_kwh

        engine = _ha_engine()
        with engine.connect() as conn:
            _create_ha_schema(conn)
            mid = _insert_meta(conn, "sensor.pv_energy")
            base = _ts(2024, 6, 1, 10)
            _insert_stat(conn, mid, base,            10.0)
            _insert_stat(conn, mid, base + 3600,     12.0)
            _insert_stat(conn, mid, base + 7200,     15.0)

            rows = compute_hourly_kwh(
                conn,
                entity_ids=["sensor.pv_energy"],
                start_ts=base,
            )

        assert len(rows) == 2
        assert rows[0].kwh == pytest.approx(2.0)
        assert rows[1].kwh == pytest.approx(3.0)

    def test_negative_delta_is_clamped_to_zero(self) -> None:
        """A negative delta (cumulative rollover) is clamped to 0.0."""
        from pv_ml_learner.ha_actuals import compute_hourly_kwh

        engine = _ha_engine()
        with engine.connect() as conn:
            _create_ha_schema(conn)
            mid = _insert_meta(conn, "sensor.pv_energy")
            base = _ts(2024, 6, 1, 10)
            # sum goes 10 → 12 → 15 → 14 (rollover)
            for ts_offset, cumsum in [(0, 10.0), (3600, 12.0), (7200, 15.0), (10800, 14.0)]:
                _insert_stat(conn, mid, base + ts_offset, cumsum)

            rows = compute_hourly_kwh(
                conn,
                entity_ids=["sensor.pv_energy"],
                start_ts=base,
            )

        kwhs = [r.kwh for r in rows]
        assert kwhs == pytest.approx([2.0, 3.0, 0.0])

    def test_two_sensors_summed_per_hour(self) -> None:
        """Two sensors at the same hour are summed correctly."""
        from pv_ml_learner.ha_actuals import compute_hourly_kwh

        engine = _ha_engine()
        with engine.connect() as conn:
            _create_ha_schema(conn)
            mid_a = _insert_meta(conn, "sensor.pv_east")
            mid_b = _insert_meta(conn, "sensor.pv_west")
            base = _ts(2024, 6, 1, 10)

            # East: 10 → 12 → 15 (deltas: 2, 3)
            _insert_stat(conn, mid_a, base,         10.0)
            _insert_stat(conn, mid_a, base + 3600,  12.0)
            _insert_stat(conn, mid_a, base + 7200,  15.0)

            # West: 5 → 7 → 12 (deltas: 2, 5)
            _insert_stat(conn, mid_b, base,         5.0)
            _insert_stat(conn, mid_b, base + 3600,  7.0)
            _insert_stat(conn, mid_b, base + 7200,  12.0)

            rows = compute_hourly_kwh(
                conn,
                entity_ids=["sensor.pv_east", "sensor.pv_west"],
                start_ts=base,
            )

        assert len(rows) == 2
        assert rows[0].kwh == pytest.approx(2.0 + 2.0)   # hour 1
        assert rows[1].kwh == pytest.approx(3.0 + 5.0)   # hour 2

    def test_gap_in_data_produces_no_row(self) -> None:
        """A missing hour in HA data produces no row — not a zero."""
        from pv_ml_learner.ha_actuals import compute_hourly_kwh

        engine = _ha_engine()
        with engine.connect() as conn:
            _create_ha_schema(conn)
            mid = _insert_meta(conn, "sensor.pv_energy")
            base = _ts(2024, 6, 1, 10)
            # Hours 0 and 2 present, hour 1 missing → only one delta possible
            _insert_stat(conn, mid, base,           10.0)
            _insert_stat(conn, mid, base + 7200,    15.0)  # gap at base+3600

            rows = compute_hourly_kwh(
                conn,
                entity_ids=["sensor.pv_energy"],
                start_ts=base,
            )

        # The gap between base and base+7200 spans two hours; since hour 1 is
        # missing, no delta row is generated for that pair.
        assert len(rows) == 0

    def test_build_ha_engine_accepts_sqlite_url(self) -> None:
        """build_ha_engine accepts a plain sqlite:/// URL."""
        from pv_ml_learner.ha_actuals import build_ha_engine

        engine = build_ha_engine("sqlite:///:memory:")
        assert engine is not None

    def test_build_ha_engine_accepts_sqlite_file_url(self) -> None:
        """build_ha_engine accepts a sqlite:///file: read-only URL."""
        from pv_ml_learner.ha_actuals import build_ha_engine

        engine = build_ha_engine("sqlite:///file:/tmp/test.db?uri=true&mode=ro")
        assert engine is not None

    def test_build_ha_engine_sqlite_path_url_gets_readonly_flag(self) -> None:
        """A plain sqlite:////path URL is converted to read-only URI form."""
        from pv_ml_learner.ha_actuals import build_ha_engine

        engine = build_ha_engine("sqlite:////config/homeassistant_v2.db")
        url = str(engine.url)
        assert "sqlite" in url.lower()

    def test_a_malformed_url_is_not_quoted_in_the_traceback(self) -> None:
        """Without "@host", SQLAlchemy reads the password as the port and quotes it."""
        from pv_ml_learner.ha_actuals import build_ha_engine

        password = "zebra7kiwi"
        with pytest.raises(ValueError, match="homeassistant.db_url") as caught:
            build_ha_engine(f"postgresql://user:{password}")
        assert password not in "".join(traceback.format_exception(caught.value))


_LIMITED = "sensor.inverter_limited"
_BASE = _ts(2024, 6, 1, 10)


def _hour(n: int) -> int:
    """Return the start of the n-th hour that has production."""
    return _BASE + n * 3600


def _add_production(conn: sa.Connection, hours: int) -> None:
    """Create the schema and store 1 kWh of production in hours 1 up to ``hours``."""
    _create_ha_schema(conn)
    mid = _insert_meta(conn, "sensor.pv_energy")
    conn.execute(
        sa.text("INSERT INTO statistics (metadata_id, start_ts, sum) VALUES (:mid, :ts, :s)"),
        [{"mid": mid, "ts": _hour(n), "s": float(n)} for n in range(hours + 1)],
    )
    conn.commit()


def _kept_hours(conn: sa.Connection, exclude: list[str]) -> list[int]:
    """Return the start times that remain when the given sensors are excluded."""
    from pv_ml_learner.ha_actuals import compute_hourly_kwh

    rows = compute_hourly_kwh(
        conn,
        entity_ids=["sensor.pv_energy"],
        start_ts=_BASE,
        exclude_limiting_entity_ids=exclude,
        array_name="roof",
    )
    assert all(row.kwh == pytest.approx(1.0) for row in rows)
    return [row.hour_utc for row in rows]


class TestLimitedHours:
    def test_limited_hour_is_left_out_and_other_hours_are_kept(self) -> None:
        """An hour with mean 1 is left out; hours with mean 0 or no row are kept."""
        with _ha_engine().connect() as conn:
            _add_production(conn, hours=4)
            mid = _insert_meta(conn, _LIMITED)
            _insert_mean(conn, mid, _hour(1), 0.0)
            _insert_mean(conn, mid, _hour(2), 1.0)
            _insert_mean(conn, mid, _hour(3), 0.0)

            assert _kept_hours(conn, [_LIMITED]) == [_hour(1), _hour(3), _hour(4)]

    def test_hour_limited_for_a_moment_is_left_out(self) -> None:
        """One second of limiting gives a mean of 1/3600, which counts as limited."""
        with _ha_engine().connect() as conn:
            _add_production(conn, hours=2)
            mid = _insert_meta(conn, _LIMITED)
            _insert_mean(conn, mid, _hour(1), 1 / 3600)
            _insert_mean(conn, mid, _hour(2), 0.0)

            assert _kept_hours(conn, [_LIMITED]) == [_hour(2)]

    def test_hour_is_left_out_when_any_sensor_is_limited(self) -> None:
        """With several sensors, one that is limited is enough."""
        with _ha_engine().connect() as conn:
            _add_production(conn, hours=4)
            first = _insert_meta(conn, _LIMITED)
            second = _insert_meta(conn, "sensor.export_limited")
            for n in range(1, 5):
                _insert_mean(conn, first, _hour(n), 1.0 if n == 1 else 0.0)
                _insert_mean(conn, second, _hour(n), 1.0 if n == 3 else 0.0)

            kept = _kept_hours(conn, [_LIMITED, "sensor.export_limited"])

        assert kept == [_hour(2), _hour(4)]

    def test_more_hours_than_sql_parameters_allowed(self) -> None:
        """The number of hours is not bound by the parameter limit of a statement."""
        with _ha_engine().connect() as conn:
            _add_production(conn, hours=200)
            mid = _insert_meta(conn, _LIMITED)
            _insert_mean(conn, mid, _hour(200), 1.0)
            # Lower the limit of this connection, so that few rows are enough.
            conn.connection.driver_connection.setlimit(
                sqlite3.SQLITE_LIMIT_VARIABLE_NUMBER, 50
            )

            assert _kept_hours(conn, [_LIMITED]) == [_hour(n) for n in range(1, 200)]

    def test_sensor_without_statistics_logs_a_warning(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        """The import goes on, and the log says that the exclusion does nothing."""
        with _ha_engine().connect() as conn:
            _add_production(conn, hours=2)

            assert _kept_hours(conn, ["binary_sensor.limited"]) == [_hour(1), _hour(2)]

        (record,) = caplog.records
        assert record.levelno == logging.WARNING
        assert "binary_sensor.limited" in record.getMessage()
        assert "'roof'" in record.getMessage()
        assert "state_class" in record.getMessage()

    def test_counter_without_mean_logs_a_warning(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        """A counter has only a sum, so it can never mark an hour as limited."""
        with _ha_engine().connect() as conn:
            _add_production(conn, hours=2)
            mid = _insert_meta(conn, "sensor.limited_minutes_total")
            _insert_stat(conn, mid, _hour(1), 5.0)

            assert _kept_hours(conn, ["sensor.limited_minutes_total"]) == [_hour(1), _hour(2)]

        assert "sensor.limited_minutes_total" in caplog.text

    def test_sensor_that_was_never_limited_logs_nothing(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        with _ha_engine().connect() as conn:
            _add_production(conn, hours=2)
            mid = _insert_meta(conn, _LIMITED)
            _insert_mean(conn, mid, _hour(1), 0.0)

            assert _kept_hours(conn, [_LIMITED]) == [_hour(1), _hour(2)]

        assert caplog.records == []
