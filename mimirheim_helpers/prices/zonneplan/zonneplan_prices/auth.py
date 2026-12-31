"""The Zonneplan login: send an email, then look for the click in the background.

``BackgroundLogin`` is used by the daemon when it has no usable access token.
Sending the email is one HTTP call in the thread of the caller. After that a
background thread asks Zonneplan every two seconds whether the user clicked the
link, until the click or until the link expires. The daemon can handle MQTT
messages and a stop signal in the meantime.

A pending login is also written to disk, so that a restart continues with the
same email instead of sending a new one. How the login proceeds:

1. No pending file: send the email, write the pending file, start looking.
2. Valid pending file, after a restart: continue looking for the time that is left.
3. Click: write the token file, delete the pending file, hand the token over.
4. The link expires, or Zonneplan keeps refusing the one-time password: delete
   the pending file and stop. The next call to ``start`` sends a new email.

This module does not know about MQTT and does not fetch prices. It writes no
token, one-time password, request ID or email address to the log.
"""
from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any, Protocol

from zonneplan_prices.api import AuthError, FetchError, ZonneplanClient
from zonneplan_prices.token import (
    delete_pending,
    is_pending_fresh,
    is_token_valid,
    load_pending,
    load_token,
    pending_seconds_left,
    save_pending,
    save_token,
)

logger = logging.getLogger(__name__)

LOGIN_THREAD_NAME = "zonneplan-login"

# Time between two polls, in seconds. Short enough to respond quickly when the
# user clicks the link, long enough not to hammer the Zonneplan API.
_POLL_INTERVAL_SECONDS = 2

# After how many refusals of the one-time password the login ends. Repeating a
# refused password until the link expires could block the account. Outages do not count.
_MAX_REFUSALS = 3

# How long a shutdown waits for the thread, in seconds. The thread notices the
# stop at once, unless it is in the middle of an HTTP call.
_STOP_TIMEOUT_SECONDS = 2


class Clock(Protocol):
    """The time as the login sees it, so that tests can replace it."""

    def monotonic(self) -> float:
        """Return a time in seconds that never goes back."""

    def wait(self, stop: threading.Event, seconds: float) -> bool:
        """Wait until ``stop`` is set or the time has passed.

        Args:
            stop: Event that ends the wait early.
            seconds: Longest time to wait.

        Returns:
            True if ``stop`` is set.
        """


class SystemClock:
    """The real time."""

    def monotonic(self) -> float:
        """Return ``time.monotonic()``."""
        return time.monotonic()

    def wait(self, stop: threading.Event, seconds: float) -> bool:
        """Wait on ``stop`` for at most ``seconds`` and return whether it is set."""
        return stop.wait(seconds)


class BackgroundLogin:
    """One login at a time, from the email to the token.

    ``resume`` and ``start`` must be called from one thread, for the daemon the
    MQTT network thread. ``stop`` may be called from another.
    """

    def __init__(
        self,
        *,
        client: ZonneplanClient,
        token_path: Path,
        pending_path: Path,
        on_login: Callable[[dict[str, Any]], None],
        clock: Clock,
    ) -> None:
        """Prepare a login without starting it.

        Args:
            client: Client for the login calls. It needs no access token.
            token_path: File to write the token to after the click.
            pending_path: File that holds the pending login.
            on_login: Called with the token after a successful login, in the
                background thread. The login counts as active until it returns.
            clock: Source of time.
        """
        self._client = client
        self._token_path = token_path
        self._pending_path = pending_path
        self._on_login = on_login
        self._clock = clock
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    @property
    def active(self) -> bool:
        """True from the start of a login until its background thread has ended."""
        return self._thread is not None and self._thread.is_alive()

    def resume(self) -> None:
        """Continue a login that was pending when the process stopped.

        Does nothing when a login is active or none was pending. Never sends an
        email.
        """
        if self.active:
            return
        token = load_token(self._token_path)
        if token is not None and is_token_valid(token):
            # The process stopped between writing the token and deleting this file.
            delete_pending(self._pending_path)
            return
        pending = self._load_valid_pending()
        if pending is not None:
            logger.info("Continuing the Zonneplan login that was pending.")
            self._look_in_background(pending)

    def start(self, email: str) -> None:
        """Send the login email, unless a login is already pending.

        Args:
            email: Address of the Zonneplan account.

        Raises:
            FetchError: If the email could not be requested.
        """
        if self.active:
            return
        pending = self._load_valid_pending()
        if pending is None:
            logger.warning("No usable Zonneplan token. Requesting a login email.")
            uuid = self._client.request_login_email(email)
            pending = save_pending(self._pending_path, uuid=uuid, email=email)
            logger.warning(
                "Login email sent. Check your inbox and click the activation link "
                "within %.0f minutes.",
                pending_seconds_left(pending) / 60,
            )
        self._look_in_background(pending)

    def stop(self) -> None:
        """End the background work for good and keep a pending login on disk."""
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=_STOP_TIMEOUT_SECONDS)

    def _load_valid_pending(self) -> dict[str, Any] | None:
        """Return the pending login from disk, and delete it if it has expired."""
        pending = load_pending(self._pending_path)
        if pending is not None and not is_pending_fresh(pending):
            logger.info("The link of an earlier Zonneplan login has expired.")
            delete_pending(self._pending_path)
            return None
        return pending

    def _look_in_background(self, pending: dict[str, Any]) -> None:
        """Start the background thread for ``pending``, unless ``stop`` was called."""
        if self._stop.is_set():
            return
        # The deadline is fixed here on a clock that never goes back. A correction
        # of the system time can then not make the thread run on.
        deadline = self._clock.monotonic() + pending_seconds_left(pending)
        self._thread = threading.Thread(
            target=self._run,
            args=(pending, deadline),
            name=LOGIN_THREAD_NAME,
            daemon=True,
        )
        self._thread.start()

    def _run(self, pending: dict[str, Any], deadline: float) -> None:
        """Body of the background thread: wait for the click and finish the login."""
        try:
            token = self._wait_for_click(pending, deadline)
            if token is None:
                return
            save_token(self._token_path, token)
            delete_pending(self._pending_path)
            logger.info("Zonneplan activation confirmed. The token is saved.")
            if not self._stop.is_set():
                self._on_login(token)
        except Exception:
            # Nothing above this frame would log the error. The pending file is
            # still there if the token was not saved, so a trigger can continue.
            logger.exception("The Zonneplan login stopped because of an unexpected error.")

    def _wait_for_click(
        self, pending: dict[str, Any], deadline: float
    ) -> dict[str, Any] | None:
        """Poll until the click, the deadline, a refused password or ``stop``.

        Args:
            pending: The pending login, as written by ``save_pending``.
            deadline: Time on ``Clock.monotonic`` at which the link expires.

        Returns:
            The token after a click, otherwise None.
        """
        refusals = 0
        failing = False
        while (seconds_left := deadline - self._clock.monotonic()) > 0:
            try:
                token = self._client.poll_activation(pending["uuid"], pending["email"])
            except FetchError as exc:
                # An outage must not cost the user a new email, before or after the
                # click. If the answer to an exchange was lost, the password may be
                # used up. Zonneplan then refuses it, or the link expires here.
                # Only the first failure in a row is logged, not one every two seconds.
                if not failing:
                    logger.warning(
                        "Could not complete the Zonneplan login, will keep trying: %s", exc
                    )
                failing = True
            except AuthError as exc:
                refusals += 1
                logger.warning("Zonneplan did not return a token: %s", exc)
                if refusals == _MAX_REFUSALS:
                    self._give_up("Zonneplan refused the login after the click.")
                    return None
            else:
                failing = False
                if token is not None:
                    return token
            if self._clock.wait(self._stop, min(_POLL_INTERVAL_SECONDS, seconds_left)):
                return None
        self._give_up("The Zonneplan login link expired before the login was complete.")
        return None

    def _give_up(self, reason: str) -> None:
        """Delete the pending login and tell the user what happens next."""
        delete_pending(self._pending_path)
        logger.warning("%s The next trigger sends a new email.", reason)
