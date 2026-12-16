"""Tests for pv_ml_learner.storage.

All tests use an in-memory SQLite connection created via SQLAlchemy.
No files are written to disk.
"""

from __future__ import annotations

import sqlalchemy as sa
import pytest


@pytest.fixture()
def conn():
    """Yield an in-memory SQLite connection with the schema initialised."""
    from pv_ml_learner.storage import create_schema

    engine = sa.create_engine("sqlite:///:memory:")
    with engine.connect() as c:
        create_schema(c)
        c.commit()
        yield c


@pytest.fixture()
def history_row():
    from pv_ml_learner.storage import WeatherHistoryRow

    return WeatherHistoryRow(
        hour_utc=1_700_000_000,
        ghi_wm2=150.0,
        wind_ms=3.5,
        temp_c=12.0,
        rain_mm=0.0,
    )


@pytest.fixture()
def forecast_row():
    from pv_ml_learner.storage import ForecastRow

    return ForecastRow(
        step_ts=1_700_010_000,
        ghi_wm2=200.0,
        temp_c=14.0,
        wind_ms=4.0,
        rain_mm=0.5,
    )


@pytest.fixture()
def pv_row():
    from pv_ml_learner.storage import PvActualRow

    return PvActualRow(array_name="main", hour_utc=1_700_000_000, kwh=2.5)


class TestWeatherHistory:
    def test_insert_and_retrieve(self, conn, history_row) -> None:
        from pv_ml_learner.storage import upsert_weather_history, get_weather_history_range

        upsert_weather_history(conn, [history_row])
        conn.commit()
        rows = get_weather_history_range(
            conn, history_row.hour_utc - 1, history_row.hour_utc + 1
        )
        assert len(rows) == 1
        assert rows[0].ghi_wm2 == pytest.approx(150.0)

    def test_upsert_overwrites_existing_hour(self, conn, history_row) -> None:
        """Re-ingesting an hour (the 48 h overlap) replaces the stored values."""
        from pv_ml_learner.storage import (
            WeatherHistoryRow,
            get_weather_history_range,
            upsert_weather_history,
        )

        upsert_weather_history(conn, [history_row])
        conn.commit()
        updated = WeatherHistoryRow(
            hour_utc=history_row.hour_utc,
            ghi_wm2=200.0,
            wind_ms=history_row.wind_ms,
            temp_c=history_row.temp_c,
            rain_mm=history_row.rain_mm,
        )
        upsert_weather_history(conn, [updated])
        conn.commit()
        rows = get_weather_history_range(
            conn, history_row.hour_utc - 1, history_row.hour_utc + 1
        )
        assert len(rows) == 1
        assert rows[0].ghi_wm2 == pytest.approx(200.0)

    def test_range_filters_correctly(self, conn) -> None:
        from pv_ml_learner.storage import (
            WeatherHistoryRow,
            get_weather_history_range,
            upsert_weather_history,
        )

        base = 1_700_000_000
        rows = [
            WeatherHistoryRow(hour_utc=base + i * 3600, ghi_wm2=float(i * 10),
                              wind_ms=None, temp_c=None, rain_mm=0.0)
            for i in range(5)
        ]
        upsert_weather_history(conn, rows)
        conn.commit()

        result = get_weather_history_range(conn, base + 3600, base + 3 * 3600)
        assert len(result) == 3
        assert result[0].hour_utc == base + 3600
        assert result[-1].hour_utc == base + 3 * 3600

    def test_latest_ts_empty_returns_none(self, conn) -> None:
        from pv_ml_learner.storage import get_latest_weather_history_ts

        assert get_latest_weather_history_ts(conn) is None

    def test_latest_ts_returns_max(self, conn) -> None:
        from pv_ml_learner.storage import (
            WeatherHistoryRow,
            get_latest_weather_history_ts,
            upsert_weather_history,
        )

        base = 1_700_000_000
        rows = [
            WeatherHistoryRow(hour_utc=base + i * 3600, ghi_wm2=10.0,
                              wind_ms=None, temp_c=None, rain_mm=0.0)
            for i in range(3)
        ]
        upsert_weather_history(conn, rows)
        conn.commit()
        assert get_latest_weather_history_ts(conn) == base + 2 * 3600

    def test_nullable_wind_and_temp(self, conn) -> None:
        from pv_ml_learner.storage import (
            WeatherHistoryRow,
            get_weather_history_range,
            upsert_weather_history,
        )

        row = WeatherHistoryRow(
            hour_utc=1_700_000_000, ghi_wm2=50.0, wind_ms=None, temp_c=None, rain_mm=0.1,
        )
        upsert_weather_history(conn, [row])
        conn.commit()
        result = get_weather_history_range(conn, row.hour_utc - 1, row.hour_utc + 1)
        assert result[0].wind_ms is None
        assert result[0].temp_c is None


class TestForecastSnapshot:
    def test_insert_and_retrieve_latest(self, conn, forecast_row) -> None:
        from pv_ml_learner.storage import get_latest_forecast_snapshot, insert_forecast_snapshot

        insert_forecast_snapshot(conn, fetch_ts=1_700_000_000, rows=[forecast_row])
        conn.commit()
        result = get_latest_forecast_snapshot(conn)
        assert result is not None
        assert len(result) == 1
        assert result[0].ghi_wm2 == pytest.approx(200.0)

    def test_get_latest_returns_most_recent_fetch(self, conn) -> None:
        from pv_ml_learner.storage import (
            ForecastRow,
            get_latest_forecast_snapshot,
            insert_forecast_snapshot,
        )

        old_row = ForecastRow(step_ts=1_700_010_000, ghi_wm2=100.0,
                              temp_c=10.0, wind_ms=2.0, rain_mm=0.0)
        new_row = ForecastRow(step_ts=1_700_010_000, ghi_wm2=250.0,
                              temp_c=15.0, wind_ms=5.0, rain_mm=0.0)

        insert_forecast_snapshot(conn, fetch_ts=1_700_000_000, rows=[old_row])
        conn.commit()
        insert_forecast_snapshot(conn, fetch_ts=1_700_004_000, rows=[new_row])
        conn.commit()

        result = get_latest_forecast_snapshot(conn)
        assert result is not None
        assert result[0].ghi_wm2 == pytest.approx(250.0)

    def test_get_latest_returns_none_when_empty(self, conn) -> None:
        from pv_ml_learner.storage import get_latest_forecast_snapshot

        assert get_latest_forecast_snapshot(conn) is None

    def test_prune_keeps_most_recent_fetches(self, conn) -> None:
        from pv_ml_learner.storage import (
            ForecastRow,
            insert_forecast_snapshot,
            prune_forecast_snapshots,
        )

        for i in range(5):
            row = ForecastRow(step_ts=1_700_010_000 + i, ghi_wm2=float(i * 10),
                              temp_c=10.0, wind_ms=2.0, rain_mm=0.0)
            insert_forecast_snapshot(conn, fetch_ts=1_700_000_000 + i * 1000, rows=[row])
        conn.commit()

        prune_forecast_snapshots(conn, keep_fetches=2)
        conn.commit()

        result = conn.execute(sa.select(sa.func.count()).select_from(
            sa.text("weather_forecast")
        )).scalar_one()
        assert result == 2


class TestWeatherFeatureColumns:
    def test_weather_history_round_trips_radiation_split_and_snow(self, conn) -> None:
        from pv_ml_learner.storage import (
            WeatherHistoryRow,
            get_weather_history_range,
            upsert_weather_history,
        )

        row = WeatherHistoryRow(
            hour_utc=1_700_000_000, ghi_wm2=400.0, wind_ms=2.0, temp_c=-1.0, rain_mm=0.2,
            direct_wm2=250.0, diffuse_wm2=150.0, snowfall_cm=0.7, snow_depth_m=0.05,
        )
        upsert_weather_history(conn, [row])
        conn.commit()

        assert get_weather_history_range(conn, row.hour_utc, row.hour_utc) == [row]

    def test_forecast_snapshot_round_trips_radiation_split_and_snow(self, conn) -> None:
        from pv_ml_learner.storage import (
            ForecastRow,
            get_latest_forecast_snapshot,
            insert_forecast_snapshot,
        )

        row = ForecastRow(
            step_ts=1_700_010_000, ghi_wm2=300.0, temp_c=0.5, wind_ms=3.0, rain_mm=0.0,
            direct_wm2=None, diffuse_wm2=120.0, snowfall_cm=0.0, snow_depth_m=None,
        )
        insert_forecast_snapshot(conn, fetch_ts=1_700_000_000, rows=[row])
        conn.commit()

        assert get_latest_forecast_snapshot(conn) == [row]


class TestCreateSchema:
    def test_upgrades_weather_tables_from_before_the_radiation_split(self, pv_row) -> None:
        """Old weather rows lack the new columns, so they are cleared for a full re-fetch."""
        from pv_ml_learner.storage import (
            WeatherHistoryRow,
            create_schema,
            get_latest_forecast_snapshot,
            get_latest_weather_history_ts,
            get_pv_actuals_range,
            get_weather_history_range,
            upsert_pv_actuals,
            upsert_weather_history,
        )

        engine = sa.create_engine("sqlite:///:memory:")
        with engine.connect() as c:
            # The schema as shipped before the radiation split and snow columns.
            c.execute(sa.text(
                "CREATE TABLE weather_history (id INTEGER PRIMARY KEY, "
                "hour_utc INTEGER NOT NULL UNIQUE, ghi_wm2 FLOAT NOT NULL, "
                "wind_ms FLOAT, temp_c FLOAT, rain_mm FLOAT NOT NULL)"
            ))
            c.execute(sa.text(
                "CREATE TABLE weather_forecast (id INTEGER PRIMARY KEY, "
                "fetch_ts INTEGER NOT NULL, step_ts INTEGER NOT NULL, "
                "ghi_wm2 FLOAT NOT NULL, temp_c FLOAT NOT NULL, "
                "wind_ms FLOAT NOT NULL, rain_mm FLOAT NOT NULL)"
            ))
            c.execute(sa.text(
                "INSERT INTO weather_history (hour_utc, ghi_wm2, rain_mm) VALUES (1700000000, 100, 0)"
            ))
            c.execute(sa.text(
                "INSERT INTO weather_forecast (fetch_ts, step_ts, ghi_wm2, temp_c, wind_ms, rain_mm) "
                "VALUES (1700000000, 1700003600, 100, 10, 2, 0)"
            ))
            c.execute(sa.text(
                "CREATE TABLE pv_actuals (id INTEGER PRIMARY KEY, array_name TEXT NOT NULL, "
                "hour_utc INTEGER NOT NULL, kwh FLOAT NOT NULL, "
                "CONSTRAINT uq_pv_actuals_array_hour UNIQUE (array_name, hour_utc))"
            ))
            upsert_pv_actuals(c, [pv_row])
            c.commit()

            create_schema(c)
            c.commit()

            assert get_latest_weather_history_ts(c) is None
            assert get_latest_forecast_snapshot(c) is None
            assert get_pv_actuals_range(c, pv_row.array_name, 0, pv_row.hour_utc + 1) == [pv_row]

            row = WeatherHistoryRow(
                hour_utc=1_700_000_000, ghi_wm2=100.0, wind_ms=None, temp_c=None,
                rain_mm=0.0, direct_wm2=60.0, diffuse_wm2=40.0,
            )
            upsert_weather_history(c, [row])
            c.commit()

            # An upgraded database is current: a further call keeps its rows.
            create_schema(c)
            c.commit()

            assert get_weather_history_range(c, row.hour_utc, row.hour_utc) == [row]

    def test_leaves_tables_it_does_not_define_untouched(self) -> None:
        """create_schema never drops a table, so a shared or older database keeps its data."""
        from pv_ml_learner.storage import create_schema

        engine = sa.create_engine("sqlite:///:memory:")
        with engine.connect() as c:
            c.execute(sa.text("CREATE TABLE other_data (id INTEGER PRIMARY KEY)"))
            c.execute(sa.text("INSERT INTO other_data (id) VALUES (1)"))
            c.commit()

            create_schema(c)
            c.commit()

            tables = set(sa.inspect(c).get_table_names())
            assert tables == {"other_data", "weather_history", "weather_forecast", "pv_actuals"}
            assert c.execute(sa.text("SELECT count(*) FROM other_data")).scalar_one() == 1

    def test_keeps_current_tables_and_their_rows(self, pv_row) -> None:
        """Calling create_schema on an existing database leaves its data intact."""
        from pv_ml_learner.storage import (
            create_schema,
            get_pv_actuals_range,
            upsert_pv_actuals,
        )

        engine = sa.create_engine("sqlite:///:memory:")
        with engine.connect() as c:
            create_schema(c)
            upsert_pv_actuals(c, [pv_row])
            c.commit()

            create_schema(c)
            c.commit()

            rows = get_pv_actuals_range(c, pv_row.array_name, 0, pv_row.hour_utc + 1)
            assert rows == [pv_row]


class TestPvActuals:
    def test_upsert_and_retrieve(self, conn, pv_row) -> None:
        from pv_ml_learner.storage import upsert_pv_actuals, get_pv_actuals_range

        upsert_pv_actuals(conn, [pv_row])
        conn.commit()
        rows = get_pv_actuals_range(conn, "main", pv_row.hour_utc - 1, pv_row.hour_utc + 1)
        assert len(rows) == 1
        assert rows[0].kwh == pytest.approx(2.5)

    def test_upsert_is_idempotent(self, conn, pv_row) -> None:
        from pv_ml_learner.storage import upsert_pv_actuals, get_pv_actuals_range, PvActualRow

        upsert_pv_actuals(conn, [pv_row])
        conn.commit()
        upsert_pv_actuals(conn, [PvActualRow(array_name="main", hour_utc=pv_row.hour_utc, kwh=9.9)])
        conn.commit()
        rows = get_pv_actuals_range(conn, "main", pv_row.hour_utc - 1, pv_row.hour_utc + 1)
        assert len(rows) == 1
        assert rows[0].kwh == pytest.approx(9.9)

    def test_get_latest_actuals_ts_empty_returns_none(self, conn) -> None:
        from pv_ml_learner.storage import get_latest_actuals_ts

        assert get_latest_actuals_ts(conn, "main") is None

    def test_get_earliest_actuals_ts_empty_returns_none(self, conn) -> None:
        from pv_ml_learner.storage import get_earliest_actuals_ts

        assert get_earliest_actuals_ts(conn) is None

    def test_get_earliest_actuals_ts_returns_global_min(self, conn) -> None:
        from pv_ml_learner.storage import get_earliest_actuals_ts, upsert_pv_actuals, PvActualRow

        rows = [
            PvActualRow(array_name="east", hour_utc=1000, kwh=1.0),
            PvActualRow(array_name="east", hour_utc=2000, kwh=1.0),
            PvActualRow(array_name="west", hour_utc=500, kwh=1.0),
            PvActualRow(array_name="west", hour_utc=3000, kwh=1.0),
        ]
        upsert_pv_actuals(conn, rows)
        conn.commit()

        # Global minimum across all arrays is 500.
        assert get_earliest_actuals_ts(conn) == 500

    def test_count_distinct_months_correct(self, conn) -> None:
        from pv_ml_learner.storage import upsert_pv_actuals, count_distinct_months, PvActualRow
        import calendar

        # Insert one row per month spanning 14 months (two overlap in year boundary)
        rows = []
        for month in range(1, 13):
            # First day of each month in 2024, noon UTC
            ts = int(calendar.timegm((2024, month, 1, 12, 0, 0, 0, 0, 0)))
            rows.append(PvActualRow(array_name="main", hour_utc=ts, kwh=1.0))
        # Add a 13th entry in a different year, same month as row 1 — still 12 distinct months
        ts_extra = int(calendar.timegm((2025, 1, 1, 12, 0, 0, 0, 0, 0)))
        rows.append(PvActualRow(array_name="main", hour_utc=ts_extra, kwh=1.0))

        upsert_pv_actuals(conn, rows)
        conn.commit()

        assert count_distinct_months(conn, "main") == 12
