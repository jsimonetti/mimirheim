"""No program shows the contents of its configuration file when it cannot use it.

Every program here is started through its own ``main`` with a file that holds a
password and a fault. The tests then search everything that the program put
out: log records with their traceback, stdout, stderr and MQTT messages.

The broker is replaced by ``_FakeBrokerClient``, which records what is
published and answers with a Restart Request, so that the program stops.

What this module does not test:
- The wording of an error in full. ``mimirheim_shared``'s
  ``test_config_repair.py`` covers the place and the kind of an error.
- Output after a normal start.
"""

from __future__ import annotations

import importlib
import json
import logging
import signal
import sys
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import paho.mqtt.client as paho
import pytest

from mimirheim_shared.config_service import RestartRequest, restart_request_topic

_REPO_ROOT = Path(__file__).resolve().parents[2]

# Found on disk, so that a new helper is tested without a change here.
_PROGRAMS = ["mimirheim"] + sorted(
    path.parent.name
    for path in _REPO_ROOT.glob("mimirheim_helpers/**/__main__.py")
    if "tests" not in path.parts
)

# Lower case, because PyYAML quotes the value of a wrong !!bool in lower case.
_SECRET = "zebra7kiwi"

# The program cannot read these files at all.
_UNREADABLE = {
    "password starts with a star": f"mqtt:\n  password: *{_SECRET}\n",
    "password with an unknown tag": f"mqtt:\n  password: !{_SECRET} x\n",
    "password with a wrong type tag": f"mqtt:\n  password: !!bool {_SECRET}\n",
    "password with a wrong date tag": f"mqtt:\n  password: !!timestamp {_SECRET}\n",
    "password with a wrong escape": f'mqtt:\n  password: "\\{_SECRET}"\n',
    "password with a colon": f"mqtt:\n  password: {_SECRET}: x\n",
    "quote never closed": f"mqtt:\n  password: '{_SECRET}\n  port: 1883\n",
    "only a list": f"- password\n- {_SECRET}\n",
    "only text": f"{_SECRET}\n",
    "impossible date": f"password: {_SECRET}\nsince: 2026-13-45\n",
    "not UTF-8": f"password: {_SECRET}\xe9\n",
}

# These are valid YAML, but not valid settings.
_INVALID = {
    "another setting is wrong": (
        f"unknown_setting: 1\nmqtt:\n  host: broker\n  password: {_SECRET}\n"
    ),
    "password is a list": f"mqtt:\n  host: broker\n  password: [{_SECRET}]\n",
    "password in the wrong section": f"mqtt:\n  host: broker\npassword: {_SECRET}\n",
    "no space after the colon": f"mqtt: {{host: broker, password:{_SECRET}}}\n",
    "comma after the colon": f"mqtt: {{host: broker, password: , {_SECRET}}}\n",
    "password is a name": f"mqtt:\n  host: broker\n  password {_SECRET}:\n",
    "section is text": f"mqtt: password:{_SECRET}\n",
}


class _FakeBrokerClient:
    """Stands in for ``paho.Client``: connects at once and records every message.

    Attributes:
        published: The topic and payload of every message, of all clients.
    """

    published: list[tuple[str, bytes]] = []

    def __init__(self, *_args: Any, **_kwargs: Any) -> None:
        self.on_connect: Any = None
        self.on_message: Any = None

    def publish(self, topic: str, payload: Any = None, **_kwargs: Any) -> None:
        self.published.append((topic, payload if isinstance(payload, bytes) else str(payload).encode()))

    def loop_start(self) -> None:
        self.on_connect(self, None, None, SimpleNamespace(is_failure=False), None)
        # The first message is the Descriptor, on ".../<owner>/descriptor".
        owner_id = self.published[0][0].split("/")[-2]
        request = RestartRequest(request_id="1").model_dump_json().encode()
        self.on_message(
            self, None, SimpleNamespace(topic=restart_request_topic(owner_id), payload=request, retain=False)
        )

    def __getattr__(self, name: str) -> Any:
        return lambda *_args, **_kwargs: None


@pytest.fixture(autouse=True)
def _environment(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Replace the broker, and put back the signal handlers that ``main`` sets."""
    for name in ("HOST", "PORT", "USERNAME", "PASSWORD", "SSL", "PREFIX"):
        monkeypatch.delenv(f"MQTT_{name}", raising=False)
    monkeypatch.setattr(paho, "Client", _FakeBrokerClient)
    monkeypatch.setattr(_FakeBrokerClient, "published", [])
    handlers = {number: signal.getsignal(number) for number in (signal.SIGTERM, signal.SIGINT)}
    yield
    for number, handler in handlers.items():
        signal.signal(number, handler)


def _start(
    program: str,
    text: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    capfd: pytest.CaptureFixture[str],
) -> tuple[int, str]:
    """Start a program with a configuration file and return its exit code and all output."""
    path = tmp_path / "config.yaml"
    path.write_bytes(text.encode("latin-1"))
    monkeypatch.setattr(sys, "argv", [program, "--config", str(path)])
    code: Any = 0
    with caplog.at_level(logging.DEBUG):
        try:
            importlib.import_module(f"{program}.__main__").main()
        except SystemExit as exc:
            code = exc.code or 0
    printed = capfd.readouterr()
    messages = "\n".join(payload.decode() for _, payload in _FakeBrokerClient.published)
    return code, "\n".join([caplog.text, printed.out, printed.err, messages])


def _detail() -> str:
    """Return the reason in the Operational State that the program published."""
    states = [
        json.loads(payload)
        for _, payload in _FakeBrokerClient.published
        if b"awaiting_configuration" in payload and b"detail" in payload
    ]
    assert states, "the program did not say that it is awaiting configuration"
    return states[-1]["detail"]


@pytest.mark.parametrize("fault", _UNREADABLE)
@pytest.mark.parametrize("program", _PROGRAMS)
def test_an_unreadable_file_is_reported_without_its_text(
    program: str,
    fault: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    capfd: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("MQTT_HOST", "broker")

    code, output = _start(program, _UNREADABLE[fault], tmp_path, monkeypatch, caplog, capfd)

    assert code == 0
    assert "Cannot parse config file" in _detail()
    assert _SECRET not in output.lower()


@pytest.mark.parametrize("program", _PROGRAMS)
def test_a_program_that_must_stop_says_what_is_wrong_with_the_file(
    program: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    capfd: pytest.CaptureFixture[str],
) -> None:
    """Without a broker in the environment, an unreadable file has no broker either.

    "host: Field required" alone would mislead a user whose file has a host.
    """
    text = f"mqtt:\n  host: broker\n  password: *{_SECRET}\n"

    code, output = _start(program, text, tmp_path, monkeypatch, caplog, capfd)

    assert code == 1
    assert "error at line 3" in output
    assert _SECRET not in output


@pytest.mark.parametrize("fault", _INVALID)
@pytest.mark.parametrize("broker", ["from the environment", "from the file"])
@pytest.mark.parametrize("program", _PROGRAMS)
def test_an_invalid_setting_is_reported_without_the_password(
    program: str,
    broker: str,
    fault: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    capfd: pytest.CaptureFixture[str],
) -> None:
    if broker == "from the environment":
        monkeypatch.setenv("MQTT_HOST", "broker")

    code, output = _start(program, _INVALID[fault], tmp_path, monkeypatch, caplog, capfd)

    # 1: the broker settings are wrong, so the program cannot wait for a repair.
    broker_is_wrong = fault not in ("another setting is wrong", "password in the wrong section")
    assert code == (1 if broker_is_wrong else 0)
    assert _SECRET not in output.lower()
    assert "mqtt" in output if broker_is_wrong else ("unknown_setting" in _detail() or "password" in _detail())
