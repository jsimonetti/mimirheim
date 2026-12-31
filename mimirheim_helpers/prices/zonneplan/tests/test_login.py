"""Tests for the login that continues in the background after the email.

They also cover what comes before a login: the renewal of an expired token, which
leads to an email only if Zonneplan refuses the token.

They drive ``ZonneplanPricesDaemon`` through its MQTT callbacks. A fake server
replaces the HTTP calls and a fake clock replaces the time between two polls,
so no test contacts Zonneplan or sleeps.
"""
from __future__ import annotations

import json
import logging
import threading
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from itertools import pairwise
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
import requests
from paho.mqtt.packettypes import PacketTypes
from paho.mqtt.reasoncodes import ReasonCode

from mimirheim_shared.config_service import restart_request_topic

from zonneplan_prices.__main__ import CONFIG_OWNER_ID, ZonneplanPricesDaemon
from zonneplan_prices.auth import LOGIN_THREAD_NAME, SystemClock
from zonneplan_prices.config import MqttConfig, ZonneplanApiConfig, ZonneplanPricesConfig

_TRIGGER_TOPIC = "mimir/input/tools/prices/trigger"
_PRICES_TOPIC = "mimir/input/prices"
_STATS_TOPIC = "stats/zonneplan"
_EMAIL = "someone@example.com"
_UUID = "secret-uuid"
_OTP = "secret-otp"
_ACCESS_TOKEN = "secret-access-token"
_REFRESH_TOKEN = "secret-refresh-token"
_OLD_ACCESS_TOKEN = "secret-old-access-token"
_OLD_REFRESH_TOKEN = "secret-old-refresh-token"
_NEVER = float("inf")

# A click after this many seconds was missed when the helper looked for only 30.
_LATE = 200.0
# How long the helper treats a login email as valid.
_LINK_LIFETIME = 240.0


class FakeClock:
    """A clock that stands still until ``run`` is called.

    Until then the login thread stays inside its first wait, so a test can send
    messages while the login is certainly pending. After that every wait
    returns at once and moves the time forward.
    """

    def __init__(self) -> None:
        self.seconds = 0.0
        self._running = threading.Event()

    def monotonic(self) -> float:
        return self.seconds

    def wait(self, stop: threading.Event, seconds: float) -> bool:
        assert self._running.wait(timeout=10), "the test never let the clock run"
        self.seconds += seconds
        return stop.is_set()

    def run(self) -> None:
        self._running.set()


class FakeZonneplan:
    """The part of the Zonneplan server that a login and a price fetch use."""

    def __init__(self, clock: FakeClock) -> None:
        self._clock = clock
        self.clicked_at = _NEVER
        self.emails: list[str] = []
        self.polls = 0
        self.exchanges: list[str] = []
        self.price_requests = 0
        self.failing_polls = 0
        self.exchange_answer: Callable[[], SimpleNamespace] = _token_response
        self.login_answer: Callable[[], SimpleNamespace] = lambda: _login_response(_OTP)
        self.request_times: list[float] = []
        self.renewals = 0
        self.renewal_answer: Callable[[], SimpleNamespace] = _token_response
        self.authorizations: list[str] = []
        self.during_price_request: Callable[[], None] = lambda: None

    def post(self, url: str, *, json: dict[str, str], **_: Any) -> SimpleNamespace:
        if url.endswith("/auth/request"):
            self.emails.append(json["email"])
            return _response(200, {"data": {"uuid": _UUID}})
        assert url.endswith("/oauth/token")
        if json["grant_type"] == "refresh_token":
            assert json["refresh_token"] == _OLD_REFRESH_TOKEN
            self.renewals += 1
            return self.renewal_answer()
        assert json["password"] == _OTP
        self.exchanges.append(json["email"])
        return self.exchange_answer()

    def get(self, url: str, *, headers: dict[str, str], **_: Any) -> SimpleNamespace:
        if "/auth/request/" in url:
            assert url.endswith(_UUID)
            self.polls += 1
            self.request_times.append(self._clock.seconds)
            if self.failing_polls:
                self.failing_polls -= 1
                raise ConnectionError(f"no route to {url}")
            if self._clock.seconds < self.clicked_at:
                return _response(200, {"data": {"is_activated": False}})
            return self.login_answer()
        self.price_requests += 1
        self.authorizations.append(headers["Authorization"])
        self.during_price_request()
        start = datetime.now(tz=timezone.utc)
        entry = {
            "start_date": start.isoformat(),
            "end_date": (start + timedelta(hours=1)).isoformat(),
            "price_tax_included": {"amount": 2_500_000},
            "price_tax_excluded": {"amount": 2_000_000},
        }
        return _response(200, {"data": {"chart": {"series": {"prices": [entry]}}}})


def _response(status: int, body: Any) -> SimpleNamespace:
    return SimpleNamespace(status_code=status, json=lambda: body)


def _login_response(password: str | None) -> SimpleNamespace:
    return _response(200, {"data": {"is_activated": True, "password": password}})


def _token_response() -> SimpleNamespace:
    return _response(
        200,
        {
            "access_token": _ACCESS_TOKEN,
            "refresh_token": _REFRESH_TOKEN,
            "token_type": "Bearer",
            "expires_in": 3600,
        },
    )


def _html_response(status: int) -> SimpleNamespace:
    def no_json() -> None:
        raise requests.exceptions.JSONDecodeError("Expecting value", "<html>", 0)

    return SimpleNamespace(status_code=status, json=no_json)


def _no_answer(error: type[requests.RequestException]) -> SimpleNamespace:
    # An error text that repeats the request must not reach the log.
    raise error(f"request with {_OLD_REFRESH_TOKEN}, {_OTP} and {_EMAIL} failed")


# Answers of the token call that do not prove that Zonneplan refuses anything, each
# with the reason that the log must give.
_OUTAGES = [
    pytest.param(lambda: _no_answer(requests.ConnectionError), "ConnectionError", id="offline"),
    pytest.param(lambda: _no_answer(requests.Timeout), "Timeout", id="timeout"),
    pytest.param(lambda: _response(500, {}), "HTTP 500", id="500"),
    pytest.param(lambda: _html_response(503), "HTTP 503", id="503"),
    pytest.param(lambda: _response(429, {}), "HTTP 429", id="429"),
    pytest.param(lambda: _html_response(403), "HTTP 403", id="403"),
    pytest.param(lambda: _response(404, {}), "HTTP 404", id="404"),
    pytest.param(lambda: _html_response(200), "not JSON", id="html"),
    pytest.param(lambda: _response(200, {"message": "x"}), "no token", id="json-without-token"),
    pytest.param(lambda: _response(200, []), "no token", id="json-list"),
]


class Helper:
    """The daemon under test, with the messages a broker would exchange with it."""

    def __init__(self, directory: Path, clock: FakeClock | SystemClock) -> None:
        self.token_path = directory / "token.json"
        self.pending_path = directory / "token_pending.json"
        config = ZonneplanPricesConfig(
            mqtt=MqttConfig(host="localhost", client_id="test"),
            stats_topic=_STATS_TOPIC,
            zonneplan=ZonneplanApiConfig(email=_EMAIL, token_file=str(self.token_path)),
        )
        with patch("helper_common.daemon.mqtt.Client"):
            self.daemon = ZonneplanPricesDaemon(config, directory / "config.yaml", clock=clock)
        self.client = MagicMock()
        self.client.publish.return_value.rc = 0
        self.daemon._client = self.client

    def receive(self, topic: str, payload: bytes = b"") -> None:
        message = SimpleNamespace(topic=topic, payload=payload, retain=False)
        self.daemon._on_message(self.client, None, message)

    def trigger(self) -> None:
        self.receive(_TRIGGER_TOPIC)

    def connect(self) -> None:
        accepted = ReasonCode(PacketTypes.CONNACK, "Success")
        self.daemon._on_connect(self.client, None, None, accepted, None)

    def published(self, topic: str) -> list[Any]:
        return [
            json.loads(call.args[1])
            for call in self.client.publish.call_args_list
            if call.args and call.args[0] == topic
        ]

    def write_expired_token(self) -> None:
        self.token_path.write_text(
            json.dumps(
                {
                    "access_token": _OLD_ACCESS_TOKEN,
                    "refresh_token": _OLD_REFRESH_TOKEN,
                    "token_type": "Bearer",
                    "expires_at": "2020-01-01T00:00:00+00:00",
                }
            )
        )

    def write_pending(self, age_seconds: float, email: str = _EMAIL) -> None:
        requested_at = datetime.now(tz=timezone.utc) - timedelta(seconds=age_seconds)
        self.pending_path.write_text(
            json.dumps(
                {"uuid": _UUID, "email": email, "requested_at": requested_at.isoformat()}
            )
        )


def _login_threads() -> list[threading.Thread]:
    return [t for t in threading.enumerate() if t.name == LOGIN_THREAD_NAME]


def _finish_login() -> None:
    for thread in _login_threads():
        thread.join(timeout=10)
    assert _login_threads() == []


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> FakeClock:
    clock = FakeClock()
    # The base class uses this for its trigger debounce.
    monkeypatch.setattr(
        "helper_common.daemon.time", SimpleNamespace(monotonic=clock.monotonic)
    )
    return clock


@pytest.fixture
def server(clock: FakeClock, monkeypatch: pytest.MonkeyPatch) -> FakeZonneplan:
    server = FakeZonneplan(clock)
    monkeypatch.setattr("zonneplan_prices.api.requests.post", server.post)
    monkeypatch.setattr("zonneplan_prices.api.requests.get", server.get)
    return server


@pytest.fixture
def helper(tmp_path: Path, clock: FakeClock, server: FakeZonneplan) -> Helper:
    return Helper(tmp_path, clock)


def test_a_late_click_completes_the_login_and_publishes_prices(
    helper: Helper, clock: FakeClock, server: FakeZonneplan
) -> None:
    server.clicked_at = _LATE

    helper.trigger()
    clock.run()
    _finish_login()

    assert server.emails == [_EMAIL]
    assert json.loads(helper.token_path.read_text())["access_token"] == _ACCESS_TOKEN
    assert not helper.pending_path.exists()
    [prices] = helper.published(_PRICES_TOPIC)
    assert prices[0]["import_eur_per_kwh"] == pytest.approx(0.25)
    # The trigger that sent the email is one run, the fetch after the click another.
    assert [run["horizon_hours"] for run in helper.published(_STATS_TOPIC)] == [None, 1.0]


def test_messages_are_answered_while_the_login_is_pending(
    helper: Helper, clock: FakeClock, server: FakeZonneplan, caplog: pytest.LogCaptureFixture
) -> None:
    helper.trigger()
    clock.seconds = 60.0

    with caplog.at_level(logging.INFO):
        helper.trigger()
    helper.receive(restart_request_topic(CONFIG_OWNER_ID), b'{"request_id": "1"}')

    assert "Still waiting for Zonneplan activation" in caplog.text
    assert helper.daemon._config_owner.restart_requested.is_set()
    assert server.emails == [_EMAIL]
    assert len(_login_threads()) == 1
    clock.run()
    _finish_login()


def test_a_trigger_during_the_fetch_after_the_click_does_not_start_another_run(
    helper: Helper, clock: FakeClock, server: FakeZonneplan
) -> None:
    server.clicked_at = _LATE
    server.during_price_request = helper.trigger

    helper.trigger()
    clock.run()
    _finish_login()

    assert server.price_requests == 1
    assert server.emails == [_EMAIL]


def test_the_background_work_ends_when_the_link_expires(
    helper: Helper, clock: FakeClock, server: FakeZonneplan, caplog: pytest.LogCaptureFixture
) -> None:
    helper.trigger()
    with caplog.at_level(logging.INFO):
        clock.run()
        _finish_login()

    assert clock.seconds == pytest.approx(_LINK_LIFETIME, abs=1.0)
    [message] = [r.getMessage() for r in caplog.records if "expired" in r.getMessage()]
    assert "next trigger sends a new email" in message
    assert server.emails == [_EMAIL]
    assert not helper.pending_path.exists()
    assert helper.published(_PRICES_TOPIC) == []

    helper.trigger()
    _finish_login()
    assert server.emails == [_EMAIL, _EMAIL]


def test_a_restart_continues_the_pending_login_without_a_trigger(
    helper: Helper, clock: FakeClock, server: FakeZonneplan
) -> None:
    # The address in the configuration changed after the email was sent.
    helper.write_pending(age_seconds=60, email="earlier@example.com")
    server.clicked_at = 100.0

    helper.connect()
    clock.run()
    _finish_login()

    assert server.emails == []
    assert server.exchanges == ["earlier@example.com"]
    assert len(helper.published(_PRICES_TOPIC)) == 1


@pytest.mark.parametrize(
    ("age_seconds", "time_left"),
    [
        (60, _LINK_LIFETIME - 60),
        # The clock of the machine was set back after the email.
        (-3600, _LINK_LIFETIME),
    ],
)
def test_a_restart_does_not_extend_the_link(
    helper: Helper, clock: FakeClock, age_seconds: float, time_left: float
) -> None:
    helper.write_pending(age_seconds)

    helper.connect()
    clock.run()
    _finish_login()

    assert clock.seconds == pytest.approx(time_left, abs=1.0)


def test_a_restart_after_the_link_expired_waits_for_a_trigger(
    helper: Helper, clock: FakeClock, server: FakeZonneplan
) -> None:
    helper.write_pending(age_seconds=600)

    helper.connect()

    assert _login_threads() == []
    assert (server.polls, server.emails) == (0, [])

    helper.trigger()
    assert server.emails == [_EMAIL]
    clock.run()
    _finish_login()


def test_a_reconnect_does_not_start_a_second_login(
    helper: Helper, clock: FakeClock
) -> None:
    helper.trigger()
    helper.connect()

    assert len(_login_threads()) == 1
    clock.run()
    _finish_login()


def test_a_restart_with_a_valid_token_ignores_a_leftover_pending_login(
    helper: Helper, server: FakeZonneplan
) -> None:
    """The process can stop between saving the token and deleting the pending file."""
    helper.token_path.write_text(
        json.dumps({"access_token": "a", "refresh_token": "r", "expires_at": "2999-01-01T00:00:00+00:00"})
    )
    helper.write_pending(age_seconds=60)

    helper.connect()

    assert _login_threads() == []
    assert server.polls == 0
    assert not helper.pending_path.exists()


def test_a_connection_failure_does_not_end_the_login(
    helper: Helper, clock: FakeClock, server: FakeZonneplan, caplog: pytest.LogCaptureFixture
) -> None:
    server.failing_polls = 20
    server.clicked_at = _LATE

    helper.trigger()
    clock.run()
    _finish_login()

    assert len(helper.published(_PRICES_TOPIC)) == 1
    # One message for the outage, not one for each poll.
    assert caplog.text.count("Could not complete the Zonneplan login") == 1


@pytest.mark.parametrize("status", [400, 401])
def test_a_refused_exchange_ends_the_login_after_three_attempts(
    helper: Helper,
    clock: FakeClock,
    server: FakeZonneplan,
    caplog: pytest.LogCaptureFixture,
    status: int,
) -> None:
    """A one-time password that keeps failing must not be sent until the link expires."""
    server.clicked_at = 0.0
    server.exchange_answer = lambda: _html_response(status)

    helper.trigger()
    clock.run()
    _finish_login()

    assert len(server.exchanges) == 3
    assert "next trigger sends a new email" in caplog.text
    assert not helper.pending_path.exists()


@pytest.mark.parametrize(("answer", "reason"), _OUTAGES)
def test_an_outage_after_the_click_does_not_end_the_login(
    helper: Helper,
    clock: FakeClock,
    server: FakeZonneplan,
    caplog: pytest.LogCaptureFixture,
    answer: Callable[[], SimpleNamespace],
    reason: str,
) -> None:
    caplog.set_level(logging.DEBUG)
    server.clicked_at = 0.0
    server.exchange_answer = lambda: answer() if clock.seconds < _LATE else _token_response()

    helper.trigger()
    clock.run()
    _finish_login()

    assert server.emails == [_EMAIL]
    assert json.loads(helper.token_path.read_text())["access_token"] == _ACCESS_TOKEN
    assert not helper.pending_path.exists()
    assert len(helper.published(_PRICES_TOPIC)) == 1
    # One message for the outage, with the reason, and no faster requests.
    assert caplog.text.count("will keep trying") == 1
    assert reason in caplog.text
    assert "refused" not in caplog.text
    _assert_two_seconds_between_requests(server)
    _assert_no_secrets(caplog)


def _assert_two_seconds_between_requests(server: FakeZonneplan) -> None:
    times = server.request_times
    assert all(later - earlier >= 2.0 for earlier, later in pairwise(times))
    # Each look at the login is followed by at most one token request.
    assert len(server.exchanges) <= server.polls


def _assert_no_secrets(caplog: pytest.LogCaptureFixture) -> None:
    for secret in (_EMAIL, _UUID, _OTP, _ACCESS_TOKEN, _REFRESH_TOKEN):
        assert secret not in caplog.text


def test_an_outage_that_outlasts_the_link_ends_the_login(
    helper: Helper, clock: FakeClock, server: FakeZonneplan, caplog: pytest.LogCaptureFixture
) -> None:
    server.clicked_at = 0.0
    server.exchange_answer = lambda: _no_answer(requests.ConnectionError)

    helper.trigger()
    clock.run()
    _finish_login()

    assert clock.seconds == pytest.approx(_LINK_LIFETIME, abs=1.0)
    [message] = [r.getMessage() for r in caplog.records if "expired" in r.getMessage()]
    # The user did click, so the message must not say otherwise.
    assert "without a click" not in message
    assert "next trigger sends a new email" in message
    assert not helper.pending_path.exists()
    assert server.emails == [_EMAIL]
    _assert_two_seconds_between_requests(server)


def test_a_password_that_was_used_up_by_a_lost_answer_ends_the_login(
    helper: Helper, clock: FakeClock, server: FakeZonneplan, caplog: pytest.LogCaptureFixture
) -> None:
    """Zonneplan made a token, but the answer was lost. It then refuses the password."""
    caplog.set_level(logging.DEBUG)
    server.clicked_at = 0.0

    def lose_the_first_answer() -> SimpleNamespace:
        if len(server.exchanges) == 1:
            return _no_answer(requests.Timeout)
        return _response(400, {"error": "invalid_grant"})

    server.exchange_answer = lose_the_first_answer

    helper.trigger()
    clock.run()
    _finish_login()

    # The lost answer and three refusals.
    assert len(server.exchanges) == 4
    assert "refused the login after the click" in caplog.text
    assert not helper.pending_path.exists()
    assert not helper.token_path.exists()
    _assert_two_seconds_between_requests(server)
    _assert_no_secrets(caplog)


@pytest.mark.parametrize(
    "next_answer",
    [
        pytest.param(lambda: _login_response(None), id="empty-password"),
        pytest.param(lambda: _response(200, {"data": {"is_activated": True}}), id="no-password"),
        pytest.param(lambda: _response(200, {"data": {"is_activated": False}}), id="no-click"),
        pytest.param(lambda: _response(404, {}), id="404"),
    ],
)
def test_a_login_that_no_longer_gives_a_password_ends_when_the_link_expires(
    helper: Helper,
    clock: FakeClock,
    server: FakeZonneplan,
    caplog: pytest.LogCaptureFixture,
    next_answer: Callable[[], SimpleNamespace],
) -> None:
    """The other way in which Zonneplan may respond after a lost answer."""
    caplog.set_level(logging.DEBUG)
    server.clicked_at = 0.0
    server.exchange_answer = lambda: _no_answer(requests.Timeout)
    server.login_answer = lambda: next_answer() if server.exchanges else _login_response(_OTP)

    helper.trigger()
    clock.run()
    _finish_login()

    # Nothing is sent as a password when Zonneplan gives none.
    assert len(server.exchanges) == 1
    assert clock.seconds == pytest.approx(_LINK_LIFETIME, abs=1.0)
    assert "next trigger sends a new email" in caplog.text
    assert not helper.pending_path.exists()
    _assert_two_seconds_between_requests(server)
    _assert_no_secrets(caplog)


def test_an_unexpected_error_is_logged_with_its_traceback_and_ends_the_login(
    helper: Helper, clock: FakeClock, server: FakeZonneplan, caplog: pytest.LogCaptureFixture
) -> None:
    server.clicked_at = _LATE
    helper.trigger()

    with patch("zonneplan_prices.auth.save_token", side_effect=OSError("disk full")):
        clock.run()
        _finish_login()

    assert "disk full" in caplog.text
    assert "Traceback" in caplog.text


def test_a_stop_signal_ends_the_wait_and_keeps_the_login_for_the_next_start(
    tmp_path: Path, server: FakeZonneplan
) -> None:
    # The real clock: the login thread is in a real two-second wait, which the
    # shutdown must interrupt.
    helper = Helper(tmp_path, SystemClock())
    helper.trigger()

    helper.daemon._on_shutdown()

    assert _login_threads() == []
    assert helper.pending_path.exists()


def test_the_log_holds_no_credentials_and_no_email_address(
    helper: Helper, clock: FakeClock, server: FakeZonneplan, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    server.failing_polls = 1
    server.clicked_at = _LATE

    helper.trigger()
    clock.run()
    _finish_login()

    assert "Login email sent" in caplog.text
    for secret in (_EMAIL, _UUID, _OTP, _ACCESS_TOKEN, _REFRESH_TOKEN):
        assert secret not in caplog.text


@pytest.mark.parametrize(("answer", "reason"), _OUTAGES)
def test_an_outage_while_renewing_the_token_sends_no_email(
    helper: Helper,
    clock: FakeClock,
    server: FakeZonneplan,
    caplog: pytest.LogCaptureFixture,
    answer: Callable[[], SimpleNamespace],
    reason: str,
) -> None:
    caplog.set_level(logging.DEBUG)
    helper.write_expired_token()
    token_file = helper.token_path.read_text()
    server.renewal_answer = answer

    helper.trigger()

    assert server.emails == []
    assert _login_threads() == []
    assert helper.token_path.read_text() == token_file
    # The expired access token is not tried, and the last prices stay.
    assert server.price_requests == 0
    assert helper.published(_PRICES_TOPIC) == []
    assert "Could not renew the Zonneplan token" in caplog.text
    assert reason in caplog.text
    assert "refused" not in caplog.text
    for secret in (_OLD_ACCESS_TOKEN, _OLD_REFRESH_TOKEN, _EMAIL):
        assert secret not in caplog.text

    # The next trigger tries again with the same token.
    server.renewal_answer = _token_response
    clock.seconds = 60.0
    helper.trigger()

    assert server.renewals == 2
    assert server.authorizations == [f"Bearer {_ACCESS_TOKEN}"]
    assert len(helper.published(_PRICES_TOPIC)) == 1
    assert json.loads(helper.token_path.read_text())["refresh_token"] == _REFRESH_TOKEN


@pytest.mark.parametrize(
    "answer",
    [
        pytest.param(lambda: _response(400, {"error": "invalid_grant"}), id="400"),
        pytest.param(lambda: _response(401, {"error": "invalid_request"}), id="401"),
        pytest.param(lambda: _html_response(401), id="401-without-json"),
    ],
)
def test_a_refused_token_leads_to_a_login_email(
    helper: Helper,
    clock: FakeClock,
    server: FakeZonneplan,
    caplog: pytest.LogCaptureFixture,
    answer: Callable[[], SimpleNamespace],
) -> None:
    caplog.set_level(logging.DEBUG)
    helper.write_expired_token()
    server.renewal_answer = answer

    helper.trigger()
    clock.run()
    _finish_login()

    assert server.emails == [_EMAIL]
    assert server.price_requests == 0
    assert "Zonneplan refused the stored token" in caplog.text
    assert "Could not renew" not in caplog.text
    for secret in (_OLD_ACCESS_TOKEN, _OLD_REFRESH_TOKEN, _EMAIL):
        assert secret not in caplog.text
