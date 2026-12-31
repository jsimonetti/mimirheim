"""Every save that cannot be written gets an answer with the reason (ADR-0015).

Without an answer the Config Editor waits for a time-out and cannot say what is
wrong. The answer and the log never hold a value from the configuration.
"""

from __future__ import annotations

import errno
import os
import resource
from collections.abc import Iterator
from pathlib import Path

import pytest
from pydantic import BaseModel, ConfigDict, field_validator

from mimirheim_shared.config_service import (
    ValidateAndWriteRequest,
    ValidateAndWriteResult,
    handle_validate_and_write,
)

_SECRET = "zebra7kiwi"
_VALID = f"# my notes\npassword: {_SECRET}\nport: 1\n"
_BROKEN = f"password: '{_SECRET}\n"


class _Settings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    password: str = ""
    port: int = 1

    @field_validator("password")
    @classmethod
    def _look_up(cls, value: str) -> str:
        """Fail on one value in a way that Pydantic does not turn into its own error."""
        if value.startswith("fault"):
            raise KeyError(value)
        return value


@pytest.fixture(params=[_VALID, _BROKEN], ids=["changed", "replaced"])
def config_path(request: pytest.FixtureRequest, tmp_path: Path) -> Path:
    """A file that a save changes, and one that a save replaces."""
    directory = tmp_path / "config"
    directory.mkdir()
    path = directory / "config.yaml"
    path.write_text(request.param)
    return path


def _save(path: Path, password: str = _SECRET) -> ValidateAndWriteResult:
    replaced = path.exists() and os.access(path, os.R_OK) and path.read_text() == _BROKEN
    request = ValidateAndWriteRequest(
        request_id="r",
        values={"password": password, "port": 2},
        keep_invalid_file_as="config.yaml.invalid-1" if replaced else None,
    )
    answer = handle_validate_and_write(request.model_dump_json().encode(), path, _Settings)
    return ValidateAndWriteResult.model_validate_json(answer)


def _assert_refused(path: Path, reason: str, caplog: pytest.LogCaptureFixture, before: str) -> str:
    """Save, and check the answer, the log and the directory. Return the message."""
    result = _save(path)

    assert not result.success
    [message] = result.errors
    assert reason in message
    assert str(path) in message
    assert "Nothing was saved" in message
    assert reason in caplog.text
    assert "Traceback" in caplog.text
    assert _SECRET not in message + caplog.text
    assert path.read_text() == before
    assert os.listdir(path.parent) == [path.name]
    return message


@pytest.fixture
def read_only_directory(config_path: Path) -> Iterator[None]:
    config_path.parent.chmod(0o500)
    yield
    config_path.parent.chmod(0o700)


@pytest.mark.skipif(os.geteuid() == 0, reason="root can write everywhere")
@pytest.mark.usefixtures("read_only_directory")
def test_a_directory_without_write_access(config_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    before = config_path.read_text()
    message = _assert_refused(config_path, "Permission denied", caplog, before)
    assert f"write to the directory {config_path.parent}" in message


@pytest.mark.parametrize(
    ("number", "advice"),
    [
        (errno.EACCES, "write to the directory"),
        (errno.EROFS, "write to the directory"),
        (errno.EBUSY, "Mount its directory"),
        (errno.ENOSPC, ""),
        (errno.EIO, ""),
    ],
)
@pytest.mark.parametrize("function", ["tempfile.mkstemp", "os.replace"])
def test_every_reason_of_the_operating_system(
    config_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    function: str,
    number: int,
    advice: str,
) -> None:
    """Simulated, so that it also runs as root."""

    def fail(*_args: object, **_kwargs: object) -> None:
        raise OSError(number, os.strerror(number), "/some/file.tmp")

    before = config_path.read_text()
    monkeypatch.setattr(function, fail)
    assert advice in _assert_refused(config_path, os.strerror(number), caplog, before)


def test_a_full_disk(config_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    before = config_path.read_text()
    soft, hard = resource.getrlimit(resource.RLIMIT_FSIZE)
    resource.setrlimit(resource.RLIMIT_FSIZE, (0, hard))
    try:
        _assert_refused(config_path, os.strerror(errno.EFBIG), caplog, before)
    finally:
        resource.setrlimit(resource.RLIMIT_FSIZE, (soft, hard))

    assert _save(config_path).success


def test_another_error_while_writing(
    config_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    def fail(*_args: object, **_kwargs: object) -> None:
        raise ValueError(f"cannot write {_SECRET}")

    before = config_path.read_text()
    monkeypatch.setattr("mimirheim_shared.atomic_write.YAML.dump", fail)
    message = _assert_refused(config_path, "ValueError", caplog, before)
    assert "log" in message


def test_an_error_before_writing(config_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    before = config_path.read_text()
    result = _save(config_path, password=f"fault {_SECRET}")

    assert not result.success
    assert "KeyError" in result.errors[0]
    assert "in _look_up" in caplog.text
    assert _SECRET not in result.errors[0] + caplog.text
    assert config_path.read_text() == before


def test_a_directory_that_does_not_exist(tmp_path: Path) -> None:
    result = _save(tmp_path / "gone" / "config.yaml")
    assert not result.success
    assert "No such file or directory" in result.errors[0]


@pytest.mark.skipif(os.geteuid() == 0, reason="root can read everything")
def test_a_file_that_cannot_be_read(tmp_path: Path) -> None:
    path = tmp_path / "config.yaml"
    path.write_text(_VALID)
    path.chmod(0o000)

    result = _save(path)

    assert not result.success
    assert "Permission denied" in result.errors[0]
    assert "directory" not in result.errors[0]
