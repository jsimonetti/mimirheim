"""ReadinessState — per-topic freshness tracking and SolveBundle assembly.

This module tracks the latest validated input for each expected MQTT topic and
assembles a complete ``SolveBundle`` when all required inputs are present and
sufficiently covered.

``ReadinessState`` is the bridge between the MQTT IO layer (which receives raw
messages and calls ``update()``) and the solver core (which calls ``snapshot()``
to get a validated bundle). The IO layer and the solver core never communicate
directly; they share only the ``ReadinessState`` instance.

Readiness model:

    **Live sensor readings** (battery SOC, EV SOC, plug state):
        Presence-only check. A reading blocks the solve only if it has never
        been received. Once a value is stored it remains valid indefinitely;
        the most recently published retained message is always authoritative.
        This relies on MQTT retain: mimirheim reads the stored value on (re)connect
        so there is no startup gap, and the broker-side retained message is the
        single source of truth for current hardware state.

    **Forecast series** (prices, PV generation, base load):
        Coverage-based freshness. The message receipt time is irrelevant
        (day-ahead prices published hours ago are still valid). Instead,
        ``ReadinessState`` checks whether the stored timestamped data series
        collectively cover at least ``readiness.min_horizon_hours`` of future
        steps from the current solve start. If they do not, the solve is
        blocked. On short but non-zero coverage a warning is logged.

The trigger topic ``{prefix}/input/trigger`` drives solves. When a message
arrives on the trigger topic and readiness is met, a ``SolveBundle`` is placed
on ``solve_queue``. Data topic messages update stored values but never directly
trigger a solve. This decouples data ingestion from solve scheduling.

Thread safety:
    All public methods acquire ``_lock`` before touching shared state. The lock
    is held only long enough to update or read ``_entries`` — never during a
    solve. This matches the concurrency model described in
    ``IMPLEMENTATION_DETAILS §11``.

This module imports from ``mimirheim.core`` and ``mimirheim.config`` but never from
``mimirheim.io``.
"""

import logging
import math
import threading
from datetime import UTC, datetime, timedelta
from typing import Any

from mimirheim.config.schema import MimirheimConfig
from mimirheim.core.battery_care import is_newer, is_older, track_full_charge
from mimirheim.core.stored_energy import (
    efficiency_minima,
    max_discharge_kw,
    starting_pool_kwh,
)
from mimirheim.devices.ev import max_charge_energy_kwh
from mimirheim.core.bundle import (
    BatteryInputs,
    CombiHeatPumpInputs,
    DeferrableWindow,
    EvInputs,
    HybridInverterInputs,
    PowerForecastStep,
    PriceStep,
    SolveBundle,
    SpaceHeatingInputs,
    ThermalBoilerInputs,
)
from mimirheim.core.forecast import (
    compute_horizon_steps,
    compute_price_horizon_steps,
    find_gaps,
    floor_to_15min,
    merge_price_sources,
    resample_power,
)

logger = logging.getLogger("mimirheim.readiness")


class ReadinessState:
    """Tracks per-topic freshness and assembles ``SolveBundle`` when ready.

    One instance lives for the lifetime of the mimirheim process. The MQTT
    ``on_message`` callback calls ``update()`` on every incoming message; the
    trigger-topic handler calls ``snapshot()`` to obtain a ready bundle.

    Forecast topics use coverage-based readiness: the stored
    ``list[PriceStep]`` or ``list[PowerForecastStep]`` must collectively cover
    at least ``config.readiness.min_horizon_hours`` of future steps. Live
    sensor topics use presence-only readiness: the solving is blocked only if
    no value has ever been received on the topic.

    Price topics are a special case of coverage-based readiness: mimirheim
    accepts more than one (``config.inputs.prices``), and treats them as
    alternatives to be merged rather than a set that must all be present.
    Horizon coverage for price topics is computed by union (the longest
    covering source wins) rather than by intersection (see
    ``compute_price_horizon_steps``), and a price topic that has never
    published does not block readiness as long as the topics that have
    published clear ``min_horizon_hours`` between them. PV and load topics
    keep the original all-required, intersection-based semantics.

    Attributes:
        _lock: Threading lock protecting all instance state.
        _entries: Maps MQTT topic → (validated_input, received_at).
        _sensor_topics: Set of sensor topics that must have been received at
            least once before a solve is permitted.
        _forecast_topics: Set of PV/load topics that carry timestamped
            forecast series and are required (intersection-based coverage).
            Price topics are tracked separately in ``_prices_topics``.
        _prices_topics: Topic strings for horizon prices, in priority order.
        _pv_topics: PV forecast topic per array, keyed by device name.
        _load_topics: Static-load forecast topic per static_loads device name.
        _current_strategy: The currently active strategy string.
        _strategy_topic: MQTT topic for strategy updates.
        _config: Static system configuration.
        _min_horizon_steps: Minimum steps (from config) to attempt a solve.
        _warn_below_steps: Steps threshold below which a warning is logged.
        _max_gap_hours: Gap threshold for internal forecast gap warnings.
    """

    def __init__(self, config: MimirheimConfig) -> None:
        """Initialise the readiness tracker.

        Derives all topic sets, staleness windows, and coverage thresholds
        from the device configuration.

        Args:
            config: Static system configuration loaded at startup.
        """
        self._lock = threading.Lock()
        self._entries: dict[str, tuple[Any, datetime]] = {}
        self._current_strategy: str = "minimize_cost"
        self._config = config

        prefix = config.mqtt.topic_prefix
        self._strategy_topic = f"{prefix}/input/strategy"
        self._prices_topics: list[str] = config.inputs.prices or [f"{prefix}/input/prices"]

        # Convert hours → 15-min step counts.
        self._min_horizon_steps = max(1, int(config.readiness.min_horizon_hours * 4))
        self._warn_below_steps = int(config.readiness.warn_below_hours * 4)
        self._max_gap_hours = config.readiness.max_gap_hours

        # Sensor topics: presence-only check. These must have been received at
        # least once before a solve is permitted. No staleness window is applied;
        # the broker's retained message is the authoritative current value.
        self._sensor_topics: set[str] = set()
        for bat_cfg in config.batteries.values():
            if bat_cfg.inputs is not None:
                self._sensor_topics.add(bat_cfg.inputs.soc.topic)

        # Full-charge policy (see core/battery_care.py). Two lookups: from a
        # battery's SOC topic, so an arriving reading can be checked against
        # the threshold as it lands, and from its status topic, so the retained
        # payload republished by mimirheim itself seeds the timestamp on
        # startup. The status topic is deliberately NOT a sensor topic: a fresh
        # installation has no retained value, and waiting for one would block
        # every solve forever.
        self._battery_soc_owner: dict[str, str] = {}
        self._battery_care_owner: dict[str, str] = {}
        self._last_full_utc: dict[str, datetime] = {}
        self._care_since_utc: dict[str, datetime] = {}
        # Full charges seen live in this process, as opposed to timestamps
        # restored from the broker. Only these mean "the battery just finished
        # a balance charge", which is what lets the publisher clear the derived
        # status fields; a retained history correction must not do that.
        self._observed_full_utc: dict[str, datetime] = {}
        # Start of the current unbroken run of SOC readings at or above the
        # full-charge threshold, per battery. This is the measured hold: a
        # full charge is recorded only once the run has lasted hold_hours.
        # Memory only, by design -- a restart mid-hold costs one extra hold,
        # which is cheaper than a second retained field to keep honest.
        self._above_since_utc: dict[str, datetime] = {}
        for name, bat_cfg in config.batteries.items():
            if not bat_cfg.soc_ratchet.enabled:
                continue
            if bat_cfg.inputs is not None:
                self._battery_soc_owner[bat_cfg.inputs.soc.topic] = name
            if bat_cfg.outputs.soc_ratchet is not None:
                self._battery_care_owner[bat_cfg.outputs.soc_ratchet] = name

        # Grid-origin energy (stored grid energy tax refund): deliberately NOT a
        # sensor topic. A missing or unusable reading only empties the starting
        # pool (no credit for energy already stored); blocking would stop all
        # battery planning whenever the external counter is down.
        self._grid_origin_topics: dict[str, str] = {
            name: bat_cfg.inputs.grid_origin_energy
            for name, bat_cfg in config.batteries.items()
            if bat_cfg.stored_energy_tax_refund
            and bat_cfg.inputs is not None
            and bat_cfg.inputs.grid_origin_energy is not None
        }

        for ev_cfg in config.ev_chargers.values():
            if ev_cfg.inputs is not None:
                self._sensor_topics.add(ev_cfg.inputs.soc.topic)
                self._sensor_topics.add(ev_cfg.inputs.plugged_in_topic)

        # Hybrid inverter SOC (plan 24): presence-only sensor check.
        # The PV forecast topic is also presence-gated; it is resampled in snapshot().
        for hi_cfg in config.hybrid_inverters.values():
            if hi_cfg.inputs is not None:
                self._sensor_topics.add(hi_cfg.inputs.soc.topic)
            # PV forecast is always required whenever the device is in the config.
            self._sensor_topics.add(hi_cfg.topic_pv_forecast)

        # Thermal boiler current temperature (plan 25): presence-only sensor check.
        for tb_cfg in config.thermal_boilers.values():
            if tb_cfg.inputs is not None:
                self._sensor_topics.add(tb_cfg.inputs.topic_current_temp)

        # Space heating demand (plan 26): presence-only sensor check.
        # When BTM is also configured, the indoor temp and outdoor forecast
        # topics are also required.
        for sh_cfg in config.space_heating_hps.values():
            if sh_cfg.inputs is not None:
                self._sensor_topics.add(sh_cfg.inputs.topic_heat_needed_kwh)
            if (
                sh_cfg.building_thermal is not None
                and sh_cfg.building_thermal.inputs is not None
            ):
                self._sensor_topics.add(sh_cfg.building_thermal.inputs.topic_current_indoor_temp_c)
                self._sensor_topics.add(sh_cfg.building_thermal.inputs.topic_outdoor_temp_forecast_c)

        # Combi HP temp + SH demand (plan 27): presence-only sensor checks.
        # When BTM is also configured, the indoor temp and outdoor forecast
        # topics are also required.
        for chp_cfg in config.combi_heat_pumps.values():
            if chp_cfg.inputs is not None:
                self._sensor_topics.add(chp_cfg.inputs.topic_current_temp)
                self._sensor_topics.add(chp_cfg.inputs.topic_heat_needed_kwh)
            if (
                chp_cfg.building_thermal is not None
                and chp_cfg.building_thermal.inputs is not None
            ):
                self._sensor_topics.add(chp_cfg.building_thermal.inputs.topic_current_indoor_temp_c)
                self._sensor_topics.add(
                    chp_cfg.building_thermal.inputs.topic_outdoor_temp_forecast_c
                )

        # Forecast topics: coverage-based readiness.
        self._pv_topics: dict[str, str] = {
            name: cfg.topic_forecast for name, cfg in config.pv_arrays.items()
        }
        self._load_topics: dict[str, str] = {
            name: cfg.topic_forecast for name, cfg in config.static_loads.items()
        }
        # Price topics are tracked separately (self._prices_topics): they use
        # union coverage and partial-source tolerance, unlike PV/load topics
        # which remain all-required and intersection-based.
        self._forecast_topics: set[str] = set(self._pv_topics.values()) | set(self._load_topics.values())

        # Deferrable load topics: window endpoints and optional start_time.
        # None of these block readiness — all are optional inputs.
        # _start_time_topics maps start_time topic → device name so snapshot()
        # can populate deferrable_start_times without iterating config again.
        self._start_time_topics: dict[str, str] = {}  # topic → device name
        for name, dl_cfg in config.deferrable_loads.items():
            if dl_cfg.topic_committed_start_time is not None:
                self._start_time_topics[dl_cfg.topic_committed_start_time] = name

    def update(self, topic: str, validated_input: Any) -> None:
        """Record a fresh validated input for the given topic. Thread-safe.

        For the strategy topic, ``validated_input`` is a string (the strategy
        name) and it is stored separately rather than in ``_entries``.

        For all other topics, ``validated_input`` is a type-specific object:

        - Prices topic → ``list[PriceStep]``
        - Battery SOC topic → ``float`` (kWh)
        - EV SOC topic → ``float`` (kWh)
        - EV plug state topic → ``bool``
        - PV forecast topic → ``list[PowerForecastStep]``
        - Static load forecast topic → ``list[PowerForecastStep]``
        - Deferrable window earliest topic → ``datetime``
        - Deferrable window latest topic → ``datetime``
        - Deferrable start_time topic → ``datetime``

        Every SOC value arrives here already expressed in kWh. When
        ``SocTopicConfig.unit`` is ``"percent"`` the topic handler built by
        ``MqttClient._build_topic_handlers`` converts the reading using the
        device capacity before calling this method. That is the single
        conversion site for all device classes; ``snapshot()`` must not convert
        again.

        The ``received_at`` timestamp is recorded at the time ``update()`` is
        called. For forecast topics this is used only for diagnostics; readiness
        is determined by the data timestamps, not the receive time.

        Args:
            topic: The MQTT topic that the message arrived on.
            validated_input: The already-validated input value.
        """
        with self._lock:
            if topic == self._strategy_topic:
                self._current_strategy = validated_input
                return
            self._entries[topic] = (validated_input, datetime.now(UTC))
            self._observe_battery_care_locked(topic, validated_input)

    def _observe_battery_care_locked(self, topic: str, validated_input: Any) -> None:
        """Maintain the last-measured-full timestamp for the full-charge policy.

        Called for every message, under the lock, because the observation has
        to happen when the reading arrives rather than when the next solve runs.
        A battery can peak between two solves — SOC readings arrive every minute
        or two, solves every fifteen — and a peak that is not recorded when it
        happens is a balance charge the policy will demand all over again.

        Two topics matter:

        - A battery SOC topic: the value is already in kWh by the time it
          reaches here, so it can be compared against the threshold directly.
          Only a measurement can reset the policy; nothing the solver planned
          is consulted.
        - A battery status topic: mimirheim publishes it retained and the
          broker replays it on connect, which is how the timestamp survives a
          restart. It is merged rather than seeded: the retained message and
          the first SOC reading race on every connect, so a strictly newer
          retained timestamp does replace what is held, while an older or
          equal one is discarded. That is what keeps a replayed message from
          overwriting a fresher observation made since startup.

        Args:
            topic: The MQTT topic the message arrived on.
            validated_input: The already-validated value for that topic.
        """
        name = self._battery_soc_owner.get(topic)
        if name is not None:
            cfg = self._config.batteries[name]
            # The first reading starts the clock for a battery with no history,
            # so the policy has a baseline to measure the interval from. Set
            # once and never moved: refreshing it on every reading would keep
            # the deadline permanently one interval away.
            self._care_since_utc.setdefault(name, datetime.now(UTC))
            # One reading at the top is a touch. The reset needs the SOC to
            # have stayed there for hold_hours, so the run is threaded from
            # reading to reading and only its completion counts.
            above_since, observed = track_full_charge(
                config=cfg.soc_ratchet,
                capacity_kwh=cfg.capacity_kwh,
                soc_kwh=validated_input,
                now=datetime.now(UTC),
                above_since_utc=self._above_since_utc.get(name),
            )
            if above_since is None:
                self._above_since_utc.pop(name, None)
            else:
                self._above_since_utc[name] = above_since
            if observed is not None:
                self._last_full_utc[name] = observed
                self._observed_full_utc[name] = observed
            return

        name = self._battery_care_owner.get(topic)
        if name is not None and validated_input is not None:
            last_full, care_since = validated_input
            # Not setdefault, in either direction: the retained message and the
            # first SOC reading race on every connect, and the MQTT handlers
            # are registered SOC-first, so a plain "first writer wins" would
            # usually discard the persisted values. For the last full charge
            # the later timestamp is the true one; for the baseline it is the
            # earlier, since restarting the process does not restart the
            # interval the battery has been waiting through.
            #
            # A timestamp in the future is not a full charge that has not
            # happened yet, it is a clock that disagrees — the publisher's and
            # ours. It has to be dropped here rather than merged, because
            # "later wins" would then make it permanent: no real measurement
            # can ever beat it, so the policy would sit dormant until the
            # fictional time passed, and the retained topic would keep handing
            # the same value back after every restart.
            now = datetime.now(UTC)
            if last_full is not None and last_full > now:
                logger.warning(
                    "Battery %s: retained last_full_utc %s is in the future; "
                    "ignoring it as clock skew.",
                    name,
                    last_full.isoformat(),
                )
                last_full = None
            if care_since is not None and care_since > now:
                logger.warning(
                    "Battery %s: retained care_since_utc %s is in the future; "
                    "ignoring it as clock skew.",
                    name,
                    care_since.isoformat(),
                )
                care_since = None

            if is_newer(last_full, self._last_full_utc.get(name)):
                self._last_full_utc[name] = last_full
            if is_older(care_since, self._care_since_utc.get(name)):
                self._care_since_utc[name] = care_since

    def battery_care_observations(self) -> dict[str, datetime]:
        """Return full charges observed live in this process, per battery.

        The solve loop hands these to the publisher so that a full charge
        observed while the solver was running is still what reaches the
        retained topic. Reading the snapshot instead would publish whatever was
        true when the solve started, which on a slow solve moves the broker's
        record backwards.

        Deliberately excludes timestamps restored from the broker. A retained
        value arriving late is history, not an event: treating it as one would
        have the publisher report a battery as freshly balanced when it is
        still months overdue.

        Returns:
            A copy of the map, keyed by battery name. Empty when no battery
            enables the policy or none has been seen full since startup.
        """
        with self._lock:
            return dict(self._observed_full_utc)

    def battery_care_history(self) -> dict[str, datetime]:
        """Return the best known last-full timestamp per battery, live or restored.

        Passed to the publisher alongside the live observations so that a
        retained correction arriving during a solve is not republished over by
        the older value the snapshot carried — the retained topic is the
        policy's only durable store, so losing a correction there loses it for
        good. Unlike an observation this is history: it moves the timestamp
        without implying the battery has just been balanced.

        Returns:
            A copy of the map, keyed by battery name.
        """
        with self._lock:
            return dict(self._last_full_utc)

    def battery_care_baselines(self) -> dict[str, datetime]:
        """Return the earliest known policy baseline per battery.

        Published alongside the observations for the same reason: a retained
        baseline that arrives during a solve is a correction the result cannot
        know about, and republishing the snapshot's later value over it would
        lose the interval the battery has already been waiting through.

        Returns:
            A copy of the map, keyed by battery name.
        """
        with self._lock:
            return dict(self._care_since_utc)

    def is_ready(self) -> bool:
        """Return True if all required inputs are present and forecast coverage is sufficient.

        Two checks are performed:

        1. **Sensor presence**: every battery SOC, EV SOC, and plug state topic
           must have been received at least once since startup. The age of the
           reading is not checked; the most recently retained value is always
           used.
        2. **Forecast coverage**: the stored price, PV, and load series must
           jointly cover at least ``config.readiness.min_horizon_hours`` of
           future 15-minute steps from the current solve start.

        Returns:
            True only if both conditions are met.
        """
        with self._lock:
            return self._is_ready_locked()

    def not_ready_reason(self) -> str:
        """Return a human-readable explanation of why readiness is not met.

        Intended for diagnostic logging and status topic publishing when
        ``is_ready()`` returns False. If the state happens to be ready at the
        time of the call, returns an empty string.

        Returns:
            A string describing the first blocking condition found, or an
            empty string if the state is ready.
        """
        with self._lock:
            missing = [t for t in self._sensor_topics if self._entries.get(t) is None]
            if missing:
                return (
                    f"Waiting for first message on {len(missing)} sensor topic(s): "
                    + ", ".join(sorted(missing))
                )
            now = datetime.now(UTC)
            available = self._compute_horizon_steps(now)
            if available < self._min_horizon_steps:
                solve_start = floor_to_15min(now)
                empty_topics = [
                    t
                    for t in sorted(self._forecast_topics | set(self._prices_topics))
                    if self._entries.get(t) is None
                    or compute_horizon_steps(
                        solve_start, self._entries[t][0]
                    ) == 0
                ]
                detail = (
                    f" Empty or expired forecast topic(s): {', '.join(empty_topics)}."
                    if empty_topics
                    else ""
                )
                return (
                    f"Forecast horizon too short: {available} steps available "
                    f"({available / 4:.1f} h), need {self._min_horizon_steps} "
                    f"({self._min_horizon_steps / 4:.1f} h).{detail}"
                )
            return ""

    def _grid_origin_pool_locked(
        self, name: str, soc_kwh: float, slot_start: datetime, now: datetime
    ) -> float | None:
        """Return the starting grid-origin pool for one battery, or None.

        None for batteries without the stored grid energy tax refund. For
        flagged batteries the stored reading (or its absence) is converted by
        ``starting_pool_kwh``; any reduction is logged here, outside the solver.

        Args:
            name: Battery name.
            soc_kwh: Measured state of charge in kWh.
            slot_start: Start of the solve slot (UTC).
            now: Current time (UTC).

        Returns:
            Starting pool in kWh, or None when the refund is not enabled.
        """
        topic = self._grid_origin_topics.get(name)
        if topic is None:
            return None
        cfg = self._config.batteries[name]
        entry = self._entries.get(topic)
        _, eta_d = efficiency_minima(cfg)
        pool, reason = starting_pool_kwh(
            entry[0] if entry is not None else None,
            slot_start_utc=slot_start,
            now_utc=now,
            soc_kwh=soc_kwh,
            max_discharge_kw=max_discharge_kw(cfg),
            eta_discharge_min=eta_d,
        )
        if reason is not None:
            logger.warning(
                "Battery %r grid-origin energy reading %s; starting pool %.3f kWh.",
                name,
                reason,
                pool,
            )
        return pool

    def snapshot(self) -> SolveBundle:
        """Assemble and return a SolveBundle from the current state.

        Must be called only when ``is_ready()`` is True. The caller is
        responsible for checking readiness before calling this method.

        Computes the available horizon (number of 15-minute steps) from the
        joint coverage of all forecast series, resamples each series to that
        grid, and assembles the ``SolveBundle``. Both prices and power
        forecasts are resampled with a hold-previous step function, so an
        intermediate gap is filled by carrying the last known value forward
        rather than by interpolating across it. A gap wider than
        ``max_gap_hours`` is logged as a warning.

        Returns:
            A ``SolveBundle`` with flat resampled arrays for the available
            horizon.

        Raises:
            RuntimeError: If called when ``is_ready()`` is False.
        """
        with self._lock:
            if not self._is_ready_locked():
                raise RuntimeError(
                    "ReadinessState.snapshot() called when not ready. "
                    "Call is_ready() before snapshot()."
                )

            now = datetime.now(UTC)
            solve_start = floor_to_15min(now)
            n_steps = self._compute_horizon_steps(now)

            if n_steps < self._warn_below_steps:
                logger.warning(
                    "Short forecast horizon: %d steps (%.1f hours). "
                    "Warn threshold is %d steps (%.1f hours). "
                    "Solve will proceed with reduced horizon.",
                    n_steps,
                    n_steps / 4,
                    self._warn_below_steps,
                    self._warn_below_steps / 4,
                )

            # Check and warn about internal gaps in each forecast series.
            horizon_end = solve_start + n_steps * timedelta(minutes=15)
            self._check_gaps(solve_start, horizon_end)

            # Merge and resample prices from every configured price topic
            # that has published, highest confidence per step wins.
            price_sources = self._price_sources_locked()
            horizon_prices, horizon_export_prices, horizon_confidence = merge_price_sources(
                price_sources, solve_start, n_steps
            )

            # Resample PV forecast per array. Each PvDevice receives its own
            # series, and the naive-cost baseline is built from the same
            # per-array series; the summed series is kept for dump-file
            # compatibility and its consumers. Summing into a single series
            # and handing it to every device would count PV once per array
            # in the power balance.
            pv_forecast = [0.0] * n_steps
            pv_forecasts: dict[str, list[float]] = {}
            for pv_name, topic in self._pv_topics.items():
                entry = self._entries.get(topic)
                if entry is not None:
                    pv_steps: list[PowerForecastStep] = entry[0]
                    series = resample_power(pv_steps, solve_start, n_steps)
                    pv_forecasts[pv_name] = series
                    for t, v in enumerate(series):
                        pv_forecast[t] += v

            # Resample each static load, keep its own series for the power
            # balance, and sum them for the naive-cost baseline and dumps.
            base_load_forecast = [0.0] * n_steps
            static_load_forecasts: dict[str, list[float]] = {}
            for load_name, topic in self._load_topics.items():
                entry = self._entries.get(topic)
                if entry is not None:
                    load_steps: list[PowerForecastStep] = entry[0]
                    series = resample_power(load_steps, solve_start, n_steps)
                    static_load_forecasts[load_name] = series
                    for t, v in enumerate(series):
                        base_load_forecast[t] += v

            # Battery inputs: assemble BatteryInputs from stored float.
            battery_inputs: dict[str, BatteryInputs] = {}
            for name, cfg in self._config.batteries.items():
                if cfg.inputs is not None:
                    entry = self._entries.get(cfg.inputs.soc.topic)
                    if entry is not None:
                        soc_kwh, _ = entry
                        battery_inputs[name] = BatteryInputs(
                            soc_kwh=soc_kwh,
                            last_full_utc=self._last_full_utc.get(name),
                            care_since_utc=self._care_since_utc.get(name),
                            grid_origin_kwh=self._grid_origin_pool_locked(
                                name, soc_kwh, solve_start, now
                            ),
                        )

            # EV inputs: combine the parsed EV state (SOC + optional
            # departure target) with the plug bool into EvInputs.
            ev_inputs: dict[str, EvInputs] = {}
            for name, cfg in self._config.ev_chargers.items():
                if cfg.inputs is not None:
                    soc_entry = self._entries.get(cfg.inputs.soc.topic)
                    plug_entry = self._entries.get(cfg.inputs.plugged_in_topic)
                    if soc_entry is not None and plug_entry is not None:
                        ev_state, _ = soc_entry
                        available, _ = plug_entry
                        # Deliverability clamp: a departure target beyond what
                        # the charger can physically deliver by the deadline
                        # would make the whole solve infeasible. Clamping here
                        # (not in the device model, since build_and_solve is
                        # pure and must not log) preserves intent as far as
                        # physics allows — other hard constraints (e.g. grid
                        # import capacity) are NOT absorbed and still surface
                        # as infeasible by design. Step arithmetic mirrors
                        # devices.ev._datetime_to_step/_deadline_to_step.
                        target_kwh = ev_state.target_soc_kwh
                        if (
                            target_kwh is not None
                            and ev_state.window_latest is not None
                        ):
                            cfg_ev = self._config.ev_chargers[name]
                            delta_h = (
                                ev_state.window_latest - solve_start
                            ).total_seconds() / 3600.0
                            # Mirrors devices.ev._deadline_to_step: the last
                            # step ENDING at or before the deadline.
                            # May be negative: no step ends by the deadline,
                            # so nothing beyond the current SOC is deliverable
                            # (chargeable_steps floors at 0 below).
                            window_step = int(delta_h / 0.25 + 1e-9) - 1
                            # Mirrors devices.ev._earliest_to_step: the first
                            # step STARTING at or after window_earliest.
                            # Deliverable energy counts only steps permitted
                            # by both window endpoints.
                            earliest_step = 0
                            if ev_state.window_earliest is not None:
                                delta_e = (
                                    ev_state.window_earliest - solve_start
                                ).total_seconds() / 3600.0
                                earliest_step = max(
                                    0, math.ceil(delta_e / 0.25 - 1e-9)
                                )
                            chargeable_steps = max(
                                0, window_step - earliest_step + 1
                            )
                            # Same per-step bound as the solver, stepped
                            # from start-of-step SOC (derate-aware).
                            deliverable = ev_state.soc
                            for _ in range(chargeable_steps):
                                deliverable = min(
                                    cfg_ev.capacity_kwh,
                                    deliverable
                                    + max_charge_energy_kwh(
                                        cfg_ev, deliverable, 0.25
                                    ),
                                )
                            deliverable = min(cfg_ev.capacity_kwh, deliverable)
                            if target_kwh > deliverable:
                                logger.warning(
                                    "EV %s: departure target %.2f kWh is not "
                                    "deliverable by %s (reachable: %.2f kWh "
                                    "from %.2f kWh); clamping to the "
                                    "deliverable energy.",
                                    name,
                                    target_kwh,
                                    ev_state.window_latest,
                                    deliverable,
                                    ev_state.soc,
                                )
                                target_kwh = deliverable
                        ev_inputs[name] = EvInputs(
                            soc_kwh=ev_state.soc,
                            available=available,
                            target_soc_kwh=target_kwh,
                            window_earliest=ev_state.window_earliest,
                            window_latest=ev_state.window_latest,
                        )

            # Deferrable windows: include only loads that have both endpoints.
            deferrable_windows: dict[str, DeferrableWindow] = {}
            for name, cfg in self._config.deferrable_loads.items():
                earliest_entry = self._entries.get(cfg.topic_window_earliest)
                latest_entry = self._entries.get(cfg.topic_window_latest)
                if earliest_entry is not None and latest_entry is not None:
                    deferrable_windows[name] = DeferrableWindow(
                        earliest=earliest_entry[0],
                        latest=latest_entry[0],
                    )

            # Deferrable start times: present when the automation has published
            # the actual start datetime for a running load.
            deferrable_start_times: dict[str, datetime] = {}
            for topic, name in self._start_time_topics.items():
                entry = self._entries.get(topic)
                if entry is not None:
                    deferrable_start_times[name] = entry[0]

            # Hybrid inverter inputs (plan 24): SOC + per-device PV forecast.
            hybrid_inverter_inputs: dict[str, HybridInverterInputs] = {}
            for name, cfg in self._config.hybrid_inverters.items():
                pv_entry = self._entries.get(cfg.topic_pv_forecast)
                if pv_entry is None:
                    continue
                pv_steps: list[PowerForecastStep] = pv_entry[0]
                pv_forecast_kw = resample_power(pv_steps, solve_start, n_steps)

                # Stored SOC values are already in kWh. The topic handler built
                # by MqttClient applies the percent-to-kWh conversion before
                # calling update(), so converting again here would divide the
                # value by the capacity a second time. Batteries and EVs below
                # rely on the same single conversion site.
                soc_kwh = 0.0
                if cfg.inputs is not None:
                    soc_entry = self._entries.get(cfg.inputs.soc.topic)
                    if soc_entry is not None:
                        soc_kwh = soc_entry[0]

                hybrid_inverter_inputs[name] = HybridInverterInputs(
                    soc_kwh=soc_kwh,
                    pv_forecast_kw=pv_forecast_kw,
                )

            # Thermal boiler inputs (plan 25): current tank temperature.
            thermal_boiler_inputs: dict[str, ThermalBoilerInputs] = {}
            for name, cfg in self._config.thermal_boilers.items():
                if cfg.inputs is None:
                    continue
                temp_entry = self._entries.get(cfg.inputs.topic_current_temp)
                if temp_entry is None:
                    continue
                thermal_boiler_inputs[name] = ThermalBoilerInputs(
                    current_temp_c=temp_entry[0],
                )

            # Space heating inputs (plan 26): demand + optional BTM fields.
            space_heating_inputs: dict[str, SpaceHeatingInputs] = {}
            for name, cfg in self._config.space_heating_hps.items():
                if cfg.inputs is None:
                    continue
                demand_entry = self._entries.get(cfg.inputs.topic_heat_needed_kwh)
                if demand_entry is None:
                    continue
                heat_needed_kwh: float = demand_entry[0]

                current_indoor_temp_c: float | None = None
                outdoor_temp_forecast_c: list[float] | None = None
                if (
                    cfg.building_thermal is not None
                    and cfg.building_thermal.inputs is not None
                ):
                    btm_in = cfg.building_thermal.inputs
                    indoor_entry = self._entries.get(btm_in.topic_current_indoor_temp_c)
                    outdoor_entry = self._entries.get(btm_in.topic_outdoor_temp_forecast_c)
                    if indoor_entry is not None:
                        current_indoor_temp_c = indoor_entry[0]
                    if outdoor_entry is not None:
                        outdoor_temp_forecast_c = outdoor_entry[0]

                space_heating_inputs[name] = SpaceHeatingInputs(
                    heat_needed_kwh=heat_needed_kwh,
                    current_indoor_temp_c=current_indoor_temp_c,
                    outdoor_temp_forecast_c=outdoor_temp_forecast_c,
                )

            # Combi HP inputs (plan 27): DHW temp + SH demand + optional BTM fields.
            combi_hp_inputs: dict[str, CombiHeatPumpInputs] = {}
            for name, cfg in self._config.combi_heat_pumps.items():
                if cfg.inputs is None:
                    continue
                temp_entry = self._entries.get(cfg.inputs.topic_current_temp)
                sh_demand_entry = self._entries.get(cfg.inputs.topic_heat_needed_kwh)
                if temp_entry is None or sh_demand_entry is None:
                    continue

                current_indoor_temp_c_chp: float | None = None
                outdoor_temp_forecast_c_chp: list[float] | None = None
                if (
                    cfg.building_thermal is not None
                    and cfg.building_thermal.inputs is not None
                ):
                    btm_in = cfg.building_thermal.inputs
                    indoor_entry = self._entries.get(btm_in.topic_current_indoor_temp_c)
                    outdoor_entry = self._entries.get(btm_in.topic_outdoor_temp_forecast_c)
                    if indoor_entry is not None:
                        current_indoor_temp_c_chp = indoor_entry[0]
                    if outdoor_entry is not None:
                        outdoor_temp_forecast_c_chp = outdoor_entry[0]

                combi_hp_inputs[name] = CombiHeatPumpInputs(
                    current_temp_c=temp_entry[0],
                    heat_needed_kwh=sh_demand_entry[0],
                    current_indoor_temp_c=current_indoor_temp_c_chp,
                    outdoor_temp_forecast_c=outdoor_temp_forecast_c_chp,
                )

            return SolveBundle(
                strategy=self._current_strategy,
                solve_time_utc=solve_start,
                triggered_at_utc=now,
                horizon_prices=horizon_prices,
                horizon_export_prices=horizon_export_prices,
                horizon_confidence=horizon_confidence,
                pv_forecast=pv_forecast,
                pv_forecasts=pv_forecasts,
                base_load_forecast=base_load_forecast,
                static_load_forecasts=static_load_forecasts,
                battery_inputs=battery_inputs,
                ev_inputs=ev_inputs,
                deferrable_windows=deferrable_windows,
                deferrable_start_times=deferrable_start_times,
                hybrid_inverter_inputs=hybrid_inverter_inputs,
                thermal_boiler_inputs=thermal_boiler_inputs,
                space_heating_inputs=space_heating_inputs,
                combi_hp_inputs=combi_hp_inputs,
            )

    # ------------------------------------------------------------------
    # Private helpers
    # ------------------------------------------------------------------

    def _is_ready_locked(self) -> bool:
        """Check readiness without acquiring the lock.

        Must only be called when ``_lock`` is already held. Checks both
        sensor presence and forecast coverage.

        Returns:
            True if all sensor topics have been received at least once and
            forecast coverage meets the minimum horizon threshold.
        """
        now = datetime.now(UTC)

        # Sensor topics: presence only — block if never received.
        for topic in self._sensor_topics:
            if self._entries.get(topic) is None:
                return False

        # Forecast topics: must cover at least min_horizon_steps.
        return self._compute_horizon_steps(now) >= self._min_horizon_steps

    def _price_sources_locked(self) -> list[list[PriceStep]]:
        """Return the PriceStep lists currently stored for the configured price topics.

        Must only be called when ``_lock`` is already held. A topic that has
        never published contributes nothing rather than blocking the whole
        list — coverage tolerates a missing price source, unlike PV/load
        topics. Order matches ``config.inputs.prices`` (config priority).
        """
        sources: list[list[PriceStep]] = []
        for topic in self._prices_topics:
            entry = self._entries.get(topic)
            if entry is not None:
                sources.append(entry[0])
        return sources

    def _compute_horizon_steps(self, now: datetime) -> int:
        """Return the number of covered 15-minute steps from solve_start.

        Must only be called when ``_lock`` is already held.

        Price topics use union coverage: the longest-reaching configured
        price source sets the price horizon, and a price topic that has never
        published does not block the solve as long as the others clear
        ``min_horizon_steps`` between them (see ``compute_price_horizon_steps``).
        PV and load topics keep the original all-required, intersection-based
        semantics: every one of them must have future data.

        When no PV arrays or static loads are configured, ``_forecast_topics``
        is empty. ``compute_horizon_steps`` called with zero series
        short-circuits to 0 by its own contract, which would wrongly zero the
        result for a battery+grid-only config — the price-only branch below
        exists to avoid that.

        Args:
            now: Current UTC time. Used to compute solve_start.

        Returns:
            Number of available 15-minute steps. Zero if price coverage is
            absent, or if any configured PV/load topic has no future data.
        """
        solve_start = floor_to_15min(now)

        price_steps = compute_price_horizon_steps(solve_start, self._price_sources_locked())
        if price_steps == 0:
            return 0

        if not self._forecast_topics:
            return price_steps

        series: list[list[Any]] = []
        for topic in self._forecast_topics:
            entry = self._entries.get(topic)
            if entry is None:
                return 0
            validated_input, _ = entry
            series.append(validated_input)

        other_steps = compute_horizon_steps(solve_start, *series)
        return min(price_steps, other_steps)

    def _check_gaps(self, solve_start: datetime, horizon_end: datetime) -> None:
        """Log warnings for any gaps exceeding max_gap_hours in forecast series.

        Must only be called when ``_lock`` is already held. Each configured
        price, PV, and load topic is still checked independently — merging
        price sources for the solver grid does not change how internal gaps
        within a single topic's own series are detected.

        Args:
            solve_start: Start of the horizon window.
            horizon_end: End of the horizon window.
        """
        for topic in self._forecast_topics | set(self._prices_topics):
            entry = self._entries.get(topic)
            if entry is None:
                continue
            validated_input, _ = entry
            gaps = find_gaps(validated_input, solve_start, horizon_end, self._max_gap_hours)
            for gap_start, gap_end in gaps:
                gap_hours = (gap_end - gap_start).total_seconds() / 3600
                logger.warning(
                    "Gap of %.1f hours in forecast topic %r from %s to %s. "
                    "The last known value is held across the gap.",
                    gap_hours,
                    topic,
                    gap_start.isoformat(),
                    gap_end.isoformat(),
                )

