"""Tests for scripts/contract_snapshot.py.

The committed snapshot itself is compared by the ``contract`` step of
``scripts/check.py``. These tests show that a change of the contract is seen.
"""

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import contract_snapshot
import extract_config_docs
import helper_common.topics as topic_names
import pytest

from mimirheim.config.schema import MimirheimConfig
from mimirheim.io import device_outputs, mqtt_client
from mimirheim.io.mqtt_publisher import MqttPublisher


@pytest.fixture(scope="module")
def contract() -> contract_snapshot.Contract:
    """Return the contract of the code as it is."""
    return contract_snapshot.read_contract()


@pytest.fixture(scope="module")
def files(contract: contract_snapshot.Contract) -> dict[str, str]:
    """Return the snapshot files of the code as it is."""
    return contract.files


@pytest.fixture(scope="module")
def changed() -> dict[str, str]:
    """Return the snapshot after one change of each kind, read in a single run."""

    class Config(MimirheimConfig):
        added_option: int = 3

    def _flag(enabled: bool, topic: str | None, value: bool | None) -> Iterator[tuple[str, str]]:
        if enabled and topic is not None and value is not None:
            yield topic, "ON" if value else "OFF"

    original_status = MqttPublisher.publish_last_solve_status

    def _status(self: MqttPublisher, result: Any, error: str | None) -> None:
        self._client.publish("PREFIX/status/added", '{"added": 1}', qos=0, retain=False)
        original_status(self, result, error)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(contract_snapshot, "MimirheimConfig", Config)
        patch.setattr(topic_names, "schedule_topic", lambda prefix: f"{prefix}/renamed")
        patch.setattr(device_outputs, "_flag", _flag)
        patch.setattr(MqttPublisher, "publish_last_solve_status", _status)
        patch.setattr(mqtt_client, "parse_strategy", lambda payload: float(payload))
        return contract_snapshot.read_contract().files


def _difference(old: str, new: str) -> tuple[list[str], list[str]]:
    """Return the lines that disappeared and the lines that appeared."""
    before, after = set(old.splitlines()), set(new.splitlines())
    return sorted(before - after), sorted(after - before)


def test_a_new_config_field_is_seen(files: dict[str, str], changed: dict[str, str]) -> None:
    assert _difference(files["config.txt"], changed["config.txt"]) == (
        [],
        ["added_option: integer; default 3"],
    )


def test_a_renamed_and_a_new_topic_are_seen(
    files: dict[str, str], changed: dict[str, str]
) -> None:
    removed, added = _difference(files["topics.txt"], changed["topics.txt"])
    assert [line.split()[0] for line in removed] == ["{prefix}/strategy/schedule"]
    assert added == [
        "{prefix}/renamed  publishes, qos 1, retained, always; config outputs.schedule",
        "{prefix}/status/added  publishes, qos 0, not retained, always",
    ]


def test_a_changed_output_payload_is_seen(files: dict[str, str], changed: dict[str, str]) -> None:
    topic = "{prefix}/output/ev/{name}/exchange_mode  sends (payload): "
    assert f'{topic}"false" or "true"' in files["payloads.txt"]
    assert f'{topic}"OFF"' in changed["payloads.txt"]
    assert "{prefix}/status/added  sends .added: number" in changed["payloads.txt"]


def test_an_input_that_is_no_longer_accepted_is_seen(
    files: dict[str, str], changed: dict[str, str]
) -> None:
    line = "{prefix}/input/strategy  accepts minimize_cost -> str"
    assert line in files["payloads.txt"]
    assert line not in changed["payloads.txt"]
    assert "{prefix}/input/strategy  accepts 1.5 -> float" in changed["payloads.txt"]


def test_every_derived_topic_is_covered(files: dict[str, str]) -> None:
    """The names in the shared topics module are known without running mimirheim."""
    names = set()
    for name, function in vars(topic_names).items():
        # Helpers use the remaining one to trigger each other.
        if name.endswith("_topic") and name != "helper_trigger_topic":
            arguments = ("{prefix}", "{name}")[: function.__code__.co_argcount]
            names.add(function(*arguments))
    assert len(names) > 30
    listed = {line.split("  ")[0] for line in files["topics.txt"].splitlines()}
    assert names <= listed


def test_the_topic_page_lists_and_describes_every_topic(
    contract: contract_snapshot.Contract,
) -> None:
    page = extract_config_docs.render_topics_page(contract.topics)
    rows = [line.split("|")[1:-1] for line in page.splitlines() if line.startswith(("| `", "| *"))]
    assert len(rows) == len(contract.topics)
    assert all(row[-1].strip() for row in rows)
    assert "| `{prefix}/strategy/schedule` | `outputs.schedule` | always | yes | " in page


def test_a_device_or_capability_that_no_household_uses_is_an_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    full = contract_snapshot._FULL
    monkeypatch.setattr(contract_snapshot, "_FULL", full | {"batteries": {}})
    with pytest.raises(RuntimeError, match="Add a device in `batteries`"):
        contract_snapshot.read_contract()
    charger = {"full_ev": {"capabilities": {"v2h": True}}}
    monkeypatch.setattr(contract_snapshot, "_FULL", full | {"ev_chargers": charger})
    with pytest.raises(RuntimeError, match="loadbalance.*zero_exchange"):
        contract_snapshot.read_contract()


def test_check_fails_until_the_snapshot_is_written(
    files: dict[str, str],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    contract = contract_snapshot.Contract([], files)
    monkeypatch.setattr(contract_snapshot, "read_contract", lambda: contract)
    directory = ["--directory", str(tmp_path / "contract")]

    assert contract_snapshot.main(["--check", *directory]) == 1
    assert contract_snapshot.main(directory) == 0
    capsys.readouterr()
    assert contract_snapshot.main(["--check", *directory]) == 0
    assert capsys.readouterr().out == ""

    files_now = files | {"topics.txt": files["topics.txt"].replace("input/prices", "input/price")}
    contract.files = files_now
    assert contract_snapshot.main(["--check", *directory]) == 1
    output = capsys.readouterr().out
    assert contract_snapshot.COMMAND in output
    assert "\n-{prefix}/input/prices  " in output
    assert "\n+{prefix}/input/price  " in output
