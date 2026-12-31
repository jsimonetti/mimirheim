"""Tests for reading and replacing a configuration file that is not usable.

The replacement can destroy a user's file, so most tests here break one step of
it and check that the original is still there, byte for byte.
"""

import errno
import os
import stat
from collections.abc import Callable
from pathlib import Path

import pytest
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from mimirheim_shared.config_repair import (
    ConfigFileError,
    describe_failure,
    describe_validation_error,
    next_kept_name,
    read_config_file,
    replace_keeping_original,
)

_BROKEN = "mqtt:\n  password: hunter2  # my note\n  b: }\n"


@pytest.fixture
def config_path(tmp_path: Path) -> Path:
    path = tmp_path / "mimirheim.yaml"
    path.write_text(_BROKEN)
    path.chmod(0o640)
    return path


class TestReadConfigFile:
    def test_a_missing_and_an_empty_file_have_no_settings(self, tmp_path: Path) -> None:
        path = tmp_path / "mimirheim.yaml"
        assert read_config_file(path) == {}
        path.write_text("# only a comment\n")
        assert read_config_file(path) == {}

    def test_the_error_names_the_line_and_the_column(self, config_path: Path) -> None:
        with pytest.raises(ConfigFileError, match="line 3, column 6"):
            read_config_file(config_path)

    def test_an_unclosed_quote_names_the_line_where_it_starts(self, config_path: Path) -> None:
        config_path.write_text("mqtt:\n  host: 'broker\n  port: 1883\n  tls: true\n")
        with pytest.raises(ConfigFileError, match="starts at line 2"):
            read_config_file(config_path)

    @pytest.mark.parametrize(
        "text",
        [
            "password: *hunter2\n",
            "password: !hunter2 x\n",
            "password: !hunter2!x y\n",
            "password: &hunter2 a\nother: &hunter2 b\nthird: *hunter3\n",
            'password: "\\hunter2"\n',
            "password: @hunter2\n",
            "password: `hunter2\n",
            "password: hunter2: x\n",
            "hunter2\n",
            "- hunter2\n",
            "hunter2: a\n5: b\n",
            "password: hunter2\n b: }\n",
            "password: 2026-13-45\n",
            "password: hunter2\x07\n",
            "? [hunter2, {a: b}]\n: x\n",
            "password: !!bool hunter2\n",
            "password: !!timestamp hunter2\n",
            "password: !!int ''\nother: hunter2\n",
            "password: hunter2\nother: " + "[" * 3000,
        ],
    )
    def test_the_error_never_quotes_the_file(self, config_path: Path, text: str) -> None:
        config_path.write_text(text)
        with pytest.raises(ConfigFileError) as caught:
            read_config_file(config_path)
        message = str(caught.value)
        assert "hunter" not in message
        assert "2026" not in message
        # A log with the traceback must not show it either.
        assert caught.value.__suppress_context__ or caught.value.__context__ is None

    def test_a_file_in_another_encoding_is_reported_with_its_line(self, config_path: Path) -> None:
        config_path.write_bytes(b"a: 1\nname: caf\xe9\n")
        with pytest.raises(ConfigFileError, match="line 2"):
            read_config_file(config_path)


class TestNextKeptName:
    def test_skips_every_name_that_exists(self, config_path: Path) -> None:
        assert next_kept_name(config_path) == "mimirheim.yaml.invalid-1"
        (config_path.parent / "mimirheim.yaml.invalid-1").write_text("earlier")
        # A dangling link is a name in use as well.
        (config_path.parent / "mimirheim.yaml.invalid-2").symlink_to("nowhere")
        assert next_kept_name(config_path) == "mimirheim.yaml.invalid-3"


class TestReplaceKeepingOriginal:
    def test_writes_the_new_file_and_keeps_the_old_one(self, config_path: Path) -> None:
        replace_keeping_original(config_path, {"mqtt": {"host": "broker"}}, "mimirheim.yaml.invalid-1")

        kept = config_path.parent / "mimirheim.yaml.invalid-1"
        assert config_path.read_text() == "mqtt:\n  host: broker\n"
        assert kept.read_text() == _BROKEN
        assert sorted(p.name for p in config_path.parent.iterdir()) == [
            "mimirheim.yaml",
            "mimirheim.yaml.invalid-1",
        ]

    @pytest.mark.parametrize("mode", [0o600, 0o640, 0o664])
    def test_both_files_get_the_permissions_of_the_original(self, config_path: Path, mode: int) -> None:
        config_path.chmod(mode)
        replace_keeping_original(config_path, {"a": 1}, "mimirheim.yaml.invalid-1")
        for path in config_path.parent.iterdir():
            assert stat.S_IMODE(path.stat().st_mode) == mode, path.name

    def test_no_file_is_ever_wider_open_than_the_original(
        self, config_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        config_path.chmod(0o600)
        real_fsync = os.fsync
        modes: list[int] = []

        def watch(fd: int) -> None:
            modes.extend(stat.S_IMODE(p.stat().st_mode) for p in config_path.parent.iterdir())
            real_fsync(fd)

        monkeypatch.setattr(os, "fsync", watch)
        replace_keeping_original(config_path, {"a": 1}, "mimirheim.yaml.invalid-1")
        assert modes and set(modes) == {0o600}

    def test_never_overwrites_an_earlier_kept_file(self, config_path: Path) -> None:
        kept = config_path.parent / "mimirheim.yaml.invalid-1"
        kept.write_text("earlier")

        with pytest.raises(FileExistsError):
            replace_keeping_original(config_path, {"a": 1}, kept.name)

        assert kept.read_text() == "earlier"
        assert config_path.read_text() == _BROKEN
        assert len(list(config_path.parent.iterdir())) == 2

    def test_the_old_file_is_on_disk_before_the_new_one_takes_its_place(
        self, config_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        kept = config_path.parent / "mimirheim.yaml.invalid-1"
        synced: list[int] = []
        real_fsync, real_replace = os.fsync, os.replace

        def fsync(fd: int) -> None:
            synced.append(os.fstat(fd).st_ino)
            real_fsync(fd)

        def replace(source: Path, target: Path) -> None:
            assert kept.read_text() == _BROKEN
            assert {kept.stat().st_ino, Path(source).stat().st_ino, kept.parent.stat().st_ino} <= set(synced)
            real_replace(source, target)

        monkeypatch.setattr(os, "fsync", fsync)
        monkeypatch.setattr(os, "replace", replace)
        replace_keeping_original(config_path, {"a": 1}, kept.name)
        assert config_path.read_text() == "a: 1\n"

    @pytest.mark.parametrize("function", ["fsync", "fchmod", "replace", "open"])
    @pytest.mark.parametrize("failing_call", [1, 2, 3])
    def test_a_failure_leaves_the_original_and_nothing_else(
        self, config_path: Path, monkeypatch: pytest.MonkeyPatch, function: str, failing_call: int
    ) -> None:
        real: Callable[..., object] = getattr(os, function)
        calls = 0
        replaced = False
        real_replace = os.replace

        def fail(*args: object, **kwargs: object) -> object:
            nonlocal calls
            calls += 1
            if calls == failing_call:
                raise OSError(28, "No space left on device")
            return real(*args, **kwargs)

        def note_replace(source: Path, target: Path) -> None:
            nonlocal replaced
            real_replace(source, target)
            replaced = True

        if function != "replace":
            monkeypatch.setattr(os, "replace", note_replace)
        monkeypatch.setattr(os, function, fail)
        try:
            replace_keeping_original(config_path, {"a": 1}, "mimirheim.yaml.invalid-1")
        except OSError:
            assert not replaced
            assert config_path.read_text() == _BROKEN
            assert [p.name for p in config_path.parent.iterdir()] == ["mimirheim.yaml"]
        else:
            assert (config_path.parent / "mimirheim.yaml.invalid-1").read_text() == _BROKEN
            assert config_path.read_text() == "a: 1\n"


class _Broker(BaseModel):
    model_config = ConfigDict(extra="forbid")

    port: int = Field(default=1883, ge=1)
    password: str | None = None


class _Battery(BaseModel):
    model_config = ConfigDict(extra="forbid")

    capacity_kwh: float


class _Settings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    mqtt: _Broker
    topic: str
    batteries: dict[str, _Battery] = {}


class TestDescribeValidationError:
    @pytest.mark.parametrize(
        ("settings", "expected"),
        [
            pytest.param(
                {"mqtt": {"password": "hunter2"}}, "topic: Field required", id="missing"
            ),
            pytest.param(
                {"mqtt": {"port": "hunter2"}, "topic": "a"},
                "mqtt.port: Input should be a valid integer, unable to parse string as an integer",
                id="wrong type",
            ),
            pytest.param(
                {"mqtt": {"port": 0}, "topic": "a"},
                "mqtt.port: Input should be greater than or equal to 1",
                id="out of range",
            ),
            pytest.param(
                {"mqtt": {}, "topic": "a", "batteries": {"Home 1": {}}},
                "batteries.Home 1.capacity_kwh: Field required",
                id="device",
            ),
            pytest.param(
                {"mqtt": {"pasword": "hunter2"}, "topic": "a"},
                "mqtt.pasword: Extra inputs are not permitted",
                id="misspelled name",
            ),
            pytest.param(
                {"mqtt": {"password:hunter2": None}, "topic": "a"},
                "mqtt.(name not shown): Extra inputs are not permitted",
                id="no space after the colon",
            ),
            pytest.param(
                {"mqtt": {"password": None, "hunter2": None}, "topic": "a"},
                "mqtt.(name not shown): Extra inputs are not permitted",
                id="comma after the colon",
            ),
            pytest.param(
                {"mqtt": {1234: "x"}, "topic": "a"},
                "mqtt.(name not shown): Keys should be strings",
                id="number as a name",
            ),
        ],
    )
    def test_it_names_the_setting_and_the_fault_but_no_value(
        self, settings: dict[str, object], expected: str
    ) -> None:
        with pytest.raises(ValidationError) as caught:
            _Settings.model_validate(settings)
        assert describe_validation_error(caught.value) == expected

    def test_every_wrong_setting_has_its_own_line(self) -> None:
        with pytest.raises(ValidationError) as caught:
            _Settings.model_validate({"mqtt": {"port": "x"}})
        assert len(describe_validation_error(caught.value).splitlines()) == 2


class TestDescribeFailure:
    def test_every_error_in_the_chain_has_its_place_and_kind_but_no_message(self) -> None:
        secret = "hunter2"

        def look_up(value: str) -> None:
            try:
                raise KeyError(value)
            except KeyError as exc:
                raise RuntimeError(value) from exc

        with pytest.raises(RuntimeError) as caught:
            look_up(secret)

        text = describe_failure(caught.value)
        assert text.index("KeyError") < text.rindex("RuntimeError")
        assert "in look_up" in text
        assert "hunter2" not in text

    def test_the_reason_of_the_operating_system_is_shown(self) -> None:
        assert "OSError (No space left on device)" in describe_failure(
            OSError(errno.ENOSPC, "No space left on device")
        )

    def test_a_validation_error_names_the_fields(self) -> None:
        with pytest.raises(ValidationError) as caught:
            _Settings.model_validate({"mqtt": {"port": "hunter2"}, "topic": "a"})
        assert describe_failure(caught.value) == describe_validation_error(caught.value)
