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
    solve. This matches the concurrency model described in ADR 0015.

This module imports from ``mimirheim.core`` and ``mimirheim.config`` but never from
``mimirheim.io``.
"""

import logging
import threading
from datetime import UTC, datetime
from typing import Any

from mimirheim.config.schema import EvConfig, MimirheimConfig
from mimirheim.core.battery_care import is_newer, is_older, track_full_charge
from mimirheim.devices.ev import reachable_soc_kwh
from mimirheim.core.bundle import BatteryInputs, EvInputs, PriceStep, SolveBundle
from mimirheim.core.device_inputs import Received, input_topics, read_inputs
from mimirheim.core.forecast import (
    compute_horizon_steps,
    compute_price_horizon_steps,
    find_gaps,
    floor_to_15min,
    merge_price_sources,
)
from mimirheim.core.steps import STEP, STEP_HOURS, first_step_from, last_step_by

logger = logging.getLogger("mimirheim.readiness")


def _total(series: dict[str, list[float]], steps: int) -> list[float]:
    """Return the sum per step of the forecasts of several devices."""
    total = [0.0] * steps
    for values in series.values():
        for t, value in enumerate(values):
            total[t] += value
    return total


def _deliverable_kwh(
    config: EvConfig, car: EvInputs, deadline: datetime, solve_start: datetime
) -> float:
    """Return the highest charge that the car can have when it leaves.

    Args:
        config: The configuration of the charger.
        car: The current charge and the earliest start of charging.
        deadline: When the car leaves.
        solve_start: The start of the first step.
    """
    # Negative when no step ends before the deadline. Then nothing beyond the
    # current charge is deliverable.
    last_step = last_step_by(deadline, solve_start)
    first_step = 0
    if car.window_earliest is not None:
        first_step = first_step_from(car.window_earliest, solve_start)
    # This follows the charge limits of the solver in each step: the taper and
    # the minimum power.
    reachable = reachable_soc_kwh(config, car.soc_kwh, last_step - first_step + 1, STEP_HOURS)
    return min(config.capacity_kwh, reachable)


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
        _current_strategy: The currently active strategy string.
        _strategy_topic: MQTT topic for strategy updates.
        _config: Static system configuration.
        _min_horizon_steps: Minimum steps (from config) to attempt a solve.
        _warn_below_steps: Steps threshold below which a warning is logged.
        _max_gap_hours: Gap threshold for internal forecast gap warnings.
    """

    def __init__(self, config: MimirheimConfig) -> None:
        """Initialise the readiness tracker.

        Derives all topic sets and coverage thresholds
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

        # Which topics a device has, and what a solve needs of them, is in
        # core/device_inputs.py. No limit applies to the age of a value: the
        # retained message on the broker is the authoritative current value.
        # Price topics are tracked separately (self._prices_topics): they use
        # union coverage and partial-source tolerance, while the forecasts of
        # devices are all required and limit the horizon together.
        self._sensor_topics: set[str] = set()
        self._forecast_topics: set[str] = set()
        for device_input in input_topics(config):
            if device_input.need == "value":
                self._sensor_topics.add(device_input.topic)
            elif device_input.need == "coverage":
                self._forecast_topics.add(device_input.topic)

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

    def committed_starts(self) -> dict[str, datetime]:
        """Return the start that the automation published, per appliance that has one.

        The solve loop reads this after a solve. A start that was published in the
        meantime is not in the bundle, and the recommendation it follows must stay.
        The start can be of a run that has ended.
        """
        with self._lock:
            return {
                name: self._entries[load.topic_committed_start_time][0]
                for name, load in self._config.deferrable_loads.items()
                if load.topic_committed_start_time in self._entries
            }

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
            horizon_end = solve_start + n_steps * STEP
            self._check_gaps(solve_start, horizon_end)

            # Merge and resample prices from every configured price topic
            # that has published, highest confidence per step wins.
            price_sources = self._price_sources_locked()
            horizon_prices, horizon_export_prices, horizon_confidence = merge_price_sources(
                price_sources, solve_start, n_steps
            )

            inputs = read_inputs(self._config, Received(self._entries, solve_start, n_steps))
            self._add_full_charge_history(inputs.get("battery_inputs", {}))
            self._clamp_departure_targets(inputs.get("ev_inputs", {}), solve_start)

            return SolveBundle(
                strategy=self._current_strategy,
                solve_time_utc=solve_start,
                triggered_at_utc=now,
                horizon_prices=horizon_prices,
                horizon_export_prices=horizon_export_prices,
                horizon_confidence=horizon_confidence,
                # Each device has its own series in the bundle, and the solver
                # uses those. The totals are for dump files and their readers.
                pv_forecast=_total(inputs.get("pv_forecasts", {}), n_steps),
                base_load_forecast=_total(inputs.get("static_load_forecasts", {}), n_steps),
                **inputs,
            )

    # ------------------------------------------------------------------
    # Private helpers
    # ------------------------------------------------------------------

    def _add_full_charge_history(self, batteries: dict[str, BatteryInputs]) -> None:
        """Add what the periodic full charge knows of each battery to its inputs.

        Must only be called when ``_lock`` is already held.

        Args:
            batteries: The inputs by battery name. The entries are replaced.
        """
        for name, battery in batteries.items():
            batteries[name] = battery.model_copy(
                update={
                    "last_full_utc": self._last_full_utc.get(name),
                    "care_since_utc": self._care_since_utc.get(name),
                }
            )

    def _clamp_departure_targets(self, cars: dict[str, EvInputs], solve_start: datetime) -> None:
        """Lower each departure target to what the charger can deliver in time.

        A target that is out of reach, or whose last bit the minimum power of the
        charger cannot fill, would make the whole solve infeasible. This is done
        here and not in the device model, so that the solver receives a target it
        can meet. Other hard constraints, such as the import limit of the grid,
        are not considered: those still make the solve infeasible, by design.

        Args:
            cars: The inputs by charger name. An entry with a lower target is
                replaced.
            solve_start: The start of the first step.
        """
        for name, car in cars.items():
            if car.target_soc_kwh is None or car.window_latest is None:
                continue
            config = self._config.ev_chargers[name]
            deliverable = _deliverable_kwh(config, car, car.window_latest, solve_start)
            if car.target_soc_kwh > deliverable:
                logger.warning(
                    "EV %s: departure target %.2f kWh is not "
                    "deliverable by %s (reachable: %.2f kWh "
                    "from %.2f kWh); clamping to the "
                    "deliverable energy.",
                    name,
                    car.target_soc_kwh,
                    car.window_latest,
                    deliverable,
                    car.soc_kwh,
                )
                cars[name] = car.model_copy(update={"target_soc_kwh": deliverable})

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

