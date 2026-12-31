"""Base classes for mimirheim helper daemons.

Two classes are provided:

``MqttDaemon``
    Pure MQTT lifecycle base: paho client construction, connection, signal
    handling, and clean shutdown.  Subclasses override ``_on_connect``,
    ``_on_disconnect``, and ``_on_message`` to add behaviour.  Also provides
    ``_publish_stats`` for publishing per-cycle JSON statistics to a configured
    MQTT topic.  Use this when the daemon is event-driven rather than
    trigger-driven (e.g. the reporter, or ``PvLearnerDaemon`` which has two
    independent trigger topics).

``HelperDaemon(MqttDaemon)``
    Extends ``MqttDaemon`` with the trigger-based cycle pattern used by all
    data-input helpers (nordpool, zonneplan, baseload-*, pv-fetcher):

    - Subscription to the tool's trigger topic and ``homeassistant/status``.
    - Retain guard (broker-replayed messages are ignored).
    - 5-second trigger debounce.
    - Optional rate-limit suppression: ``_run_cycle`` may return a ``datetime``
      to suppress all further triggers until that UTC time has passed.
    - HA MQTT discovery publication on connect and on HA birth message.

    Subclasses implement a single method: ``_run_cycle(client)``.
"""
from __future__ import annotations

import abc
import json
import logging
import random
import signal
import ssl
import sys
import threading
import time
from collections.abc import Callable
from datetime import datetime, timezone
from typing import Any

import paho.mqtt.client as mqtt

from helper_common.config import HomeAssistantConfig, MqttConfig
from helper_common.cycle import CycleResult
from helper_common.discovery import (
    POWER_FORECAST_ATTRIBUTES_TEMPLATE,
    publish_trigger_discovery,
)

logger = logging.getLogger(__name__)

# Home Assistant publishes "online" retained to this topic on startup and on
# MQTT integration reload. Subscribing allows the daemon to re-publish its
# discovery payload so HA restores the trigger button without a full restart.
_HA_STATUS_TOPIC = "homeassistant/status"

# How often run() checks a Config Owner's restart_requested event while
# waiting for a shutdown signal. A Restart Request arrives over MQTT, not as
# an OS signal (ADR-0012), so there is nothing to interrupt a plain
# stop_event.wait() with; this bounds how long a Restart Request can sit
# unnoticed to a small, human-imperceptible delay.
_RESTART_POLL_INTERVAL_S = 0.5


class MqttDaemon:
    """MQTT lifecycle base class for mimirheim helper daemons.

    Provides paho client construction, connection management, signal handling,
    and clean shutdown.  Subclasses override ``_on_connect``, ``_on_disconnect``,
    and ``_on_message`` to add their own MQTT behaviour.

    Deliberately concrete rather than abstract. Every callback has a working
    default, so there is nothing a subclass is obliged to implement and an
    ``abc.ABC`` declaration with no abstract methods would enforce nothing
    while implying otherwise. ``HelperDaemon`` below is abstract for real: it
    requires ``_run_cycle``.

    The config object must have a ``.mqtt`` attribute of type ``MqttConfig``.
    """

    def __init__(self, config: Any) -> None:
        """Initialise with a validated config object.

        Args:
            config: Validated tool configuration.  Must have a ``.mqtt``
                attribute of type ``MqttConfig``.
        """
        self._config = config
        # Derive the logger name from the package that defines the subclass.
        # When run via `python -m baseload_static`, __module__ is "__main__".
        # sys.modules["__main__"].__spec__.name is "baseload_static.__main__";
        # we take only the package part (before the first dot) so the logger
        # is named "baseload_static" rather than "baseload_static.__main__".
        # Fall back to the class name for direct-script invocations.
        _module = self.__class__.__module__
        if _module == "__main__":
            _spec = getattr(sys.modules.get("__main__"), "__spec__", None)
            if _spec is not None:
                _module = _spec.name.split(".")[0]
            else:
                _module = type(self).__name__
        self._logger = logging.getLogger(_module)
        self._client = self._build_client()

    # ------------------------------------------------------------------
    # Public entry point
    # ------------------------------------------------------------------

    def run(self) -> None:
        """Connect to the broker and run until SIGTERM, SIGINT, or a Restart Request.

        Connects the paho client, starts the network loop in a background
        thread, then blocks on a stop event. On signal, stops the loop and
        disconnects cleanly. A subclass that stores its
        ``helper_common.config_owner.ConfigOwnerSupport`` as
        ``self._config_owner`` (the convention every helper daemon uses)
        also shuts down when a Restart Request is acknowledged on that
        object's ``restart_requested`` event (ADR-0012) — there is no OS
        signal for that, only a message on this daemon's own MQTT
        connection, so it is polled alongside the stop event rather than
        waited on directly.
        """
        cfg: MqttConfig = self._config.mqtt
        stop_event = threading.Event()

        def _shutdown(signum: int, frame: object) -> None:
            self._logger.info("Signal %d received; shutting down.", signum)
            stop_event.set()

        signal.signal(signal.SIGTERM, _shutdown)
        signal.signal(signal.SIGINT, _shutdown)

        self._client.connect(cfg.host, cfg.port)
        self._client.loop_start()

        self._logger.info(
            "%s started. Connecting to %s:%d.",
            self.__class__.__name__,
            cfg.host,
            cfg.port,
        )

        config_owner = getattr(self, "_config_owner", None)
        if config_owner is None:
            stop_event.wait()
        else:
            while not stop_event.is_set():
                if config_owner.restart_requested.is_set():
                    self._logger.info("Restart requested; shutting down.")
                    stop_event.set()
                    break
                stop_event.wait(timeout=_RESTART_POLL_INTERVAL_S)

        self._on_shutdown()
        self._client.loop_stop()
        self._client.disconnect()
        self._logger.info("%s shut down cleanly.", self.__class__.__name__)

    # ------------------------------------------------------------------
    # Private helpers
    # ------------------------------------------------------------------

    def _build_client(self) -> mqtt.Client:
        """Construct and configure the paho client."""
        cfg: MqttConfig = self._config.mqtt
        client = mqtt.Client(
            mqtt.CallbackAPIVersion.VERSION2,
            client_id=cfg.client_id,
        )
        if cfg.tls:
            cert_reqs = ssl.CERT_NONE if cfg.tls_allow_insecure else ssl.CERT_REQUIRED
            client.tls_set(cert_reqs=cert_reqs)
            if cfg.tls_allow_insecure:
                client.tls_insecure_set(True)
        if cfg.username is not None:
            client.username_pw_set(cfg.username, cfg.password)
        client.on_connect = self._on_connect
        client.on_disconnect = self._on_disconnect
        client.on_message = self._on_message
        return client

    def _on_connect(
        self,
        client: mqtt.Client,
        userdata: Any,
        flags: Any,
        reason_code: Any,
        properties: Any,
    ) -> None:
        """Log the outcome of a connection attempt.

        Subclasses override this to subscribe to their topics and publish
        discovery, and call ``super()._on_connect(...)`` first so that a
        refused connection is reported before they act on it.

        Args:
            client: The paho client that connected.
            userdata: Unused; part of the paho callback signature.
            flags: Connect flags from the broker. Unused.
            reason_code: A paho ``ReasonCode``. ``is_failure`` is True when the
                broker refused the connection.
            properties: MQTT v5 properties. Unused on v3.1.1 connections.
        """
        if reason_code.is_failure:
            self._logger.error("MQTT connect failed: %s", reason_code)
            return
        cfg: MqttConfig = self._config.mqtt
        self._logger.info("Connected to %s:%d.", cfg.host, cfg.port)

    def _on_disconnect(
        self,
        client: mqtt.Client,
        userdata: Any,
        disconnect_flags: Any,
        reason_code: Any,
        properties: Any,
    ) -> None:
        """Warn when the broker connection drops unexpectedly.

        A clean disconnect during shutdown is silent. Anything else is logged,
        because paho reconnects on its own and the gap would otherwise leave no
        trace.

        Args:
            client: The paho client that disconnected.
            userdata: Unused; part of the paho callback signature.
            disconnect_flags: Disconnect flags from paho. Unused.
            reason_code: A paho ``ReasonCode`` describing why the connection
                ended.
            properties: MQTT v5 properties. Unused on v3.1.1 connections.
        """
        if reason_code != 0:
            self._logger.warning(
                "MQTT disconnected unexpectedly (reason_code=%s); reconnecting.",
                reason_code,
            )

    def _on_message(
        self,
        client: mqtt.Client,
        userdata: Any,
        message: Any,
    ) -> None:
        """Handle an incoming message. No-op unless a subclass overrides it.

        A daemon that only publishes (the static baseload helper, for example)
        subscribes to nothing and never needs this.

        Args:
            client: The paho client that received the message.
            userdata: Unused; part of the paho callback signature.
            message: The paho ``MQTTMessage``.
        """

    def _on_shutdown(self) -> None:
        """Hook called once, after the stop signal but before the network loop stops.

        No-op by default. A subclass that needs to publish something before
        the connection closes (e.g. a Config Owner clearing its retained
        Descriptor; see ``helper_common.config_owner.ConfigOwnerSupport``)
        overrides this. It runs before ``loop_stop()``/``disconnect()``,
        while the network thread is still running, so a publish issued here
        has a chance of reaching the broker.
        """

    def _publish_stats(
        self,
        start_ts: datetime,
        duration_s: float,
        result: CycleResult,
        *,
        topic: str | None = None,
    ) -> None:
        """Publish a per-cycle statistics payload to ``stats_topic``.

        Called after every completed cycle (success or exception). The payload
        is a retained QoS-1 JSON message suitable for consumption by HA
        MQTT sensors published via ``publish_trigger_discovery``.

        Does nothing if there is no topic to publish to.

        Args:
            start_ts: UTC datetime at which the cycle started. Used as the
                ``ts`` field in the payload.
            duration_s: Wall-clock seconds elapsed during the cycle.
            result: The ``CycleResult`` returned (or constructed on exception).
                Provides ``success``, ``horizon_hours``, ``exit_code``, and
                ``exit_message`` fields.
            topic: Topic for a daemon with more than one kind of run. Defaults
                to ``config.stats_topic``, which may be absent or ``None``.
        """
        stats_topic: str | None = topic or getattr(self._config, "stats_topic", None)
        if stats_topic is None:
            return
        payload = {
            "ts": start_ts.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "success": result.success,
            "duration_s": duration_s,
            "horizon_hours": result.horizon_hours,
            "exit_code": result.exit_code,
            "exit_message": result.exit_message,
        }
        self._client.publish(stats_topic, json.dumps(payload), qos=1, retain=True)
        self._logger.debug("Published stats to %s.", stats_topic)


class HelperDaemon(MqttDaemon, abc.ABC):
    """Abstract base class for trigger-based mimirheim helper daemons.

    Extends ``MqttDaemon`` with the trigger-based cycle pattern used by all
    data-input helpers (nordpool, zonneplan, baseload-*, pv-fetcher):

    - Subscription to the tool's trigger topic and ``homeassistant/status``.
    - Retain guard (broker-replayed messages are ignored).
    - 5-second trigger debounce.
    - Optional rate-limit suppression: ``_run_cycle`` may return a
      ``CycleResult`` with ``suppress_until`` set to a future UTC datetime,
      which suppresses all further triggers until that time has passed.
    - Per-cycle stats publication to ``stats_topic`` when configured.
    - HA MQTT discovery publication on connect and on HA birth message.

    Subclasses must define a class-level ``TOOL_NAME`` string.  This is used
    as the HA entity ``unique_id`` and ``object_id``, and should be stable
    across releases (changing it creates a duplicate entity in HA).

    Example::

        class NordpoolDaemon(HelperDaemon):
            TOOL_NAME = "nordpool_prices"

            def _run_cycle(self, client: mqtt.Client) -> CycleResult | None:
                steps = asyncio.run(fetch_prices(...))
                publish_prices(client, ...)
                return None

    A subclass that needs to suppress further triggers after a rate-limit
    response (e.g. pv_fetcher hitting forecast.solar's 429 limit) returns a
    ``CycleResult`` with ``suppress_until`` set::

        def _run_cycle(self, client: mqtt.Client) -> CycleResult | None:
            try:
                result = fetch(...)
            except RatelimitError as exc:
                return CycleResult(suppress_until=exc.reset_at)
            publish(client, result)
            return None

    Attributes:
        TOOL_NAME: Stable snake_case identifier for this tool.
        FORECAST_VALUE_TEMPLATE: Jinja2 value_template for the forecast sensor
            state. Defaults to the first ``kw`` field (power-type helpers).
            Override in price-type subclasses.
        FORECAST_UNIT: ``unit_of_measurement`` for the forecast sensor.
            Defaults to ``"kW"``.
        FORECAST_DEVICE_CLASS: HA ``device_class`` for the forecast sensor.
            Defaults to ``"power"``. Override to ``None`` for price sensors.
        FORECAST_ATTRIBUTES_TEMPLATE: Jinja2 template for the HA
            ``json_attributes_template`` field of the forecast sensor.
            Reshapes and rounds the raw broker payload for HA display only.
            Defaults to ``POWER_FORECAST_ATTRIBUTES_TEMPLATE``. Override
            with ``PRICE_FORECAST_ATTRIBUTES_TEMPLATE`` in price-type subclasses.
    """

    TOOL_NAME: str  # must be overridden in each subclass
    FORECAST_VALUE_TEMPLATE: str = "{{ value_json[0].kw | default(0) | round(3) }}"
    FORECAST_UNIT: str = "kW"
    FORECAST_DEVICE_CLASS: str | None = "power"
    FORECAST_ATTRIBUTES_TEMPLATE: str = POWER_FORECAST_ATTRIBUTES_TEMPLATE

    def __init__(self, config: Any) -> None:
        self._last_trigger_at: float | None = None
        self._ratelimit_until: datetime | None = None
        super().__init__(config)

    # ------------------------------------------------------------------
    # Abstract interface
    # ------------------------------------------------------------------

    @abc.abstractmethod
    def _run_cycle(self, client: mqtt.Client) -> CycleResult | None:
        """Execute one fetch-and-publish cycle.

        Called each time a non-retained, non-debounced, non-rate-limited
        message arrives on the trigger topic.

        Unhandled exceptions are caught by the base class, which constructs a
        ``CycleResult(success=False)`` on behalf of the subclass. Subclasses
        should therefore not catch broad exceptions; let specific ones propagate
        so the base class records the failure correctly.

        Args:
            client: The connected paho MQTT client. Use it to publish results.

        Returns:
            ``None`` on success with no rate-limit suppression required.
            A ``CycleResult`` to report horizon length, or to set
            ``suppress_until`` when an external API returns a rate-limit
            response. The base class stores ``suppress_until`` and checks it
            automatically on the next trigger.
        """

    # ------------------------------------------------------------------
    # Private helpers
    # ------------------------------------------------------------------

    def _ha_config(self) -> HomeAssistantConfig | None:
        """Return the HA discovery config if present and enabled."""
        ha = getattr(self._config, "ha_discovery", None)
        if ha is not None and ha.enabled:
            return ha
        return None

    def _tool_label(self) -> str:
        """Return the display label for this tool."""
        ha = getattr(self._config, "ha_discovery", None)
        if ha is not None and ha.device_name:
            return ha.device_name
        return self.TOOL_NAME.replace("_", " ").title()

    def _publish_discovery(self) -> None:
        """Publish the HA discovery payload for this tool if discovery is enabled.

        Publishes the button entity and, when ``stats_topic`` is configured,
        the four stats sensor entities. Any previously published discovery
        topics that are no longer active (e.g. sensors from a config where
        ``stats_topic`` has since been removed) are deleted unconditionally.
        """
        ha = self._ha_config()
        if ha is None:
            return
        publish_trigger_discovery(
            self._client,
            tool_name=self.TOOL_NAME,
            tool_label=self._tool_label(),
            trigger_topic=self._config.trigger_topic,
            stats_topic=getattr(self._config, "stats_topic", None),
            forecast_sensor=ha.forecast_sensor,
            output_topic=getattr(self._config, "output_topic", None),
            forecast_value_template=self.FORECAST_VALUE_TEMPLATE,
            forecast_unit=self.FORECAST_UNIT,
            forecast_device_class=self.FORECAST_DEVICE_CLASS,
            forecast_attributes_template=self.FORECAST_ATTRIBUTES_TEMPLATE,
            discovery_prefix=ha.discovery_prefix,
        )

    def _on_connect(
        self,
        client: mqtt.Client,
        userdata: Any,
        flags: Any,
        reason_code: Any,
        properties: Any,
    ) -> None:
        super()._on_connect(client, userdata, flags, reason_code, properties)
        if reason_code != 0:
            return
        client.subscribe(self._config.trigger_topic, qos=1)
        # Subscribe to HA birth message so discovery can be re-published when
        # HA restarts or reloads its MQTT integration.
        client.subscribe(_HA_STATUS_TOPIC, qos=1)
        self._publish_discovery()

    def _on_message(
        self,
        client: mqtt.Client,
        userdata: Any,
        message: Any,
    ) -> None:
        topic = message.topic

        # HA birth message: HA publishes "online" retained here on startup or
        # MQTT reload. This check must come BEFORE the retain guard because
        # the birth message itself is retained.
        if topic == _HA_STATUS_TOPIC:
            if message.payload == b"online":
                delay = random.uniform(1.0, 5.0)
                self._logger.info(
                    "Received HA birth message; will re-publish discovery in %.1f s.",
                    delay,
                )
                threading.Timer(delay, self._publish_discovery).start()
            return

        # Retained messages are broker-replayed on every subscribe. A retained
        # trigger represents a past request, not a new one.
        if message.retain:
            self._logger.debug("Ignoring retained message on %r.", topic)
            return

        # Rate-limit suppression: when _run_cycle returns a datetime, all
        # triggers are dropped until that UTC time has passed. This is used by
        # tools that call external APIs with request quotas (e.g. forecast.solar).
        now = datetime.now(tz=timezone.utc)
        if self._ratelimit_until is not None and now < self._ratelimit_until:
            self._logger.debug(
                "Rate limit active until %s UTC; ignoring trigger.",
                self._ratelimit_until.strftime("%H:%M:%S"),
            )
            return

        now_mono = time.monotonic()
        if (
            self._last_trigger_at is not None
            and now_mono - self._last_trigger_at < 5.0
        ):
            self._logger.debug(
                "Trigger debounced (%.1f s since last).",
                now_mono - self._last_trigger_at,
            )
            return

        self._last_trigger_at = now_mono
        self._logger.info("Trigger received on %r.", topic)
        self._run_and_report(lambda: self._run_cycle(client), now_mono)

    def _run_and_report(
        self, cycle: Callable[[], CycleResult | None], start_mono: float
    ) -> None:
        """Run one cycle, log what it raises and publish its statistics.

        ``_on_message`` uses this for every accepted trigger. A subclass that
        starts a run of its own, without a trigger, calls it as well, so that
        the run is reported in the same way.

        Args:
            cycle: The work to do. Its result is used as that of ``_run_cycle``.
            start_mono: ``time.monotonic()`` at the start of the run.
        """
        stats_topic: str | None = getattr(self._config, "stats_topic", None)
        start_ts = datetime.now(tz=timezone.utc)
        try:
            result: CycleResult | None = cycle()
        except Exception:
            # An unhandled exception here would propagate into the thread of
            # the caller, usually the paho network thread, and kill it. That
            # would take down the whole daemon.
            # Log the full traceback and continue running so the next trigger
            # can still be processed.
            self._logger.exception(
                "Unhandled exception in _run_cycle — daemon continues."
            )
            result = CycleResult(success=False)
        if stats_topic is not None:
            duration_s = time.monotonic() - start_mono
            self._publish_stats(start_ts, duration_s, result or CycleResult())
        if result is not None:
            self._ratelimit_until = result.suppress_until
        else:
            self._ratelimit_until = None



