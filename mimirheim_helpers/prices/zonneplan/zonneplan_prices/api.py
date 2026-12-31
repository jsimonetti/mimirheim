"""HTTP client for the Zonneplan API.

This module wraps the minimal set of Zonneplan API calls needed by the
prices helper. All calls are synchronous (using ``requests``). Authentication
state (the current access token) is held in the client instance and injected
as a Bearer token header on each authenticated request.

This module does not handle token persistence (that is token.py's job) and does
not manage the auth flow state machine (that is auth.py's job).

API base URL: https://app-api.zonneplan.nl/

Required request headers (sent on every call):

    Content-Type: application/json;charset=utf-8
    x-app-version: 5.10.1
    x-app-environment: production
"""
from __future__ import annotations

import logging

import requests

logger = logging.getLogger(__name__)

_BASE_URL = "https://app-api.zonneplan.nl"
_DEFAULT_HEADERS = {
    "Content-Type": "application/json;charset=utf-8",
    "x-app-version": "5.10.1",
    "x-app-environment": "production",
}

# HTTP statuses that mean that Zonneplan refuses the refresh token or the one-time
# password itself. OAuth 2 prescribes 400 for that (RFC 6749, section 5.2), and some
# servers send 401. Other statuses, also 403 and 404, can come from a firewall, a rate
# limit or a changed address, and prove nothing. See ADR 0004 of the helpers.
_TOKEN_REFUSED = frozenset({400, 401})


class FetchError(Exception):
    """Raised when a Zonneplan API call fails due to a network or HTTP error.

    The caller should log the error, retain the existing MQTT payload, and retry
    on the next trigger cycle. FetchError is recoverable.
    """


class AuthError(Exception):
    """Raised when Zonneplan authentication fails in an unrecoverable way.

    Examples include an expired or revoked refresh token, or an invalid email
    address. The daemon should log the error at ERROR level and wait for
    operator intervention (reconfiguration or re-authentication).
    """


class ZonneplanClient:
    """Synchronous HTTP client for the Zonneplan API.

    Args:
        access_token: Current OAuth access token, or None when not yet
            authenticated. Injected as ``Authorization: Bearer <token>`` on
            authenticated requests.
    """

    def __init__(self, access_token: str | None) -> None:
        self._access_token = access_token

    def set_access_token(self, token: str) -> None:
        """Update the access token used for authenticated requests.

        Args:
            token: The new access token string.
        """
        self._access_token = token

    def _auth_headers(self) -> dict[str, str]:
        """Return request headers including the current Bearer token.

        Returns:
            Headers dict with Authorization added to the default headers.
        """
        return {**_DEFAULT_HEADERS, "Authorization": f"Bearer {self._access_token}"}

    def request_login_email(self, email: str) -> str:
        """Send a Zonneplan login email to the given address.

        This is step 1 of the OTP auth flow. It causes Zonneplan to send the
        user an email containing an activation link. The user must click the
        link before the OTP can be exchanged for tokens.

        Args:
            email: The email address registered with the Zonneplan account.

        Returns:
            The auth-request UUID string from the response. Pass this UUID to
            :meth:`poll_activation` to check whether the user has clicked the
            link.

        Raises:
            FetchError: On any HTTP or network failure.
        """
        try:
            resp = requests.post(
                f"{_BASE_URL}/auth/request",
                json={"email": email},
                headers=_DEFAULT_HEADERS,
                timeout=15,
            )
            if resp.status_code >= 400:
                raise FetchError(
                    f"POST /auth/request returned HTTP {resp.status_code}"
                )
            return resp.json()["data"]["uuid"]
        except FetchError:
            raise
        except Exception as exc:
            raise FetchError(f"POST /auth/request failed: {exc}") from exc

    def poll_activation(self, uuid: str, email: str = "") -> dict | None:
        """Check whether the user has activated the login email.

        This is step 3 of the OTP auth flow. Call this repeatedly (with a
        short sleep between calls) after sending the login email. When the
        user clicks the activation link, Zonneplan marks the request as
        activated and provides a one-time password.

        Args:
            uuid: The auth-request UUID returned by :meth:`request_login_email`.
            email: The email address used in the original auth request. Some
                Zonneplan OTP exchanges require the same email to be supplied
                alongside the one-time password.

        Returns:
            The OAuth token dict (with ``access_token``, ``refresh_token``,
            ``token_type``, and ``expires_in``) if the user has activated, or
            None if the request is still pending.

        Raises:
            FetchError: On any HTTP or network failure, also after the click.
                The caller can try again.
            AuthError: If the user activated, but Zonneplan refuses the
                one-time password.
        """
        try:
            resp = requests.get(
                f"{_BASE_URL}/auth/request/{uuid}",
                headers=_DEFAULT_HEADERS,
                timeout=15,
            )
            if resp.status_code >= 400:
                raise FetchError(
                    f"GET /auth/request/... returned HTTP {resp.status_code}"
                )
            data = resp.json()["data"]
            if not data.get("is_activated"):
                return None
            # Activated — exchange the one-time password for OAuth tokens.
            otp = data.get("password")
            if not otp:
                # Possible after an earlier exchange of which the answer was lost.
                raise FetchError("GET /auth/request/... returned no one-time password")
            return self._exchange_otp(otp, email)
        except (AuthError, FetchError):
            raise
        except Exception as exc:
            # The text of a network error holds the URL, and with it the UUID.
            # This message is logged, so it only names the kind of error.
            raise FetchError(
                f"GET /auth/request/... failed: {type(exc).__name__}"
            ) from exc

    def _exchange_otp(self, otp: str, email: str = "") -> dict:
        """Exchange a one-time password for OAuth tokens.

        This is step 4 of the OTP auth flow, called automatically by
        :meth:`poll_activation` when the user has clicked the activation link.

        Args:
            otp: The one-time password from the activation response.
            email: The email address used in the original auth request. May be
                empty when the client has already sent the email and the OTP
                was obtained from a poll response.

        Returns:
            OAuth token dict with ``access_token``, ``refresh_token``,
            ``token_type``, and ``expires_in``.

        Raises:
            AuthError: If Zonneplan refuses the OTP: it is invalid, has expired,
                or was used by an earlier call of which the answer was lost.
            FetchError: On every other failure. The OTP may still be good.
        """
        return self._request_token(
            {"grant_type": "one_time_password", "email": email, "password": otp},
            action="exchange of the one-time password",
        )

    def refresh_token(self, refresh_token: str) -> dict:
        """Obtain a new access token using a refresh token.

        Called when the current access token has expired or is about to expire.
        The refresh token itself has a longer lifetime and typically remains
        valid across many token refreshes.

        Args:
            refresh_token: The refresh token stored in the token file.

        Returns:
            OAuth token dict with ``access_token``, ``refresh_token``,
            ``token_type``, and ``expires_in``.

        Raises:
            AuthError: If Zonneplan refuses the refresh token (see
                ``_TOKEN_REFUSED``). The caller must log in again.
            FetchError: On every other failure: no connection, a timeout, any
                other error status, or an answer without a token. It says nothing
                about the refresh token, so the caller must keep it and try again.
        """
        return self._request_token(
            {"grant_type": "refresh_token", "refresh_token": refresh_token},
            action="token refresh",
        )

    def _request_token(self, body: dict[str, str], *, action: str) -> dict:
        """Ask for a token and tell a refusal from an outage.

        The renewal of a token and the last step of a login both use this, so
        that the same rule decides for both.

        Args:
            body: The request, with a refresh token or a one-time password.
            action: What the request is for, used in the error messages.

        Returns:
            OAuth token dict with at least ``access_token`` and ``refresh_token``.

        Raises:
            AuthError: If Zonneplan refuses what ``body`` offers (see
                ``_TOKEN_REFUSED``).
            FetchError: On every other failure, which says nothing about ``body``.
        """
        # The messages below are logged. They leave out the answer and the text of
        # the exception, because either could repeat a credential.
        try:
            resp = requests.post(
                f"{_BASE_URL}/oauth/token",
                json=body,
                headers=_DEFAULT_HEADERS,
                timeout=15,
            )
        except requests.RequestException as exc:
            raise FetchError(f"The {action} failed: {type(exc).__name__}") from exc
        if resp.status_code in _TOKEN_REFUSED:
            raise AuthError(f"The {action} returned HTTP {resp.status_code}")
        if resp.status_code >= 400:
            raise FetchError(f"The {action} returned HTTP {resp.status_code}")
        try:
            token = resp.json()
        except ValueError as exc:
            raise FetchError(f"The answer to the {action} is not JSON") from exc
        if not (
            isinstance(token, dict)
            and token.get("access_token")
            and token.get("refresh_token")
        ):
            raise FetchError(f"The answer to the {action} holds no token")
        return token

    def get_consumer_prices(self, chart_name: str) -> dict:
        """Fetch a consumer price chart.

        This endpoint is scoped to the authenticated account, not to a
        specific connection — no connection UUID is needed or accepted.
        Returns the ``data`` object, which contains
        ``data["chart"]["series"]["prices"]``. The raw integer price fields
        in that list must be multiplied by 0.0000001 to convert to EUR/kWh.

        Args:
            chart_name: ``"electricity-hourly"`` or
                ``"electricity-quarter-hourly"``.

        Returns:
            The ``data`` dict from the consumer-prices response.

        Raises:
            FetchError: On HTTP or network failure.
        """
        try:
            resp = requests.get(
                f"{_BASE_URL}/api/consumer-prices/charts/{chart_name}",
                headers=self._auth_headers(),
                timeout=15,
            )
            if resp.status_code >= 400:
                raise FetchError(
                    f"GET /api/consumer-prices/charts/{chart_name} "
                    f"returned HTTP {resp.status_code}"
                )
            return resp.json()["data"]
        except FetchError:
            raise
        except Exception as exc:
            raise FetchError(
                f"GET /api/consumer-prices/charts/{chart_name} failed: {exc}"
            ) from exc
