"""Tests for the atomic, comment-preserving YAML write utility."""

import os
import stat
import struct
from collections.abc import Callable
from pathlib import Path
from unittest.mock import patch

import pytest
from pydantic import BaseModel, ConfigDict
from ruamel.yaml import YAML

from mimirheim_shared.atomic_write import overlay_values, write_yaml_preserving_comments

FIXTURE_PATH = Path(__file__).parent / "fixtures" / "sample_config.yaml"


class _ToyBattery(BaseModel):
    model_config = ConfigDict(extra="forbid")

    capacity_kwh: float
    note: str = ""


class _ToyMqtt(BaseModel):
    model_config = ConfigDict(extra="forbid")

    host: str


class _ToyConfigWithNamedCollection(BaseModel):
    """A Named Collection (``batteries``) alongside a plain nested object
    (``mqtt``), so a test can assert the two are overlaid differently."""

    model_config = ConfigDict(extra="forbid")

    mqtt: _ToyMqtt
    batteries: dict[str, _ToyBattery]


def _read_raw(path: Path) -> str:
    return path.read_text()


def test_preserves_comments_on_update(tmp_path: Path) -> None:
    config_file = tmp_path / "config.yaml"
    config_file.write_text(FIXTURE_PATH.read_text())

    write_yaml_preserving_comments(config_file, {"battery": {"capacity_kwh": 15.0}})

    raw = _read_raw(config_file)
    assert "# Top-level system configuration" in raw
    assert "# broker address" in raw
    assert "# usable capacity" in raw

    yaml = YAML()
    with config_file.open() as fh:
        data = yaml.load(fh)
    assert data["battery"]["capacity_kwh"] == 15.0
    assert data["mqtt"]["host"] == "localhost"


def test_updates_nested_values_without_disturbing_siblings(tmp_path: Path) -> None:
    config_file = tmp_path / "config.yaml"
    config_file.write_text(FIXTURE_PATH.read_text())

    write_yaml_preserving_comments(config_file, {"mqtt": {"port": 8883}})

    yaml = YAML()
    with config_file.open() as fh:
        data = yaml.load(fh)
    assert data["mqtt"]["port"] == 8883
    assert data["mqtt"]["host"] == "localhost"
    assert data["battery"]["capacity_kwh"] == 10.0


def test_creates_new_file_when_absent(tmp_path: Path) -> None:
    config_file = tmp_path / "new_config.yaml"

    write_yaml_preserving_comments(config_file, {"battery": {"capacity_kwh": 5.0}})

    yaml = YAML()
    with config_file.open() as fh:
        data = yaml.load(fh)
    assert data["battery"]["capacity_kwh"] == 5.0


def test_write_is_atomic_no_temp_file_left_on_success(tmp_path: Path) -> None:
    config_file = tmp_path / "config.yaml"
    config_file.write_text(FIXTURE_PATH.read_text())

    write_yaml_preserving_comments(config_file, {"battery": {"capacity_kwh": 20.0}})

    leftover_tmp_files = [p for p in tmp_path.iterdir() if p.name != "config.yaml"]
    assert leftover_tmp_files == []


def test_overlay_values_merges_nested_dicts_in_place() -> None:
    document = {"mqtt": {"host": "localhost", "port": 1883}, "battery": {"capacity_kwh": 10.0}}

    overlay_values(document, {"battery": {"capacity_kwh": 15.0}})

    assert document == {
        "mqtt": {"host": "localhost", "port": 1883},
        "battery": {"capacity_kwh": 15.0},
    }


def test_overlay_values_replaces_non_dict_values_outright() -> None:
    document = {"deferrable_loads": {"a": {"x": 1}}}

    overlay_values(document, {"deferrable_loads": ["not", "a", "dict", "anymore"]})

    assert document == {"deferrable_loads": ["not", "a", "dict", "anymore"]}


def test_overlay_values_still_merges_dicts_key_by_key_when_no_model_is_given() -> None:
    """Backward compatibility: a caller with no model context (the pre-ticket-06
    behaviour) gets the old key-by-key dict merge for every dict-valued field,
    Named Collection or not."""
    document = {"batteries": {"battery_main": {"capacity_kwh": 10.0}, "battery_old": {"capacity_kwh": 1.0}}}

    overlay_values(document, {"batteries": {"battery_main": {"capacity_kwh": 15.0}}})

    assert document["batteries"]["battery_old"] == {"capacity_kwh": 1.0}


def test_overlay_values_drops_stale_entries_from_a_named_collection_field_when_model_is_given() -> None:
    """A Named Collection field (a Dict[str, Model] field on ``model``) gets
    every on-disk entry key absent from the submission dropped, so a
    submission with a different key set (an entry removed or renamed)
    actually drops the stale key instead of leaving it behind forever. See
    ADR-0008."""
    document = {
        "mqtt": {"host": "localhost"},
        "batteries": {"battery_main": {"capacity_kwh": 10.0}, "battery_old": {"capacity_kwh": 1.0}},
    }

    overlay_values(
        document,
        {"batteries": {"battery_main": {"capacity_kwh": 15.0}, "battery_new": {"capacity_kwh": 5.0}}},
        _ToyConfigWithNamedCollection,
    )

    assert document["batteries"] == {
        "battery_main": {"capacity_kwh": 15.0},
        "battery_new": {"capacity_kwh": 5.0},
    }


def test_overlay_values_merges_a_surviving_named_collection_entrys_own_fields() -> None:
    """An entry key present both on disk and in the submission is merged
    recursively, not replaced outright, so an untouched sibling field on that
    surviving entry (and, for a ruamel document, its comment) is preserved --
    only a genuinely stale entry key is dropped."""
    document = {"batteries": {"battery_main": {"capacity_kwh": 10.0, "note": "keep me"}}}

    overlay_values(
        document, {"batteries": {"battery_main": {"capacity_kwh": 15.0}}}, _ToyConfigWithNamedCollection
    )

    assert document["batteries"]["battery_main"] == {"capacity_kwh": 15.0, "note": "keep me"}


def test_overlay_values_still_merges_a_plain_nested_object_field_when_model_is_given() -> None:
    """A field that is a nested object rather than a Named Collection (``mqtt``
    here) still merges key by key even when a model is supplied, so an update
    to one of its fields leaves untouched sibling fields alone."""
    document = {
        "mqtt": {"host": "localhost", "port": 1883},
        "batteries": {"battery_main": {"capacity_kwh": 10.0}},
    }

    overlay_values(document, {"mqtt": {"host": "otherhost"}}, _ToyConfigWithNamedCollection)

    assert document["mqtt"] == {"host": "otherhost", "port": 1883}


def test_original_file_untouched_if_dump_fails(tmp_path: Path) -> None:
    config_file = tmp_path / "config.yaml"
    config_file.write_text(FIXTURE_PATH.read_text())
    original = _read_raw(config_file)

    with patch("mimirheim_shared.atomic_write._yaml.dump", side_effect=OSError("disk full")):
        with pytest.raises(OSError):
            write_yaml_preserving_comments(config_file, {"battery": {"capacity_kwh": 999.0}})

    assert _read_raw(config_file) == original
    leftover_tmp_files = [p for p in tmp_path.iterdir() if p.name != "config.yaml"]
    assert leftover_tmp_files == []


# The extended attribute in which Linux keeps an access control list, and one
# list: the owner and the user 12345 can read, the group of the file cannot.
# The mode of a file with this list reads as 0640.
_ACL = "system.posix_acl_access"
_ACL_ONE_USER = struct.pack("<I", 2) + b"".join(
    struct.pack("<HHI", tag, permissions, number)
    for tag, permissions, number in [
        (0x01, 6, 0xFFFFFFFF),  # the owner
        (0x02, 4, 12345),  # one other user
        (0x04, 0, 0xFFFFFFFF),  # the group of the file
        (0x10, 4, 0xFFFFFFFF),  # the most that the two above can get
        (0x20, 0, 0xFFFFFFFF),  # everyone else
    ]
)


def _mode(path: Path) -> int:
    return stat.S_IMODE(path.stat().st_mode)


def _set_acl(path: Path, name: str = _ACL) -> None:
    try:
        os.setxattr(path, name, _ACL_ONE_USER)
    except (AttributeError, OSError):
        pytest.skip("this file system has no access control lists")


def _pretend_other_owner(monkeypatch: pytest.MonkeyPatch, path: Path, uid: int, gid: int) -> None:
    """Make ``path`` look like the file of another user. A test cannot create one without root."""
    real_stat = Path.stat

    def fake_stat(self: Path, **kwargs: bool) -> os.stat_result:
        result = real_stat(self, **kwargs)
        if self != path:
            return result
        fields = list(result[:10])
        fields[stat.ST_UID], fields[stat.ST_GID] = uid, gid
        return os.stat_result(fields)

    monkeypatch.setattr(Path, "stat", fake_stat)


class TestPermissions:
    """A configuration file can hold a password, so a save must not open it up."""

    @pytest.fixture
    def config_file(self, tmp_path: Path) -> Path:
        path = tmp_path / "config.yaml"
        path.write_text("port: 1\n")
        path.chmod(0o640)
        return path

    @pytest.mark.parametrize("mode", [0o600, 0o640, 0o644, 0o660, 0o666])
    def test_a_save_keeps_the_mode(self, config_file: Path, mode: int) -> None:
        config_file.chmod(mode)
        write_yaml_preserving_comments(config_file, {"port": 2})
        assert config_file.read_text() == "port: 2\n"
        assert _mode(config_file) == mode

    def test_a_new_file_is_only_for_its_owner(self, tmp_path: Path) -> None:
        path = tmp_path / "new.yaml"
        previous = os.umask(0)
        try:
            write_yaml_preserving_comments(path, {"port": 2})
        finally:
            os.umask(previous)
        assert _mode(path) == 0o600

    def test_the_new_file_is_never_wider_open_than_the_old_one(
        self, config_file: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Looks at every file in the directory before and after each step that can matter."""
        seen: set[int] = set()

        def watched(function: Callable[..., object]) -> Callable[..., object]:
            def call(*args: object, **kwargs: object) -> object:
                seen.update(_mode(file) for file in config_file.parent.iterdir())
                result = function(*args, **kwargs)
                seen.update(_mode(file) for file in config_file.parent.iterdir())
                return result

            return call

        for name in ("fchmod", "fchown", "replace", "fdopen"):
            monkeypatch.setattr(os, name, watched(getattr(os, name)))
        previous = os.umask(0)
        try:
            write_yaml_preserving_comments(config_file, {"port": 2})
        finally:
            os.umask(previous)
        assert seen == {0o600, 0o640}

    def test_the_owner_and_group_are_set_before_the_mode(
        self, config_file: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The other order would show the file to the group of the process for a moment."""
        steps: list[tuple[str, tuple[int, ...]]] = []
        _pretend_other_owner(monkeypatch, config_file, 12345, os.getgid())
        real_fchmod = os.fchmod
        monkeypatch.setattr(os, "fchown", lambda _fd, *ids: steps.append(("fchown", ids)))
        monkeypatch.setattr(
            os, "fchmod", lambda fd, mode: (steps.append(("fchmod", (mode,))), real_fchmod(fd, mode))
        )
        write_yaml_preserving_comments(config_file, {"port": 2})
        assert steps[0] == ("fchown", (12345, os.getgid()))
        assert steps[-1] == ("fchmod", (0o640,))

    @pytest.mark.parametrize(
        ("mode", "expected"),
        [(0o640, 0o600), (0o644, 0o644), (0o604, 0o600), (0o666, 0o666), (0o060, 0o600)],
    )
    def test_another_group_gets_no_more_than_everyone_had(
        self,
        config_file: Path,
        monkeypatch: pytest.MonkeyPatch,
        caplog: pytest.LogCaptureFixture,
        mode: int,
        expected: int,
    ) -> None:
        """If the old group cannot be kept, the group of the process takes its place.

        Members of that group had the access of everyone else, and members of
        the old group become everyone else. Neither may gain anything.
        """
        _pretend_other_owner(monkeypatch, config_file, 12345, 12345)

        def refuse(*_args: object) -> None:
            raise PermissionError(1, "Operation not permitted")

        monkeypatch.setattr(os, "fchown", refuse)
        real_stat = Path.stat
        monkeypatch.setattr(
            Path,
            "stat",
            lambda self, **kwargs: (
                os.stat_result([stat.S_IFREG | mode, *real_stat(self, **kwargs)[1:10]])
                if self == config_file
                else real_stat(self, **kwargs)
            ),
        )
        write_yaml_preserving_comments(config_file, {"port": 2})
        monkeypatch.undo()
        assert config_file.read_text() == "port: 2\n"
        assert _mode(config_file) == expected
        assert "old owner" in caplog.text

    def test_the_group_is_kept_if_only_the_owner_cannot_be(
        self, config_file: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A process may give its file to another group that it is a member of."""
        _pretend_other_owner(monkeypatch, config_file, 12345, os.getgid())
        calls: list[tuple[int, int]] = []

        def only_group(_descriptor: int, uid: int, gid: int) -> None:
            calls.append((uid, gid))
            if uid != -1:
                raise PermissionError(1, "Operation not permitted")

        monkeypatch.setattr(os, "fchown", only_group)
        write_yaml_preserving_comments(config_file, {"port": 2})
        monkeypatch.undo()
        assert calls == [(12345, os.getgid()), (-1, os.getgid())]
        assert _mode(config_file) == 0o640

    def test_a_save_works_where_modes_cannot_be_changed(
        self, config_file: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        def refuse(*_args: object) -> None:
            raise OSError(95, "Operation not supported")

        monkeypatch.setattr(os, "fchmod", refuse)
        write_yaml_preserving_comments(config_file, {"port": 2})
        assert config_file.read_text() == "port: 2\n"
        assert _mode(config_file) == 0o600

    def test_an_access_control_list_is_kept(self, config_file: Path) -> None:
        """Without its list, a file with mode 0640 would be open to its whole group."""
        _set_acl(config_file)
        assert _mode(config_file) == 0o640
        write_yaml_preserving_comments(config_file, {"port": 2})
        assert os.getxattr(config_file, _ACL) == _ACL_ONE_USER
        assert _mode(config_file) == 0o640

    def test_a_list_that_cannot_be_kept_leaves_access_for_the_owner_only(
        self, config_file: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _set_acl(config_file)

        def refuse(*_args: object) -> None:
            raise OSError(95, "Operation not supported")

        monkeypatch.setattr(os, "setxattr", refuse)
        write_yaml_preserving_comments(config_file, {"port": 2})
        assert _mode(config_file) == 0o600

    def test_a_list_is_not_kept_for_another_group(
        self, config_file: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The list can refuse the old group something that everyone else has."""
        _set_acl(config_file)
        config_file.chmod(0o644)
        _pretend_other_owner(monkeypatch, config_file, os.getuid(), 12345)

        def refuse(*_args: object) -> None:
            raise PermissionError(1, "Operation not permitted")

        monkeypatch.setattr(os, "fchown", refuse)
        write_yaml_preserving_comments(config_file, {"port": 2})
        monkeypatch.undo()
        assert _mode(config_file) == 0o600

    def test_the_default_list_of_the_directory_gives_no_access(self, config_file: Path) -> None:
        """A new file gets that list. The old file did not have it."""
        _set_acl(config_file.parent, "system.posix_acl_default")
        write_yaml_preserving_comments(config_file, {"port": 2})
        assert _ACL not in os.listxattr(config_file)
        assert _mode(config_file) == 0o640

    @pytest.mark.skipif(os.geteuid() == 0, reason="root can write everywhere")
    def test_a_read_only_directory_leaves_the_file_as_it_was(self, config_file: Path) -> None:
        config_file.parent.chmod(0o500)
        try:
            with pytest.raises(PermissionError):
                write_yaml_preserving_comments(config_file, {"port": 2})
            assert [file.name for file in config_file.parent.iterdir()] == ["config.yaml"]
        finally:
            config_file.parent.chmod(0o700)
        assert config_file.read_text() == "port: 1\n"
        assert _mode(config_file) == 0o640

    def test_no_copy_stays_behind_after_any_failure(self, config_file: Path) -> None:
        """The copy can hold a password, also after an error that is not an OSError."""
        with patch("mimirheim_shared.atomic_write._yaml.dump", side_effect=ValueError):
            with pytest.raises(ValueError):
                write_yaml_preserving_comments(config_file, {"port": 2})
        assert [file.name for file in config_file.parent.iterdir()] == ["config.yaml"]
        assert config_file.read_text() == "port: 1\n"
