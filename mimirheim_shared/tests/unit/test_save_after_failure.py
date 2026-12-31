"""A save that fails has no effect on the next save in the same process.

ruamel.yaml keeps its place in the document while it writes. If the disk is full
halfway, that state stays in the writer. The disk is really full here, as far as
the process can see: the operating system refuses to write past a size.
"""

from __future__ import annotations

import errno
import os
import resource
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest
import yaml

from mimirheim_shared.atomic_write import dump_yaml, write_yaml_preserving_comments
from mimirheim_shared.config_repair import replace_keeping_original

# More than the 8 kB that Python collects before it writes to the disk, so that
# the error comes in the middle of the document.
_LARGE = {f"setting_{number}": {"text": "x" * 50, "list": [1, 2]} for number in range(300)}


@contextmanager
def _full_disk(room: int) -> Iterator[None]:
    """Let this process write at most ``room`` bytes to a file. Works for root too."""
    soft, hard = resource.getrlimit(resource.RLIMIT_FSIZE)
    resource.setrlimit(resource.RLIMIT_FSIZE, (room, hard))
    try:
        yield
    finally:
        resource.setrlimit(resource.RLIMIT_FSIZE, (soft, hard))


@pytest.fixture
def config_path(tmp_path: Path) -> Path:
    path = tmp_path / "config.yaml"
    path.write_text("# my notes\nport: 1 # the port\n")
    return path


@pytest.mark.parametrize("room", [0, 10_000], ids=["no room at all", "room for a part"])
def test_a_save_works_after_a_full_disk(config_path: Path, room: int) -> None:
    before = config_path.read_text()

    with _full_disk(room), pytest.raises(OSError):
        write_yaml_preserving_comments(config_path, _LARGE)

    assert config_path.read_text() == before
    assert os.listdir(config_path.parent) == ["config.yaml"]

    write_yaml_preserving_comments(config_path, {"port": 2})
    assert config_path.read_text() == "# my notes\nport: 2 # the port\n"


@pytest.mark.parametrize("room", [0, 10_000], ids=["no room at all", "room for a part"])
def test_a_broken_file_can_be_replaced_after_a_full_disk(config_path: Path, room: int) -> None:
    broken = "port: 'never closed\n"
    config_path.write_text(broken)

    with _full_disk(room), pytest.raises(OSError):
        replace_keeping_original(config_path, _LARGE, "config.yaml.invalid-1")

    assert config_path.read_text() == broken
    assert os.listdir(config_path.parent) == ["config.yaml"]

    replace_keeping_original(config_path, {"port": 2}, "config.yaml.invalid-1")
    assert config_path.read_text() == "port: 2\n"
    assert (config_path.parent / "config.yaml.invalid-1").read_text() == broken


@pytest.mark.skipif(not os.path.exists("/dev/full"), reason="this system has no /dev/full")
def test_the_writer_works_after_a_full_device(tmp_path: Path) -> None:
    with pytest.raises(OSError) as caught, open("/dev/full", "w") as device:
        dump_yaml(_LARGE, device)
    assert caught.value.errno == errno.ENOSPC

    with (tmp_path / "new.yaml").open("w") as stream:
        dump_yaml(_LARGE, stream)
    assert yaml.safe_load((tmp_path / "new.yaml").read_text()) == _LARGE


def test_a_save_works_after_a_value_that_yaml_cannot_hold(config_path: Path) -> None:
    before = config_path.read_text()

    with pytest.raises(Exception, match="cannot represent"):
        write_yaml_preserving_comments(config_path, {"a": {"b": [1, object()]}})

    assert config_path.read_text() == before
    assert os.listdir(config_path.parent) == ["config.yaml"]
    write_yaml_preserving_comments(config_path, {"port": 2})
    assert config_path.read_text() == "# my notes\nport: 2 # the port\n"


def test_the_yaml_version_of_one_file_has_no_effect_on_the_next(tmp_path: Path) -> None:
    old, new = tmp_path / "old.yaml", tmp_path / "new.yaml"
    old.write_text("%YAML 1.1\n---\nport: 1\n")
    new.write_text("answer: yes\nport: 1\n")

    write_yaml_preserving_comments(old, {"port": 2})
    write_yaml_preserving_comments(new, {"port": 2})

    assert new.read_text() == "answer: yes\nport: 2\n"


def test_two_saves_at_the_same_time_do_not_mix(tmp_path: Path) -> None:
    start = threading.Barrier(2)
    failures: list[BaseException] = []

    def save(name: str) -> None:
        path = tmp_path / name
        settings: dict[str, Any] = {key: {**value, "text": name} for key, value in _LARGE.items()}
        try:
            for _ in range(3):
                start.wait(timeout=20)
                write_yaml_preserving_comments(path, settings)
                assert yaml.load(path.read_text(), yaml.CSafeLoader) == settings
        except BaseException as exc:
            failures.append(exc)
            start.abort()

    threads = [threading.Thread(target=save, args=(name,)) for name in ("one.yaml", "two.yaml")]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert failures == []
