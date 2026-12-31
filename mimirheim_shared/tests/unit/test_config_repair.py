"""Tests for reading and replacing a configuration file that is not usable.

The replacement can destroy a user's file, so most tests here break one step of
it and check that the original is still there, byte for byte.
"""

import os
import stat
from collections.abc import Callable
from pathlib import Path

import pytest

from mimirheim_shared.config_repair import (
    ConfigFileError,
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
