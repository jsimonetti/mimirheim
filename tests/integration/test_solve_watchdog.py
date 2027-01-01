"""Integration test for a solve that hangs, with mimirheim as a real process.

The unit tests in ``tests/unit/test_main_solve_loop.py`` replace the end of the
process. This one checks that the process really ends while its main thread is
stuck outside Python, and that its log line and its last messages still arrive.

It does not run the solver. A system call that waits stands in for the hanging solve:
like HiGHS, it keeps the main thread out of Python and releases the interpreter
lock.
"""

from __future__ import annotations

import asyncio
import json
import subprocess
import sys
import time
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import paho.mqtt.client as paho
import pytest
import yaml

pytestmark = pytest.mark.integration

# Longer than the test may take, so that only the watchdog can end the process.
_HANGING_MIMIRHEIM = """
import ctypes
import mimirheim.__main__ as entry_point

entry_point.build_and_solve = lambda *_args: ctypes.CDLL(None).sleep(120)
entry_point._longest_solve_seconds = lambda _limit: 0.5
entry_point.main()
"""

_STATUS = "mimir/status/last_solve"
_AVAILABILITY = "mimir/status/availability"
_TIMEOUT_SECONDS = 20.0


async def test_hanging_solve_ends_the_process_and_leaves_a_status(
    mqtt_broker: str, tmp_path: Path
) -> None:
    port = int(mqtt_broker.split(":")[-1])
    config_path = tmp_path / "mimirheim.yaml"
    config_path.write_text(
        yaml.safe_dump(
            {
                "mqtt": {"host": "127.0.0.1", "port": port, "client_id": "hanging"},
                "grid": {"import_limit_kw": 10.0, "export_limit_kw": 5.0},
                "outputs": {"last_solve": _STATUS, "availability": _AVAILABILITY},
                "batteries": {
                    "bat": {
                        "capacity_kwh": 10.0,
                        "charge_segments": [{"power_max_kw": 3.0, "efficiency": 0.95}],
                        "discharge_segments": [{"power_max_kw": 3.0, "efficiency": 0.95}],
                        "wear_cost_eur_per_kwh": 0.005,
                        "inputs": {"soc": {"topic": "mimir/input/bat/soc", "unit": "kwh"}},
                    }
                },
            }
        )
    )
    prices = [
        {
            "ts": (datetime.now(UTC) + timedelta(minutes=15 * t)).isoformat(),
            "import_eur_per_kwh": 0.25,
            "export_eur_per_kwh": 0.10,
            "confidence": 1.0,
        }
        for t in range(96)
    ]

    received: list[tuple[str, bytes]] = []

    def _on_message(_client: paho.Client, _userdata: object, message: Any) -> None:
        received.append((message.topic, message.payload))

    probe = paho.Client(
        paho.CallbackAPIVersion.VERSION2, client_id=f"probe-{uuid.uuid4().hex[:8]}"
    )
    probe.on_message = _on_message
    probe.connect("127.0.0.1", port)
    probe.loop_start()
    probe.subscribe([(_STATUS, 1), (_AVAILABILITY, 1)])

    log_path = tmp_path / "mimirheim.log"
    with log_path.open("w") as log:
        process = subprocess.Popen(
            [sys.executable, "-c", _HANGING_MIMIRHEIM, "--config", str(config_path)],
            stdout=log,
            stderr=subprocess.STDOUT,
        )
    try:
        deadline = time.monotonic() + _TIMEOUT_SECONDS
        while (_AVAILABILITY, b"online") not in received:
            assert time.monotonic() < deadline, log_path.read_text()
            await asyncio.sleep(0.05)
        probe.publish("mimir/input/prices", json.dumps(prices), qos=1)
        probe.publish("mimir/input/bat/soc", b"5.0", qos=1)
        # A trigger that overtakes the inputs would be refused.
        await asyncio.sleep(0.3)
        probe.publish("mimir/input/trigger", b"", qos=1)

        exit_code = await asyncio.to_thread(process.wait, _TIMEOUT_SECONDS)
        await asyncio.sleep(0.2)
    finally:
        if process.poll() is None:
            process.kill()
            process.wait(timeout=10.0)
        probe.disconnect()
        probe.loop_stop()

    log_text = log_path.read_text()
    assert exit_code == 70, log_text
    assert "ERROR mimirheim: The solve for the bundle triggered at" in log_text
    statuses = [json.loads(payload) for topic, payload in received if topic == _STATUS]
    assert [status["status"] for status in statuses] == ["error"], statuses
    assert "time limit" in statuses[0]["detail"]
    assert received[-1] == (_AVAILABILITY, b"offline")
