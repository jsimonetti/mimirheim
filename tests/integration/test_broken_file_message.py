"""A retained message that quotes a broken configuration file is replaced.

Older versions published the text of the YAML error, which quotes the file, as
the retained ``detail`` of the Operational State. This test puts such a message
on a real broker, starts mimirheim and one helper as real processes with a
broken file, and reads what a client that connects later gets.

``tests/unit/test_startup_hides_secrets.py`` covers all programs and all kinds
of error, without a broker.
"""

from __future__ import annotations

import asyncio
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import paho.mqtt.client as paho
import pytest

from mimirheim_shared.config_service import OperationalState, state_topic

pytestmark = pytest.mark.integration

_SECRET = "zebra7kiwi"
_PROGRAMS = {"mimirheim": "mimirheim-core", "nordpool": "nordpool"}


async def _retained(port: int, topics: list[str]) -> dict[str, bytes]:
    """Return the retained messages that a new client receives."""
    received: dict[str, bytes] = {}

    def on_message(_client: Any, _userdata: Any, message: Any) -> None:
        received[message.topic] = message.payload

    client = paho.Client(paho.CallbackAPIVersion.VERSION2)
    client.on_message = on_message
    client.on_connect = lambda connected, *_args: connected.subscribe([(topic, 1) for topic in topics])
    client.connect("127.0.0.1", port)
    client.loop_start()
    deadline = time.monotonic() + 5.0
    while len(received) < len(topics) and time.monotonic() < deadline:
        await asyncio.sleep(0.05)
    client.disconnect()
    client.loop_stop()
    return received


async def test_an_old_message_that_quotes_the_file_is_replaced(mqtt_broker: str, tmp_path: Path) -> None:
    port = int(mqtt_broker.split(":")[-1])
    topics = [state_topic(owner_id) for owner_id in _PROGRAMS.values()]
    old = OperationalState(state="awaiting_configuration", detail=f"password: *{_SECRET}")

    publisher = paho.Client(paho.CallbackAPIVersion.VERSION2)
    publisher.connect("127.0.0.1", port)
    publisher.loop_start()
    for topic in topics:
        message = publisher.publish(topic, old.model_dump_json(), qos=1, retain=True)
        await asyncio.to_thread(message.wait_for_publish, 5.0)
    publisher.disconnect()
    publisher.loop_stop()
    before = await _retained(port, topics)
    assert all(_SECRET in before[topic].decode() for topic in topics)

    processes = []
    try:
        for program in _PROGRAMS:
            path = tmp_path / f"{program}.yaml"
            path.write_text(f"mqtt:\n  password: *{_SECRET}\n")
            with (tmp_path / f"{program}.log").open("w") as log:
                processes.append(
                    subprocess.Popen(
                        [sys.executable, "-m", program, "--config", str(path)],
                        stdout=log,
                        stderr=subprocess.STDOUT,
                        env=dict(os.environ, MQTT_HOST="127.0.0.1", MQTT_PORT=str(port)),
                    )
                )
        deadline = time.monotonic() + 20.0
        after = before
        while time.monotonic() < deadline and any(after[topic] == before[topic] for topic in topics):
            await asyncio.sleep(0.2)
            after = await _retained(port, topics)
    finally:
        for process in processes:
            process.kill()
            process.wait(timeout=10.0)

    logs = {program: (tmp_path / f"{program}.log").read_text() for program in _PROGRAMS}
    for topic in topics:
        state = OperationalState.model_validate_json(after[topic])
        assert state.state == "awaiting_configuration", logs
        assert state.detail is not None and "line 2" in state.detail, logs
        assert _SECRET not in state.detail
    assert _SECRET not in "".join(logs.values())
