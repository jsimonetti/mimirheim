"""Entry point and main daemon class for the mimirheim pv_ml_learner tool.

``PvLearnerDaemon`` subscribes to two MQTT topics at startup and dispatches
to one of two cycles when a message arrives:

- **Training cycle** (triggered by ``config.training.train_trigger_topic``):
  Ingests new HA PV actuals for every configured array, then fetches Open-Meteo
  weather history for the ingest window. Builds per-array training
  datasets and retrains XGBoost models when enough calendar months of data are
  available. On success, immediately runs the inference cycle to publish fresh
  forecasts.

- **Inference cycle** (triggered by ``config.training.inference_trigger_topic``):
  Fetches an Open-Meteo forecast snapshot, generates per-hour PV output
  predictions for every configured array, and publishes retained MQTT payloads.

Each run reports its duration and outcome on a topic of its own: ``stats_topic``
with ``/train`` or ``/infer`` added. That includes the training that starts
without a trigger, on connecting to the broker while a model is missing. A
training run includes an inference cycle, but is reported once, as training. It
counts as successful only if all new data was read, every array got a new model
and the inference succeeded. An inference cycle fails if there is no weather
forecast or if an array that has a model got no prediction.

Scheduling (cron, Home Assistant automation, Node-RED, etc.) is the
responsibility of the caller. The daemon itself does not schedule anything.

What this module does not do:
- It does not implement fetching, training, or publishing logic; those are
  delegated to the respective modules.
- It does not read or write the Home Assistant database directly; that is
  ``ha_actuals``'s responsibility.

``PvLearnerDaemon`` also opts into the Config Service protocol via
``helper_common.config_owner.ConfigOwnerSupport``, so its configuration is
discoverable, renderable, and editable in the same running Config Editor as
mimirheim core's (config-editor-v3 ticket 06). This is additive: it changes
nothing about the training/inference behavior above.
"""

from __future__ import annotations

import argparse
import logging
import time
import traceback
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import paho.mqtt.client as mqtt
import sqlalchemy as sa

from helper_common.config import load_helper_config
from helper_common.config_owner import ConfigOwnerSupport
from helper_common.cycle import CycleResult
from helper_common.daemon import MqttDaemon
from helper_common.publish import publish_checked
from helper_common.discovery import publish_trigger_discovery

from pv_ml_learner.config import ArrayConfig, PvLearnerConfig
from pv_ml_learner.dataset_builder import build_training_rows
from pv_ml_learner.formspec import PV_LEARNER_CONFIG_FORM_SPEC
from pv_ml_learner.ha_actuals import build_ha_engine, compute_hourly_kwh
from pv_ml_learner.open_meteo_fetcher import (
    ConfigurationError,
    FetchError,
    fetch_forecast_snapshot,
    fetch_weather_history_ranges,
)
from pv_ml_learner.predictor import ModelNotReadyError, predict_forecast
from pv_ml_learner.publisher import publish_forecast
from pv_ml_learner.storage import (
    ForecastRow,
    create_schema,
    get_earliest_actuals_ts,
    get_weather_history_range,
    get_latest_actuals_ts,
    get_latest_weather_history_ts,
    get_pv_actuals_range,
    insert_forecast_snapshot,
    prune_forecast_snapshots,
    upsert_weather_history,
    upsert_pv_actuals,
)
from pv_ml_learner.trainer import InsufficientDataError, train_model

logger = logging.getLogger("pv_ml_learner")

# Stable regardless of user configuration; the Config Editor needs a fixed
# identity for this tool across restarts and reconfiguration.
CONFIG_OWNER_ID = "pv_ml_learner"
CONFIG_OWNER_DISPLAY_NAME = "PV forecast (ML learner)"

# Home Assistant publishes "online" retained to this topic on startup and on
# MQTT integration reload. Subscribing allows the daemon to re-publish its
# discovery payloads so HA restores the trigger buttons without a full restart.
_HA_STATUS_TOPIC = "homeassistant/status"


def _ingest_pv_actuals_from_ha(
    array_name: str,
    array_cfg: ArrayConfig,
    ha_db_url: str,
    start_ts: int,
) -> list:
    """Read new PV actuals for one array from the HA database.

    Extracted as a module-level function to make ``run_training_cycle``
    testable without a real HA database file.

    Args:
        array_cfg: Configuration for the array being ingested (provides
            entity IDs and the exclusion sensor list).
        ha_db_url: SQLAlchemy connection URL for the Home Assistant recorder
            database (e.g. ``sqlite:////config/home-assistant_v2.db``).
        start_ts: Return only hours strictly after this timestamp.

    Returns:
        List of ``PvActualRow`` objects with ``array_name`` set to
        ``array_name``.
    """
    ha_engine = build_ha_engine(ha_db_url)
    with ha_engine.connect() as ha_conn:
        return compute_hourly_kwh(
            ha_conn,
            entity_ids=array_cfg.sum_entity_ids,
            start_ts=start_ts,
            exclude_limiting_entity_ids=array_cfg.exclude_limiting_entity_ids or None,
            array_name=array_name,
        )


_HOUR_S = 3600

# Open-Meteo stitches the final model runs into the Historical Forecast API
# within about a day, so the ingest window ends 24 h before now.
_HISTORY_END_DELAY_S = 24 * _HOUR_S

# Each incremental fetch re-reads the last 48 h already stored, so hours that
# were ingested before their final model runs were stitched get rewritten.
_HISTORY_OVERLAP_S = 48 * _HOUR_S

# The window never starts more than two years before now, also when PV
# actuals or stored history reach further back.
_HISTORY_MAX_LOOKBACK_S = 2 * 365 * 24 * _HOUR_S

# Each Historical Forecast API request covers at most one year, which keeps
# every response to a few hundred kilobytes.
_HISTORY_CHUNK_S = 365 * 24 * _HOUR_S


def _floor_hour(ts: int) -> int:
    """Return the start of the UTC hour containing ``ts``."""
    return ts - ts % _HOUR_S


def _weather_history_window(
    latest_history_ts: int | None,
    earliest_pv_ts: int | None,
    now_ts: int,
) -> tuple[int, int] | None:
    """Return the hour range of weather history to fetch in a training cycle.

    Args:
        latest_history_ts: Latest stored weather history hour, or None on a
            first run.
        earliest_pv_ts: Earliest stored PV actual of any array, or None.
        now_ts: Current UTC Unix timestamp.

    Returns:
        ``(start_ts, end_ts)``, both hour starts and inclusive, or None when the
        window is empty. Incremental runs start 48 h before the latest stored
        hour; a first run starts at the earliest PV actual. The start is never
        more than two years before now, and the end is 24 h before now.
    """
    end = _floor_hour(now_ts - _HISTORY_END_DELAY_S)
    earliest_allowed = _floor_hour(now_ts - _HISTORY_MAX_LOOKBACK_S)
    if latest_history_ts is not None:
        start = latest_history_ts - _HISTORY_OVERLAP_S
    elif earliest_pv_ts is not None:
        start = earliest_pv_ts
    else:
        start = earliest_allowed
    start = max(_floor_hour(start), earliest_allowed)
    if start > end:
        return None
    return start, end


def _split_into_chunks(start_ts: int, end_ts: int) -> list[tuple[int, int]]:
    """Split an inclusive hour range into consecutive ranges of at most one year.

    Args:
        start_ts: First hour start, inclusive.
        end_ts: Last hour start, inclusive.

    Returns:
        Inclusive ``(start, end)`` hour ranges covering ``start_ts``..``end_ts``
        without gaps or overlap, in ascending order.
    """
    chunks: list[tuple[int, int]] = []
    chunk_start = start_ts
    while chunk_start <= end_ts:
        chunk_end = min(chunk_start + _HISTORY_CHUNK_S - _HOUR_S, end_ts)
        chunks.append((chunk_start, chunk_end))
        chunk_start = chunk_end + _HOUR_S
    return chunks


class PvLearnerDaemon(MqttDaemon):
    """Main daemon orchestrating training, inference, and MQTT publishing.

    Subclasses ``MqttDaemon`` for MQTT lifecycle management (client
    construction, connect/disconnect, signal handling, ``_publish_stats``).
    Unlike the single-trigger ``HelperDaemon``, this daemon subscribes to two
    independent trigger topics and dispatches to two different cycles.

    Attributes:
        _config: Validated static configuration.
        _engine: SQLAlchemy engine for the pv_ml_learner SQLite database.
        _last_trigger_at: Monotonic timestamp of the last accepted trigger,
            used for per-topic debounce.
    """

    def __init__(self, config: PvLearnerConfig, config_path: Path) -> None:
        # SQLite engine must be ready before MqttDaemon.__init__ constructs the
        # paho client (which calls _on_connect on the network thread).
        Path(config.storage.db_path).parent.mkdir(parents=True, exist_ok=True)
        self._engine = sa.create_engine(
            f"sqlite:///{config.storage.db_path}",
            connect_args={"check_same_thread": False},
        )
        with self._engine.begin() as conn:
            upgraded_tables = create_schema(conn)
        if upgraded_tables:
            logger.info(
                "Upgraded weather table(s) %s with the radiation split and snow "
                "columns and cleared them; the next training cycle re-fetches "
                "the full weather history.",
                ", ".join(upgraded_tables),
            )

        # Per-topic debounce: keyed by topic string.
        self._last_trigger_at: dict[str, float] = {}

        super().__init__(config)
        self._config_owner = ConfigOwnerSupport(
            owner_id=CONFIG_OWNER_ID,
            display_name=CONFIG_OWNER_DISPLAY_NAME,
            model=PvLearnerConfig,
            form_spec=PV_LEARNER_CONFIG_FORM_SPEC,
            config_path=config_path,
        )
        # Must be registered before self._client.connect() (called by run()).
        self._config_owner.register_last_will(self._client)
        logger.info("Storage schema ready at %s.", config.storage.db_path)

    # ------------------------------------------------------------------
    # MqttDaemon overrides
    # ------------------------------------------------------------------

    def _on_connect(
        self,
        client: mqtt.Client,
        userdata: Any,
        flags: Any,
        reason_code: Any,
        properties: Any,
    ) -> None:
        super()._on_connect(client, userdata, flags, reason_code, properties)
        if reason_code.is_failure:
            return
        self._config_owner.on_connect(client)
        cfg = self._config
        client.subscribe(cfg.training.train_trigger_topic, qos=1)
        client.subscribe(cfg.training.inference_trigger_topic, qos=1)
        client.subscribe(_HA_STATUS_TOPIC, qos=1)
        logger.info(
            "Subscribed to train topic %s and inference topic %s.",
            cfg.training.train_trigger_topic,
            cfg.training.inference_trigger_topic,
        )
        if cfg.stats_topic is not None:
            # Earlier versions left the statistics of the last run here, retained.
            # Nothing updates them any more, so a reader would see an old success
            # for ever. Clearing a topic that holds nothing does no harm.
            client.publish(cfg.stats_topic, None, qos=1, retain=True)
        self._publish_discovery(client)

        # Startup: attempt training for any array that has no model yet.
        missing_models = [
            (name, a) for name, a in cfg.arrays.items() if not Path(a.model_path).exists()
        ]
        if missing_models:
            names = [name for name, _ in missing_models]
            logger.info(
                "No trained model found for array(s) %s; attempting immediate training.",
                names,
            )
            self._run_and_report("Training", self.run_training_cycle, client, cfg.train_stats_topic)

    def _on_message(
        self,
        client: mqtt.Client,
        userdata: Any,
        message: Any,
    ) -> None:
        if self._config_owner.handle_message(client, message):
            return
        topic = message.topic

        # HA birth message must be checked before the retain guard because
        # the birth message itself is retained.
        if topic == _HA_STATUS_TOPIC:
            if message.payload == b"online":
                logger.info("Received HA birth message; re-publishing discovery.")
                self._publish_discovery(client)
            return

        # Drop retained messages (broker replays them on every re-subscribe).
        if message.retain:
            logger.debug("Ignoring retained message on %r.", topic)
            return

        # Per-topic debounce: two triggers within 5 s on the same topic are
        # collapsed into one to avoid double-firing when HA resends rapidly.
        now_mono = time.monotonic()
        last = self._last_trigger_at.get(topic)
        if last is not None and now_mono - last < 5.0:
            logger.debug("Trigger debounced (%.1f s since last) on %r.", now_mono - last, topic)
            return
        self._last_trigger_at[topic] = now_mono

        cfg = self._config
        if topic == cfg.training.train_trigger_topic:
            logger.info("Received training trigger on %s; running training cycle.", topic)
            self._run_and_report("Training", self.run_training_cycle, client, cfg.train_stats_topic)
        elif topic == cfg.training.inference_trigger_topic:
            logger.info("Received inference trigger on %s; running inference cycle.", topic)
            self._run_and_report(
                "Inference", self.run_inference_cycle, client, cfg.inference_stats_topic
            )
        else:
            logger.warning("Received message on unexpected topic %s; ignoring.", topic)

    def _run_and_report(
        self,
        name: str,
        cycle: Callable[[mqtt.Client], CycleResult],
        client: mqtt.Client,
        stats_topic: str | None,
    ) -> None:
        """Run one cycle, log what it raises and publish its statistics once.

        Every run starts here, with or without a trigger, so that none goes
        unreported. The inference cycle inside a training cycle is a plain call
        and adds no report of its own.

        Args:
            name: Name of the cycle for the log.
            cycle: ``run_training_cycle`` or ``run_inference_cycle``.
            client: Connected paho MQTT client, passed to the cycle.
            stats_topic: Topic for the statistics, or None to publish none.
        """
        start_ts = datetime.now(tz=timezone.utc)
        start_mono = time.monotonic()
        try:
            result = cycle(client)
        except Exception:
            # An exception that leaves an MQTT callback would end the network
            # thread, and with it the whole daemon.
            logger.exception("%s cycle failed.", name)
            result = CycleResult(success=False)
        self._publish_stats(
            start_ts, time.monotonic() - start_mono, result, topic=stats_topic
        )

    # ------------------------------------------------------------------
    # HA discovery
    # ------------------------------------------------------------------

    def _publish_discovery(self, client: mqtt.Client) -> None:
        """Publish retained HA MQTT discovery payloads for both trigger buttons.

        Two button entities are created: one that triggers a training cycle and
        one that triggers an inference cycle. Both belong to the same HA device.
        Publishing is idempotent; calling this on every broker (re-)connect or
        on receiving an HA birth message is safe.

        Args:
            client: The connected paho MQTT client.
        """
        cfg = self._config
        ha = cfg.ha_discovery
        if not ha.enabled:
            return
        prefix = ha.discovery_prefix
        label = ha.device_name
        publish_trigger_discovery(
            client,
            tool_name="pv_ml_learner_train",
            tool_label="Train",
            trigger_topic=cfg.training.train_trigger_topic,
            stats_topic=cfg.train_stats_topic,
            device_id="pv_ml_learner",
            device_label=label,
            discovery_prefix=prefix,
        )
        publish_trigger_discovery(
            client,
            tool_name="pv_ml_learner_infer",
            tool_label="Infer",
            trigger_topic=cfg.training.inference_trigger_topic,
            stats_topic=cfg.inference_stats_topic,
            device_id="pv_ml_learner",
            device_label=label,
            discovery_prefix=prefix,
        )
        if ha.forecast_sensor:
            for array_name, array_cfg in cfg.arrays.items():
                tool_name = f"pv_ml_learner_{array_name}"
                publish_trigger_discovery(
                    client,
                    tool_name=tool_name,
                    tool_label=array_name.replace("_", " ").title(),
                    trigger_topic=None,
                    forecast_sensor=True,
                    output_topic=array_cfg.output_topic,
                    forecast_value_template="{{ value_json[0].kw | default(0) | round(3) }}",
                    forecast_unit="kW",
                    forecast_device_class="power",
                    device_id="pv_ml_learner",
                    device_label=label,
                    discovery_prefix=prefix,
                )
        logger.debug("Published HA discovery for train and infer trigger buttons.")

    # ------------------------------------------------------------------
    # Training cycle
    # ------------------------------------------------------------------

    def run_training_cycle(self, client: mqtt.Client) -> CycleResult:
        """Ingest new HA actuals and weather history, then retrain all arrays.

        Steps:

        1. Ingest new HA PV actuals for every configured array. This must happen
           before the weather history step so that a first run can align the
           weather history start to the PV actuals history.
        2. Fetch weather history from Open-Meteo for the ingest window (see
           ``_weather_history_window``) in chunks of at most one year, and
           upsert it.
        3. Retrain each array using the combined data now in local storage.
        4. Run the inference cycle to publish fresh forecasts.

        A failed weather history fetch, including one Open-Meteo rejects as a
        configuration error, is logged and training continues with the data
        already stored. If the dataset for an array spans fewer calendar
        months than ``config.training.min_months_required``, that array's
        training step is skipped and its current model (if any) is left
        unchanged.

        Args:
            client: Connected paho MQTT client, passed through to the
                inference cycle for publishing.

        Returns:
            ``success`` is False if new data could not be read, if at least one
            array got no new model because its training was skipped or failed, or
            if the inference cycle at the end failed. ``horizon_hours`` is that of
            the inference cycle, also then: the arrays that have a model did get a
            forecast. It is ``None`` if no array did.
        """
        cfg = self._config
        now_ts = int(time.time())

        # The lists below make sure that every array gets its turn, also after a failure.

        # 1. Ingest new HA PV actuals for every configured array.
        ingested = [
            self._ingest_array_actuals(array_name, array_cfg)
            for array_name, array_cfg in cfg.arrays.items()
        ]

        # 2. Fetch and upsert weather history for the ingest window.
        ingested.append(self._ingest_weather_history(now_ts))

        # 3. Retrain each array using the weather history and PV actuals now
        #    in the database.
        trained = [
            self._retrain_array(array_name, array_cfg, now_ts)
            for array_name, array_cfg in cfg.arrays.items()
        ]

        # 4. Publish fresh forecasts using the new (or unchanged) models.
        inference = self.run_inference_cycle(client)
        return CycleResult(
            success=all(ingested) and all(trained) and inference.success,
            horizon_hours=inference.horizon_hours,
        )

    def _ingest_weather_history(self, now_ts: int) -> bool:
        """Fetch the weather history of the ingest window and store it.

        Args:
            now_ts: Current Unix timestamp, from which the window follows.

        Returns:
            True if the stored history is up to date, False if it could not be
            fetched. The log then has the reason.
        """
        cfg = self._config
        try:
            with self._engine.connect() as conn:
                latest_history_ts = get_latest_weather_history_ts(conn)
                earliest_pv_ts = get_earliest_actuals_ts(conn)

            window = _weather_history_window(latest_history_ts, earliest_pv_ts, now_ts)
            if window is not None:
                chunks = _split_into_chunks(*window)
                logger.info(
                    "Fetching weather history from %d to %d in %d request(s).",
                    window[0],
                    window[1],
                    len(chunks),
                )
                history_rows = fetch_weather_history_ranges(
                    api=cfg.open_meteo, site=cfg.site, ranges=chunks
                )
                with self._engine.begin() as conn:
                    n = upsert_weather_history(conn, history_rows)
                logger.info("Upserted %d weather history rows.", n)
            else:
                logger.info("Weather history is already up to date.")
            return True
        except ConfigurationError as exc:
            # Retrying cannot help, so no traceback: the message names the
            # setting Open-Meteo rejected.
            logger.error(
                "Weather history fetch rejected; check the open_meteo configuration. "
                "Continuing with existing data. %s",
                exc,
            )
        except FetchError:
            logger.error(
                "Weather history fetch failed; continuing with existing data.\n%s",
                traceback.format_exc(),
            )
        return False

    def _ingest_array_actuals(self, array_name: str, array_cfg: ArrayConfig) -> bool:
        """Ingest new PV actuals from HA for a single array into local storage.

        Reads only hours not yet stored (those after the latest known actuals
        timestamp) and upserts the results. Errors are caught and logged; the
        daemon continues so that the remaining arrays are not affected.

        Args:
            array_name: The array's key from the ``arrays`` map.
            array_cfg: Configuration for the array to ingest.

        Returns:
            True if Home Assistant was read, also when it had no new hours.
        """
        cfg = self._config
        try:
            with self._engine.connect() as conn:
                latest_actuals = get_latest_actuals_ts(conn, array_name)
            start_ts = latest_actuals if latest_actuals is not None else 0

            pv_rows = _ingest_pv_actuals_from_ha(
                array_name, array_cfg, cfg.homeassistant.db_url, start_ts
            )
            with self._engine.begin() as conn:
                n = upsert_pv_actuals(conn, pv_rows)
            logger.info("Array %s: upserted %d PV actual rows.", array_name, n)
            return True
        except Exception:
            logger.error(
                "Array %s: HA actuals ingest failed; continuing with existing data.\n%s",
                array_name,
                traceback.format_exc(),
            )
        return False

    def _retrain_array(self, array_name: str, array_cfg: ArrayConfig, now_ts: int) -> bool:
        """Retrain the model for a single array using data already in local storage.

        Queries the full weather history and PV actuals from the database (no I/O),
        builds training rows, and calls ``train_model``. If fewer calendar months
        than ``config.training.min_months_required`` are available, training is
        skipped and the existing model file (if any) is left unchanged.

        Args:
            array_name: The array's key from the ``arrays`` map.
            array_cfg: Configuration for the array to retrain.
            now_ts: Current Unix timestamp used as the upper bound for data queries.

        Returns:
            True if the array has a new model, False if its training was skipped
            or failed. The log then names the array and the reason.
        """
        cfg = self._config
        try:
            with self._engine.connect() as conn:
                history_all = get_weather_history_range(conn, 0, now_ts)
                pv_all = get_pv_actuals_range(conn, array_name, 0, now_ts)

            training_rows = build_training_rows(history_all, pv_all)
            logger.info(
                "Array %s: built %d training rows from %d weather history hours "
                "and %d PV actuals.",
                array_name,
                len(training_rows),
                len(history_all),
                len(pv_all),
            )

            train_model(
                training_rows,
                cfg.training,
                array_cfg.model_path,
                array_cfg.metadata_path,
                weather_model=cfg.open_meteo.effective_weather_model,
                site=cfg.site,
            )
            logger.info("Array %s: model training complete.", array_name)
            return True

        except InsufficientDataError as exc:
            logger.warning("Array %s: skipping training: %s", array_name, exc)
        except Exception:
            logger.error(
                "Array %s: training failed.\n%s",
                array_name,
                traceback.format_exc(),
            )
        return False

    # ------------------------------------------------------------------
    # Inference cycle
    # ------------------------------------------------------------------

    def run_inference_cycle(self, client: mqtt.Client) -> CycleResult:
        """Fetch a forecast snapshot, predict for all arrays, and publish.

        Fetches one Open-Meteo forecast snapshot (shared across all arrays),
        stores it, then for each configured array: loads the trained model,
        generates per-hour predictions, and publishes to the array's
        configured output topic.

        Skips publishing for any array whose model is not ready, but continues
        with remaining arrays. A failed snapshot fetch, including one
        Open-Meteo rejects as a configuration error, is logged and skips the
        whole cycle.

        Args:
            client: Connected paho MQTT client used to publish each forecast.

        Returns:
            ``horizon_hours`` is the number of hourly forecast steps published by
            the array with the most steps, or ``None`` if no array produced a
            forecast (e.g. all models not yet trained, or the snapshot fetch
            failed). ``success`` is False if the snapshot fetch failed, or if an
            array that has a model got no forecast. An array without a model does
            not count, because the training cycle reports that.
        """
        cfg = self._config

        try:
            forecast_rows = fetch_forecast_snapshot(api=cfg.open_meteo, site=cfg.site)
        except ConfigurationError as exc:
            # Retrying cannot help, so no traceback: the message names the
            # setting Open-Meteo rejected.
            logger.error(
                "Forecast snapshot fetch rejected; check the open_meteo configuration. "
                "Skipping this inference cycle. %s",
                exc,
            )
            return CycleResult(success=False)
        except FetchError:
            logger.error(
                "Forecast snapshot fetch failed; skipping this inference cycle.\n%s",
                traceback.format_exc(),
            )
            return CycleResult(success=False)

        fetch_ts = int(time.time())
        with self._engine.begin() as conn:
            insert_forecast_snapshot(conn, fetch_ts, forecast_rows)
            prune_forecast_snapshots(conn)

        results = [
            self._run_array_inference(client, array_name, array_cfg, forecast_rows)
            for array_name, array_cfg in cfg.arrays.items()
        ]

        # Optionally signal mimirheim that all forecasts have been published.
        if cfg.signal_mimir and cfg.mimir_trigger_topic:
            publish_checked(
                client,
                cfg.mimir_trigger_topic,
                "",
                qos=0,
                retain=False,
                description="mimirheim solve trigger",
            )
            logger.info("Published mimirheim trigger to %s.", cfg.mimir_trigger_topic)

        return CycleResult(
            success=all(result.success for result in results),
            horizon_hours=max(
                (r.horizon_hours for r in results if r.horizon_hours is not None), default=None
            ),
        )

    def _run_array_inference(
        self,
        client: mqtt.Client,
        array_name: str,
        array_cfg: ArrayConfig,
        forecast_rows: list[ForecastRow],
    ) -> CycleResult:
        """Run inference and publish the forecast for a single array.

        Args:
            client: Connected paho MQTT client.
            array_name: The array's key from the ``arrays`` map.
            array_cfg: Configuration for the array to predict and publish.
            forecast_rows: Forecast snapshot steps fetched this cycle.

        Returns:
            ``horizon_hours`` is the number of hourly forecast steps published,
            or ``None`` if there was no forecast to publish. ``success`` is False
            if the forecast failed or is empty, and True if the array has no
            model. The log has the reason in each case.
        """
        output_topic = array_cfg.output_topic
        # PvLearnerConfig._derive_mimir_topics fills every unset output_topic
        # during validation, so None cannot occur here.
        assert output_topic is not None

        try:
            steps = predict_forecast(
                forecast_rows,
                array_cfg.model_path,
                array_cfg.metadata_path,
                peak_power_kwp=array_cfg.peak_power_kwp,
                site=self._config.site,
            )
            publish_forecast(
                client,
                output_topic,
                steps,
                signal_mimir=False,  # mimirheim signal is sent once per cycle after all arrays
                mimir_trigger_topic=None,
            )
        except ModelNotReadyError as exc:
            logger.warning(
                "Array %s: model not ready; skipping forecast publish. %s",
                array_name,
                exc,
            )
            return CycleResult()
        except Exception:
            logger.error(
                "Array %s: inference failed.\n%s",
                array_name,
                traceback.format_exc(),
            )
            return CycleResult(success=False)

        if not steps:
            logger.error(
                "Array %s: published an empty forecast, because the weather forecast "
                "of Open-Meteo has no hours with all the values needed.",
                array_name,
            )
            return CycleResult(success=False)
        logger.info(
            "Array %s: published %d forecast steps to %s.",
            array_name,
            len(steps),
            output_topic,
        )
        return CycleResult(horizon_hours=float(len(steps)))

    # ------------------------------------------------------------------
    # Main entry point
    # ------------------------------------------------------------------
    # run() is inherited from MqttDaemon. It connects the client, starts the
    # network loop, and blocks until SIGTERM/SIGINT. Startup training (for
    # arrays with no model) is triggered from _on_connect.

    def _on_shutdown(self) -> None:
        self._config_owner.clear_descriptor(self._client)


def main() -> None:
    """Parse CLI arguments, load config, and start the daemon."""
    parser = argparse.ArgumentParser(
        description=(
            "mimirheim PV ML learner — train an XGBoost PV forecast model on "
            "Open-Meteo weather history and HA data, and publish forecasts via MQTT."
        )
    )
    parser.add_argument(
        "--config",
        required=True,
        metavar="PATH",
        help="Path to the YAML configuration file.",
    )
    args = parser.parse_args()

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )

    config = load_helper_config(
        args.config,
        PvLearnerConfig,
        logger,
        owner_id=CONFIG_OWNER_ID,
        display_name=CONFIG_OWNER_DISPLAY_NAME,
        form_spec=PV_LEARNER_CONFIG_FORM_SPEC,
    )
    PvLearnerDaemon(config, Path(args.config)).run()


if __name__ == "__main__":
    main()

