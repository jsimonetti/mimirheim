"""Every request for the current values gets an answer, also if the file cannot be read (ADR-0016).

Without an answer the Config Editor waits for a time-out and cannot say what is
wrong. The answer and the log never hold a value from the configuration.
"""

from __future__ import annotations

import errno
import json
import os
from pathlib import Path

import pytest
from mimirheim_shared.config_service import (
    GetCurrentValuesRequest,
    GetCurrentValuesResult,
    handle_get_current_values,
)

_SECRET = "zebra7kiwi"
_REQUEST = GetCurrentValuesRequest(request_id="r").model_dump_json().encode()


@pytest.fixture
def path(tmp_path: Path) -> Path:
    file = tmp_path / "config" / "config.yaml"
    file.parent.mkdir()
    file.write_text(f"password: {_SECRET}\n")
    return file


def _read(path: Path) -> GetCurrentValuesResult:
    return GetCurrentValuesResult.model_validate_json(handle_get_current_values(_REQUEST, path))


def _assert_answered(path: Path, reason: str, caplog: pytest.LogCaptureFixture) -> str:
    result = _read(path)
    assert result.values == {}
    assert result.invalid_file is None
    assert result.read_error is not None
    assert result.read_error.startswith(f"The program could not read {path}")
    assert reason in result.read_error
    assert reason in caplog.text
    assert "Traceback" in caplog.text
    assert _SECRET not in result.read_error + caplog.text
    return result.read_error


@pytest.mark.skipif(os.geteuid() == 0, reason="root can read everything")
@pytest.mark.parametrize("closed", ["file", "directory"])
def test_no_permission(path: Path, caplog: pytest.LogCaptureFixture, closed: str) -> None:
    """A closed directory hides the file. That must not look like a file that does not exist."""
    target = path if closed == "file" else path.parent
    target.chmod(0o000)
    try:
        message = _assert_answered(path, "Permission denied", caplog)
    finally:
        target.chmod(0o700)
    assert "must be allowed to read" in message


@pytest.mark.parametrize(
    ("number", "advice"), [(errno.EACCES, True), (errno.EPERM, True), (errno.EIO, False), (errno.ESTALE, False)]
)
def test_every_reason_of_the_operating_system(
    path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, number: int, advice: bool
) -> None:
    """Simulated, so that it also runs as root."""

    def fail(*_args: object, **_kwargs: object) -> None:
        raise OSError(number, os.strerror(number), str(path))

    monkeypatch.setattr(Path, "read_text", fail)
    message = _assert_answered(path, os.strerror(number), caplog)
    assert ("must be allowed to read" in message) is advice


def test_a_directory_in_the_place_of_the_file(path: Path, caplog: pytest.LogCaptureFixture) -> None:
    """Docker makes a directory if the file of a mount does not exist."""
    path.unlink()
    path.mkdir()
    _assert_answered(path, "Is a directory", caplog)


def test_a_value_that_cannot_be_sent(path: Path, caplog: pytest.LogCaptureFixture) -> None:
    path.write_text(f"password: {_SECRET}\nkey: !!binary /w==\n")
    message = _assert_answered(path, "PydanticSerializationError", caplog)
    assert "Its log says where" in message


def test_another_error(path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    def fail(_path: Path) -> None:
        raise KeyError(_SECRET)

    monkeypatch.setattr("mimirheim_shared.config_service.read_config_file", fail)
    _assert_answered(path, "KeyError", caplog)


def test_a_file_that_does_not_exist_is_not_an_error(path: Path) -> None:
    path.unlink()
    assert _read(path).read_error is None


def test_the_answer_about_a_file_that_can_be_read_is_the_same_as_before(path: Path) -> None:
    """An older Config Editor refuses a message with a field that it does not know."""
    assert json.loads(handle_get_current_values(_REQUEST, path)) == {
        "request_id": "r",
        "values": {"password": _SECRET},
    }
