"""Atomic, comment-preserving YAML writes shared by every Config Owner.

Every Config Owner's own ``validate_and_write`` implementation uses this
utility to persist a validated set of Candidate Values to its configuration
file. It is not reimplemented per Config Owner.

It merges nested mappings key by key so that comments on sibling keys
survive an update to one field. A list in the incoming values replaces the
existing list. ``update_lists`` keeps the comments of that list where it can.

A file that is replaced keeps its owner, group and mode, because it can hold a
password. ``copy_permissions`` does that, and ``config_repair`` uses it too.

The new text is read again before it replaces the file. If a program would read
other settings from it, nothing is saved. ``text_with`` does that.
"""

from __future__ import annotations

import logging
import os
import stat
import tempfile
from collections.abc import Iterator, Sequence
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel
from ruamel.yaml import YAML

from mimirheim_shared.field_shape import FieldShape, derive_field_shape, nested_model_of
from mimirheim_shared.remove_settings import (
    MISSING,
    SettingNotRemovableError,
    document_without,
    dump_text,
    find_setting,
    settings_without,
)
from mimirheim_shared.rename_entries import Rename, document_renamed, settings_renamed
from mimirheim_shared.update_lists import difference, document_with_lists, has_settings, read_settings
from mimirheim_shared.yaml_text import is_kept, new_yaml

logger = logging.getLogger(__name__)

# The extended attribute in which Linux keeps the access control list of a file.
_ACCESS_LIST = "system.posix_acl_access"


class SettingsNotKeptError(Exception):
    """The new text of a file does not have exactly the settings that it must have.

    The message names a setting and never its value.
    """


def text_with(document: Any, settings: dict[str, Any], round_trip: YAML | None = None) -> str:
    """Return the text for a file, after reading it again to see that it has ``settings``.

    Args:
        document: Plain values, or a document that ruamel.yaml read.
        settings: What a program must read from the text, with the same types.
        round_trip: The ruamel.yaml instance that read the document, if any.

    Raises:
        SettingsNotKeptError: If a program would read something else.
    """
    text = dump_text(document, round_trip or new_yaml())
    path = difference(read_settings(text), settings)
    if path is not None:
        raise SettingsNotKeptError(
            f"{'.'.join(path) or 'The file'}: The new file would have another value here than it must have. "
            "This happens if the setting is linked to another part of the file. Change it by hand. "
            "Nothing was saved."
        )
    return text


def copy_permissions(source: Path, descriptor: int) -> None:
    """Give an open file the permissions of ``source``, or fewer.

    The open file must be accessible for its owner only, as ``tempfile.mkstemp``
    makes it. It is at no moment accessible for a user who cannot access
    ``source``, except for the user of this process.

    What this process may not set is left out, with a warning, and the mode is
    then reduced so that nobody gains access.

    Args:
        source: The file to copy the owner, group, mode and access control list
            from.
        descriptor: The open file to change.

    Raises:
        OSError: If ``source`` cannot be read.
    """
    wanted = source.stat()
    mode = stat.S_IMODE(wanted.st_mode)

    # Before the mode, because the mode would open the file to the group of
    # this process. Changing the owner can also clear bits of the mode.
    current = os.fstat(descriptor)
    if (current.st_uid, current.st_gid) != (wanted.st_uid, wanted.st_gid):
        current = _copy_owner(descriptor, wanted)
    if current.st_uid != wanted.st_uid:
        # This process is the owner now. It must be able to read the file at
        # its next start, also if only the old group gave it access.
        mode = mode & 0o777 | 0o600
    group_kept = current.st_gid == wanted.st_gid
    if not group_kept:
        # Members of the new group were among "everyone else", and members of
        # the old group are now. Both get only what both had.
        both = (mode >> 3) & mode & 0o7
        mode = mode & 0o700 | both << 3 | both

    access_list = _read_access_list(source)
    if access_list is None or not group_kept:
        # The new file can have a list from the default of the directory. The
        # mode set below would put that list into effect.
        if _read_access_list(descriptor) is not None:
            os.removexattr(descriptor, _ACCESS_LIST)
        if access_list is not None:
            mode &= 0o700
    else:
        try:
            os.setxattr(descriptor, _ACCESS_LIST, access_list)
        except OSError:
            # The mode of a file with a list shows more than its group has.
            logger.warning("Could not copy the access control list of %s.", source)
            mode &= 0o700

    # Skipped if there is nothing to do, because some network file systems
    # refuse every change.
    if stat.S_IMODE(os.fstat(descriptor).st_mode) != mode:
        try:
            os.fchmod(descriptor, mode)
        except OSError as exc:
            logger.warning("Could not give the new file the mode of %s: %s.", source, exc.strerror)


def _copy_owner(descriptor: int, wanted: os.stat_result) -> os.stat_result:
    """Set the owner and group in ``wanted`` as far as possible and return the result."""
    try:
        os.fchown(descriptor, wanted.st_uid, wanted.st_gid)
    except OSError:
        # Only root can give a file away, and some file systems have no owners.
        logger.warning("Could not give the new configuration file its old owner.")
        try:
            # A process may use every group that it is a member of.
            os.fchown(descriptor, -1, wanted.st_gid)
        except OSError:
            logger.warning("Could not give the new configuration file its old group.")
    return os.fstat(descriptor)


def _read_access_list(file: Path | int) -> bytes | None:
    """Return the access control list of a file, or None if it has only a mode."""
    try:
        return os.getxattr(file, _ACCESS_LIST)
    except (AttributeError, OSError):
        # AttributeError: only Linux has this function.
        return None


def write_yaml_preserving_comments(
    file_path: Path,
    values: dict[str, Any],
    model: type[BaseModel] | None = None,
    removed: Sequence[Sequence[str]] = (),
    renamed: Sequence[Rename] = (),
) -> None:
    """Atomically overlay ``values`` onto the YAML file at ``file_path``.

    Loads the existing file, if any, with ruamel.yaml's round-trip loader so
    comments and key order survive, overlays ``values`` onto it (recursing
    into matching nested dicts, replacing everything else), then writes the
    result to a temp file in the same directory and renames it over the
    original. The rename is atomic on POSIX filesystems: a crash mid-write
    leaves the original file untouched rather than truncated.

    The file keeps its permissions, see ``copy_permissions``. A file that did
    not exist gets mode 0600.

    Args:
        file_path: The YAML file to update. Created if it does not exist.
        values: The values to overlay onto the existing document.
        model: The Config Owner's validation model, passed through to
            ``overlay_values`` so a Named Collection field is replaced
            wholesale rather than merged key by key. See ``overlay_values``.
        removed: The paths of settings to remove from the file (ADR-0018).
        renamed: The entries of Named Collections that get another name, before
            ``values`` and ``removed`` are applied (ADR-0019).

    Raises:
        EntryNotRenamableError: If one of ``renamed`` cannot get its name. The
            file is left untouched.
        SettingNotRemovableError: If one of ``removed`` cannot be removed
            without changing something else. The file is left untouched.
        SettingsNotKeptError: If the programs would read something else from the
            new file than they must. The file is left untouched.
        OSError: If writing the temp file or renaming it over ``file_path``
            fails. The original file is left untouched and the temp file is
            removed.
    """
    round_trip = new_yaml()
    exists = file_path.exists()
    if exists:
        text = file_path.read_text()
        document = round_trip.load(text)
        settings = yaml.safe_load(text)
        if settings is None:
            document, settings = {}, {}
    else:
        document, settings = {}, {}

    if renamed:
        document = document_renamed(document, renamed, round_trip)
        settings = settings_renamed(settings, renamed)
    for path in list(_stale_entries(document, values, model)):
        try:
            document = document_without(document, [path], round_trip)
        except SettingNotRemovableError:
            # Linked to another part of the file. overlay_values removes it, and
            # with it the comment above the next entry.
            continue
    settings = unlinked(settings)
    overlay_values(settings, values, model)
    document = _with_values(document, values, model, settings, round_trip)
    if removed:
        document = document_without(document, removed, round_trip)
        for setting in removed:
            if find_setting(settings, setting) is not MISSING:
                settings = settings_without(settings, setting)
    text = text_with(document, settings, round_trip)

    fd, tmp_name = tempfile.mkstemp(dir=file_path.parent, suffix=".tmp")
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w") as fh:
            if exists:
                copy_permissions(file_path, fh.fileno())
            fh.write(text)
        os.replace(tmp_path, file_path)
    except BaseException:
        # Not only OSError: the copy can hold a password, so it never stays.
        tmp_path.unlink(missing_ok=True)
        raise


def _with_values(
    document: Any,
    values: dict[str, Any],
    model: type[BaseModel] | None,
    settings: dict[str, Any],
    round_trip: YAML,
) -> Any:
    """Return the document with ``values``, and with the comments of its lists if possible.

    ``settings`` is what a program must read from the result. A document with the
    comments of its lists is used only if that is so (ADR-0015).
    """
    with_comments, other_values = document_with_lists(document, values, round_trip)
    overlay_values(with_comments, other_values, model)
    if with_comments is not document:
        if has_settings(with_comments, settings, round_trip):
            return with_comments
        overlay_values(document, values, model)
    return document


def unlinked(value: Any) -> Any:
    """Return a copy of settings in which no two of them share a section or list.

    PyYAML gives a section with an anchor and its aliases as one object, so a
    change to one of them would change the others too.

    Args:
        value: Settings, as PyYAML read them.
    """
    if isinstance(value, dict):
        return {name: unlinked(setting) for name, setting in value.items()}
    return [unlinked(entry) for entry in value] if isinstance(value, list) else value


def _stale_entries(
    document: Any, values: dict[str, Any], model: type[BaseModel] | None, path: tuple[str, ...] = ()
) -> Iterator[tuple[str, ...]]:
    """Yield the path of each entry of a Named Collection that ``values`` does not have.

    ``overlay_values`` would remove it as well, but not without the comment above
    the next entry, which ruamel.yaml keeps with the entry before it.
    """
    for key, value in values.items():
        model_field = model.model_fields.get(key) if model is not None else None
        if model_field is None or not isinstance(document.get(key), dict) or not isinstance(value, dict):
            continue
        nested_model = nested_model_of(model_field.annotation)
        if derive_field_shape(model_field.annotation) is not FieldShape.NAMED_COLLECTION:
            yield from _stale_entries(document[key], value, nested_model, (*path, key))
            continue
        for name, entry in document[key].items():
            if name not in value:
                yield (*path, key, name)
            elif isinstance(entry, dict) and isinstance(value[name], dict):
                yield from _stale_entries(entry, value[name], nested_model, (*path, key, name))


def overlay_values(document: Any, values: dict[str, Any], model: type[BaseModel] | None = None) -> None:
    """Recursively write ``values`` into ``document`` in place.

    A key present as a dict (or ``dict``-like mapping, e.g. a ruamel
    ``CommentedMap``) in both ``document`` and ``values`` is merged
    recursively rather than replaced outright, so unrelated sibling keys (and,
    for a ruamel document, their comments) under that key survive an update to
    one of its fields. Public so a Config Owner's ``validate_and_write`` can
    also merge Candidate Values onto its current on-disk configuration before
    validating: Candidate Values may be a partial update (see ``values``
    above), and validating them in isolation would reject an update to one
    field of an otherwise-required nested section.

    A Named Collection field (a ``Dict[str, Model]`` field on ``model``) gets
    one further rule on top of that merge: Candidate Values for it always
    carry the complete surviving set of entries (ADR-0008), so any on-disk
    entry key missing from ``values`` is dropped from ``document`` -- an
    entry removed or renamed in the Config Editor must actually disappear on
    write, not be left behind forever by an ordinary key-by-key merge. An
    entry key present in both is still merged recursively rather than
    replaced outright, so an untouched sibling field (and its comment) on a
    surviving entry is preserved exactly like any other nested object's
    field would be; only a genuinely stale key is dropped. This distinction
    needs ``model``: a plain dict cannot tell a Named Collection's own
    entries apart from a nested object's own fields on structure alone.

    Args:
        document: The mapping to update in place. Typically either a plain
            ``dict`` (validation) or a ruamel round-trip-loaded document
            (writing).
        values: The values to overlay onto ``document``.
        model: The pydantic model ``document``/``values`` are shaped like, at
            this recursion depth. None (the default) preserves the original,
            shape-unaware merge-every-dict behaviour, e.g. for a caller with
            no model context.
    """
    for key, value in values.items():
        model_field = model.model_fields.get(key) if model is not None else None
        shape = derive_field_shape(model_field.annotation) if model_field is not None else None
        nested_model = nested_model_of(model_field.annotation) if model_field is not None else None

        if not isinstance(document.get(key), dict) or not isinstance(value, dict):
            if not is_kept(document.get(key), value):
                document[key] = value
            continue

        existing = document[key]
        if shape is FieldShape.NAMED_COLLECTION:
            _overlay_named_collection_entries(existing, value, nested_model)
            continue

        overlay_values(existing, value, nested_model)


def _overlay_named_collection_entries(
    existing: Any, entries: dict[str, Any], entry_model: type[BaseModel] | None
) -> None:
    """Overlay a Named Collection's own entries dict onto ``existing`` in place.

    An entry key is not a field name of any pydantic model (it is the
    Named Collection's own dict key, e.g. a battery's name), so it cannot be
    dispatched through ``overlay_values``'s own model-field lookup the way an
    ordinary nested object's fields are: this is a dedicated helper rather
    than a recursive ``overlay_values`` call on ``entries`` itself.

    Args:
        existing: The Named Collection's current on-disk entries dict.
        entries: The complete surviving set of entries from Candidate Values
            (ADR-0008).
        entry_model: The Named Collection's own item model (e.g. the battery
            model), used so a surviving entry's own nested structure is
            still merged correctly, not just shallowly.
    """
    for stale_key in [entry_key for entry_key in existing if entry_key not in entries]:
        del existing[stale_key]

    for entry_key, entry_value in entries.items():
        if isinstance(existing.get(entry_key), dict) and isinstance(entry_value, dict):
            overlay_values(existing[entry_key], entry_value, entry_model)
        else:
            existing[entry_key] = entry_value

