"""Retrying HTTP session shared by the helpers that call Open-Meteo.

Open-Meteo's free API answers a share of requests with ``503 The service is
overloaded``, and a retry a few seconds later usually succeeds. This module
provides ``RetryingSession``, a stand-in for ``aiohttp.ClientSession`` that
retries transient failures per request and spaces consecutive requests apart,
plus the constants that tune it and the rate-limit back-off its callers apply.

The module imports ``aiohttp``, which is not a core mimirheim dependency. It is
imported only by helpers whose extra installs ``aiohttp``; ``helper_common``
itself never imports it, so the core install does not need it.

What this module does not do:
- It does not create or close the underlying ``aiohttp.ClientSession``. The
  caller owns it.
- It does not retry or raise on a rate-limit (429) response. The caller maps
  that to its own error and applies ``RATELIMIT_BACKOFF``.
- It does not define the callers' error types or parse successful responses.
"""

from __future__ import annotations

import asyncio
import json
import logging
import random
from datetime import timedelta
from typing import Any

from aiohttp import ClientConnectionError, ClientResponse, ClientSession
from aiohttp import ClientError as AiohttpClientError

logger = logging.getLogger("helper_common.open_meteo_http")

# How long to stay quiet after a rate-limit response. Open-Meteo does not
# report when the limit resets, so this is a fixed back-off rather than a value
# read from the response. Its free tier allows several thousand calls a day,
# well beyond what a half-hourly fetch of a handful of arrays consumes, so this
# path exists for a misconfigured trigger rather than for normal operation.
RATELIMIT_BACKOFF = timedelta(minutes=15)

# Statuses Open-Meteo returns when it is overloaded or a gateway hiccups. Its
# free API answers a share of requests with 503 "The service is overloaded",
# and a retry a few seconds later usually succeeds. 429 is deliberately absent:
# a rate limit is handled by RATELIMIT_BACKOFF, and retrying it would make it worse.
TRANSIENT_STATUSES = frozenset({502, 503, 504})

# Total attempts per request, the first included. With RETRY_BASE_DELAY_S the
# waits are roughly 2, 4 and 8 seconds, so a request gives up after about 15 s.
REQUEST_ATTEMPTS = 4

# The first retry waits this long, each further retry twice as long, plus up to
# one base delay of random jitter so concurrent clients do not retry in step.
RETRY_BASE_DELAY_S = 2.0

# Gap between consecutive requests through one session. Back-to-back requests
# were measured to hit 503 noticeably more often than requests a second apart.
REQUEST_SPACING_S = 1.0

# Indirection so tests can skip the waits without patching asyncio globally.
_sleep = asyncio.sleep


class RetryingSession:
    """A stand-in for ``aiohttp.ClientSession`` that retries transient failures.

    Implements only ``request()`` and delegates to a real session. A response
    with a status in ``TRANSIENT_STATUSES``, a connection error and a timeout
    are retried with exponential backoff. Every other response is returned
    untouched so the caller's own status mapping still applies, including 429.

    When the attempts run out, the last response is returned (or the last
    exception re-raised), and the caller reports it exactly as it would have
    without the retry.

    Args:
        session: The real session that sends the requests. The caller owns it
            and closes it.
    """

    def __init__(self, session: ClientSession) -> None:
        self._session = session
        self._sent_any = False

    async def request(self, method: str, url: str, **kwargs: Any) -> ClientResponse:
        """Send one request, retrying it on a transient failure.

        Args:
            method: HTTP method.
            url: Absolute request URL.
            **kwargs: Passed through to ``aiohttp.ClientSession.request``.

        Returns:
            The first non-transient response, or the last transient one when
            every attempt failed.

        Raises:
            aiohttp.ClientConnectionError: If the last attempt failed to connect.
            TimeoutError: If the last attempt timed out.
        """
        if self._sent_any:
            await _sleep(REQUEST_SPACING_S)
        self._sent_any = True

        for attempt in range(1, REQUEST_ATTEMPTS + 1):
            last_attempt = attempt == REQUEST_ATTEMPTS
            try:
                response = await self._session.request(method, url, **kwargs)
            except (ClientConnectionError, TimeoutError) as exc:
                if last_attempt:
                    raise
                problem = f"{type(exc).__name__}: {exc}"
            else:
                if response.status not in TRANSIENT_STATUSES:
                    return response
                problem = f"HTTP {response.status} ({await _reason(response)})"
                if last_attempt:
                    logger.warning(
                        "Open-Meteo returned %s; giving up after %d attempts",
                        problem,
                        REQUEST_ATTEMPTS,
                    )
                    return response
                response.release()

            delay = RETRY_BASE_DELAY_S * 2 ** (attempt - 1)
            delay += random.uniform(0.0, RETRY_BASE_DELAY_S)
            logger.warning(
                "Open-Meteo returned %s; retrying in %.1f s (attempt %d of %d)",
                problem,
                delay,
                attempt + 1,
                REQUEST_ATTEMPTS,
            )
            await _sleep(delay)

        # The loop always returns or raises on its last iteration.
        raise AssertionError("unreachable")


async def _reason(response: ClientResponse) -> str:
    """Return the ``reason`` Open-Meteo puts in an error body, or the raw body.

    Args:
        response: An error response whose body has not been read yet.

    Returns:
        The ``reason`` field of the JSON body, the body text truncated to 200
        characters when it is not that shape, or a placeholder when the body
        cannot be read.
    """
    try:
        text = await response.text()
    except (AiohttpClientError, TimeoutError, UnicodeDecodeError):
        # A failure here must not escape: it would abort the request instead
        # of letting the transient status be retried.
        return "body unreadable"
    try:
        body = json.loads(text)
    except ValueError:
        return text[:200]
    if isinstance(body, dict) and isinstance(body.get("reason"), str):
        return body["reason"]
    return text[:200]
