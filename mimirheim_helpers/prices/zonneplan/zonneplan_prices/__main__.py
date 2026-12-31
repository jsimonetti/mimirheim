"""Entry point for the Zonneplan prices daemon.

This module implements ``ZonneplanPricesDaemon``, a subclass of ``HelperDaemon``
that fetches hourly electricity prices from the Zonneplan API on each trigger
message and publishes them retained to the configured output topic.

The base class handles all MQTT boilerplate: TLS, authentication, trigger
subscription, HA MQTT discovery, retain guard, 5-second debounce, and signal
handling. This subclass is responsible only for the Zonneplan-specific fetch,
auth, and publish logic.

On each trigger ``_run_cycle`` does the following:

1. Load the token from disk.
2. If the token has expired, attempt a refresh via the refresh token.
3. If Zonneplan refuses the refresh token (or no token exists), start
   ``BackgroundLogin``, which sends a login email. The user must click a link in
   their inbox; no CLI or exec is required. If the refresh fails for another
   reason, such as an outage, keep the token and end the cycle.
4. With a token, fetch prices and publish.

After the email the cycle ends. A background thread looks for the click until the
link expires, and then fetches and publishes the prices itself. A trigger that
arrives before that does nothing. A login that was pending at a restart continues
as soon as the daemon is connected.

``ZonneplanPricesDaemon`` also opts into the Config Service protocol via
``helper_common.config_owner.ConfigOwnerSupport``, so its configuration is
discoverable, renderable, and editable in the same running Config Editor as
mimirheim core's (config-editor-v3 ticket 06). This is additive: it changes
nothing about the fetch-and-publish behavior above.
"""
from __future__ import annotations

import argparse
import logging
from pathlib import Path
from typing import Any

import paho.mqtt.client as mqtt

from helper_common.config import load_helper_config
from helper_common.config_owner import ConfigOwnerSupport
from helper_common.cycle import CycleResult
from helper_common.daemon import HelperDaemon
from helper_common.discovery import PRICE_FORECAST_ATTRIBUTES_TEMPLATE

from zonneplan_prices.api import AuthError, FetchError, ZonneplanClient
from zonneplan_prices.auth import BackgroundLogin, Clock, SystemClock
from zonneplan_prices.config import ZonneplanPricesConfig
from zonneplan_prices.fetcher import fetch_prices
from zonneplan_prices.formspec import ZONNEPLAN_PRICES_CONFIG_FORM_SPEC
from zonneplan_prices.publisher import publish_prices
from zonneplan_prices.token import is_token_valid, load_token, save_token

# Named explicitly, not derived from __name__: this module runs as
# `python -m zonneplan_prices`, where __name__ is "__main__" and the records would
# not join the ones MqttDaemon emits under the package name.
logger = logging.getLogger("zonneplan_prices")

# Stable regardless of user configuration; the Config Editor needs a fixed
# identity for this tool across restarts and reconfiguration.
CONFIG_OWNER_ID = "zonneplan_prices"
CONFIG_OWNER_DISPLAY_NAME = "Zonneplan electricity prices"


class ZonneplanPricesDaemon(HelperDaemon):
    """Daemon that fetches Zonneplan electricity prices on demand.

    Subscribes to the configured trigger topic. On each trigger, ensures a
    valid OAuth token is available (refreshing or re-authenticating as needed),
    fetches the current hourly prices, and publishes them retained to the
    configured output topic.

    The auth flow is fully self-contained: when no token file exists the daemon
    sends a login email automatically and looks for the click in the background.
    No operator intervention beyond clicking the link is required.
    """

    TOOL_NAME = "zonneplan_prices"
    FORECAST_VALUE_TEMPLATE = "{{ value_json[0].import_eur_per_kwh | default(0) | round(4) }}"
    FORECAST_UNIT = "EUR/kWh"
    FORECAST_DEVICE_CLASS = None
    FORECAST_ATTRIBUTES_TEMPLATE = PRICE_FORECAST_ATTRIBUTES_TEMPLATE

    def __init__(
        self,
        config: ZonneplanPricesConfig,
        config_path: Path,
        *,
        clock: Clock | None = None,
    ) -> None:
        """Construct the daemon and register it as a Config Service owner.

        Args:
            config: Validated tool configuration.
            config_path: Path to the YAML file this daemon was started with;
                the target of a successful validate_and_write request.
            clock: Source of time for a pending login. Defaults to the real time.
        """
        super().__init__(config)
        self._clock = clock or SystemClock()
        self._token_path = Path(config.zonneplan.token_file)
        self._login = BackgroundLogin(
            client=ZonneplanClient(access_token=None),
            token_path=self._token_path,
            pending_path=self._token_path.with_stem(self._token_path.stem + "_pending"),
            on_login=self._run_after_login,
            clock=self._clock,
        )
        self._config_owner = ConfigOwnerSupport(
            owner_id=CONFIG_OWNER_ID,
            display_name=CONFIG_OWNER_DISPLAY_NAME,
            model=ZonneplanPricesConfig,
            form_spec=ZONNEPLAN_PRICES_CONFIG_FORM_SPEC,
            config_path=config_path,
        )
        # Must be registered before self._client.connect() (called by run()).
        self._config_owner.register_last_will(self._client)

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
        # A click after a restart must be noticed without waiting for a trigger.
        self._login.resume()

    def _on_message(self, client: mqtt.Client, userdata: Any, message: Any) -> None:
        if self._config_owner.handle_message(client, message):
            return
        super()._on_message(client, userdata, message)

    def _on_shutdown(self) -> None:
        self._config_owner.clear_descriptor(self._client)
        self._login.stop()

    def _run_after_login(self, token: dict[str, Any]) -> None:
        """Fetch and publish prices right after a login, as a run of its own.

        Runs in the background thread of the login. A paho client may publish
        from any thread, and triggers do nothing until this returns.

        Args:
            token: The token that the login returned.
        """
        self._run_and_report(
            lambda: self._fetch_and_publish(self._client, token), self._clock.monotonic()
        )

    def _run_cycle(self, client: mqtt.Client) -> CycleResult | None:
        """Fetch current Zonneplan prices and publish them.

        On auth or fetch failure the error is logged and the existing retained
        payload on the output topic is left unchanged. The daemon never crashes;
        it returns None and waits for the next trigger.

        Args:
            client: Connected paho MQTT client.

        Returns:
            CycleResult with the fetched coverage (in hours) as horizon_hours,
            or None if the cycle did not complete successfully.
        """
        if self._login.active:
            logger.warning(
                "Still waiting for Zonneplan activation. Click the link in your "
                "email. Prices follow without another trigger."
            )
            return None

        # --- Step 1: Load stored token. ---
        token = load_token(self._token_path)

        # --- Step 2: Refresh if stale. ---
        if token and not is_token_valid(token):
            logger.info("Zonneplan access token expired — attempting refresh.")
            api_client = ZonneplanClient(access_token=None)
            try:
                token = api_client.refresh_token(token["refresh_token"])
                save_token(self._token_path, token)
                logger.info("Token refreshed successfully.")
            except FetchError as exc:
                # The refresh token may still be good, so a new login would bother
                # the user for nothing. The expired access token is of no use.
                logger.warning(
                    "Could not renew the Zonneplan token: %s. Keeping the token, no "
                    "login email is sent. The next trigger tries again.",
                    exc,
                )
                return None
            except AuthError as exc:
                logger.warning(
                    "Zonneplan refused the stored token: %s. A new login is needed.", exc
                )
                token = None

        # --- Step 3: If still no valid token, start the login. ---
        if not token:
            email = self._config.zonneplan.email
            if not email:
                logger.error(
                    "No Zonneplan token found and no email address configured. "
                    "Set zonneplan.email in config.yaml to enable automatic "
                    "authentication."
                )
                return None
            self._login.start(email)
            return None

        return self._fetch_and_publish(client, token)

    def _fetch_and_publish(
        self, client: mqtt.Client, token: dict[str, Any]
    ) -> CycleResult | None:
        """Fetch the prices with a valid token and publish them.

        Args:
            client: Connected paho MQTT client.
            token: Token dict with a valid ``access_token``.

        Returns:
            CycleResult with the fetched coverage (in hours) as horizon_hours,
            or None if the fetch failed.
        """
        zp_config = self._config.zonneplan
        output_topic = self._config.output_topic or (
            f"{self._config.mimir_topic_prefix}/input/prices"
        )
        api_client = ZonneplanClient(access_token=token["access_token"])
        try:
            steps = fetch_prices(
                client=api_client,
                price_interval=zp_config.price_interval,
                import_formula=zp_config.import_formula,
                export_formula=zp_config.export_formula,
            )
        except (FetchError, AuthError):
            logger.exception(
                "Zonneplan price fetch failed — retaining existing payload on %s",
                output_topic,
            )
            return None

        publish_prices(
            client,
            output_topic,
            steps,
            signal_mimir=self._config.signal_mimir,
            mimir_trigger_topic=self._config.mimir_trigger_topic,
        )
        # Each step covers one hour in "hourly" mode or 15 minutes in
        # "quarter_hourly" mode. len(steps) alone is a step count, not hours —
        # it must be scaled by the step duration to report true horizon_hours.
        step_hours = 0.25 if zp_config.price_interval == "quarter_hourly" else 1.0
        return CycleResult(horizon_hours=len(steps) * step_hours)


def main() -> None:
    """Parse arguments, load config, and start the Zonneplan prices daemon."""
    parser = argparse.ArgumentParser(
        description="Zonneplan electricity price fetcher for mimirheim"
    )
    parser.add_argument("--config", required=True, help="Path to config.yaml")
    args = parser.parse_args()

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )

    config = load_helper_config(
        args.config,
        ZonneplanPricesConfig,
        logger,
        owner_id=CONFIG_OWNER_ID,
        display_name=CONFIG_OWNER_DISPLAY_NAME,
        form_spec=ZONNEPLAN_PRICES_CONFIG_FORM_SPEC,
    )
    ZonneplanPricesDaemon(config, Path(args.config)).run()


if __name__ == "__main__":
    main()
