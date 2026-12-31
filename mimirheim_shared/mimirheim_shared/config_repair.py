"""Reading a configuration file that may be unusable, and replacing such a file.

A Config Owner whose configuration file is not valid YAML stays reachable
(ADR-0009, ADR-0011), so that a user can repair it in the Config Editor. This
module says what is wrong with the file without quoting it, and replaces it
with a new one while keeping the old one under another name. See ADR-0016.
It also words the errors of settings and messages that do not validate, and
other failures for the log, again without quoting a value. ``config_service``,
the Config Editor and every Config Owner call it.

What this module does not do:
- It does not change a file that can be read. ``atomic_write`` does that, and
  keeps the comments.
- It does not validate settings, and does not ask for confirmation.
"""

from __future__ import annotations

import errno
import logging
import os
import tempfile
import traceback
from pathlib import Path
from typing import Any

import yaml
from pydantic import ValidationError
from yaml.parser import ParserError
from yaml.reader import ReaderError

from mimirheim_shared.atomic_write import copy_permissions, text_with

logger = logging.getLogger(__name__)

# Causes that PyYAML words without any text from the file. Every other cause is
# left out, because it can quote a value: "found undefined alias 'secret'".
_SAFE_CAUSES = {
    "mapping values are not allowed here",
    "could not find expected ':'",
    "found unexpected end of stream",
}


class ConfigFileError(Exception):
    """A configuration file has no usable settings.

    The message is safe to show and to log: it gives the place of the error and
    never text from the file, which can hold a password.
    """


def read_config_file(path: Path) -> dict[str, Any]:
    """Read the settings from a configuration file.

    Args:
        path: The YAML configuration file.

    Returns:
        The settings, or ``{}`` if the file is missing or empty.

    Raises:
        ConfigFileError: If the file is not valid YAML, or does not hold named
            settings.
        OSError: If the file exists but cannot be read.
    """
    try:
        # Not `path.exists()`, which also says no if a directory above the file
        # is closed. The user would see an empty configuration.
        settings = yaml.safe_load(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (yaml.YAMLError, ValueError, LookupError, AttributeError, RecursionError) as exc:
        # ValueError: text that is not UTF-8, or a date that does not exist.
        # LookupError and AttributeError: a value that does not fit its tag,
        # such as `!!bool text`. RecursionError: too many nested brackets.
        # `from None`: the original error quotes the file.
        raise ConfigFileError(f"The file is not valid YAML{describe_place(exc)}.") from None
    if settings is None:
        return {}
    if not isinstance(settings, dict) or not all(isinstance(key, str) for key in settings):
        raise ConfigFileError(
            "The file does not hold settings. Each line at the top level must start with the name "
            "of a setting and a colon."
        )
    return settings


def describe_place(exc: Exception) -> str:
    """Say where a YAML error is, without quoting the file.

    Args:
        exc: An error from PyYAML or ruamel.yaml, or a ``ValueError`` that one
            of them passed on.

    Returns:
        Text to put after a statement, such as ``": error at line 3, column 6"``.
        Empty if the error does not say where it is.
    """
    if isinstance(exc, UnicodeDecodeError):
        line = exc.object.count(b"\n", 0, exc.start) + 1
        return f": line {line} has a character that is not UTF-8"
    if isinstance(exc, ReaderError):
        return ": it has a character that YAML does not allow"

    mark = getattr(exc, "problem_mark", None)
    if mark is None:
        return ""
    text = f": error at line {mark.line + 1}, column {mark.column + 1}"
    start = getattr(exc, "context_mark", None)
    if start is not None and start.line != mark.line:
        # For a quote that is never closed, the error is at the end of the
        # file. The line where the quote starts is the useful one.
        text += f", in the part that starts at line {start.line + 1}"
    cause = getattr(exc, "problem", None) or ""
    # The parser names the kind of token that it found, never its text.
    if cause in _SAFE_CAUSES or (isinstance(exc, ParserError) and cause.startswith("expected ")):
        text += f" ({cause})"
    return text


def describe_validation_error(exc: ValidationError) -> str:
    """Say which settings are wrong and why, without quoting their values.

    The text of the error itself shows the value of every wrong setting. For a
    setting that is missing it shows the whole section, with a password that is
    correct.

    Args:
        exc: The error from validating the settings of a configuration file.

    Returns:
        One line per wrong setting, such as ``"mqtt.port: Input should be a
        valid integer"``. The message of a validator is included as it is, so a
        validator must not quote a setting that can hold a secret.
    """
    lines = []
    for error in exc.errors(include_url=False):
        names = [str(part) for part in error["loc"]]
        # The last name can be text from the file. A name without a value may be
        # a value that lost its name: `{password: , secret}`.
        if error["type"] == "invalid_key" or (
            error["type"] == "extra_forbidden" and error["input"] is None
        ):
            names[-1] = ""
        place = ".".join(name if _is_plain_name(name) else "(name not shown)" for name in names)
        lines.append(f"{place}: {error['msg']}" if place else error["msg"])
    return "\n".join(lines)


def describe_failure(exc: BaseException) -> str:
    """Describe an error for the log, without the values that its message can quote.

    Use it instead of ``logger.exception`` where a configuration is handled. The
    normal traceback ends with the message of the error, and that message can
    hold a password.

    Args:
        exc: The error, while it is being handled.

    Returns:
        For a ``ValidationError``, the wrong fields and what is wrong with them.
        For another error, the traceback with only the kind of each error. The
        reason of the operating system is added if there is one.
    """
    if isinstance(exc, ValidationError):
        return describe_validation_error(exc)

    parts: list[str] = []
    seen: set[int] = set()
    current: BaseException | None = exc
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        reason = "message not shown"
        if isinstance(current, OSError) and current.strerror:
            reason = current.strerror
        # The frames hold lines of the program, never the values of variables.
        frames = "".join(traceback.format_tb(current.__traceback__))
        parts.append(f"Traceback (most recent call last):\n{frames}{type(current).__name__} ({reason})")
        current = current.__cause__ or (None if current.__suppress_context__ else current.__context__)
    # The first error comes first, as in a normal traceback.
    return "\nThis led to the next error:\n".join(reversed(parts))


def _is_plain_name(text: str) -> bool:
    """Return whether ``text`` can only be the name of a setting or a device.

    Text with another character, such as a colon, can be a setting and its
    value that were written without a space.
    """
    return text != "" and all(character.isalnum() or character in "_-. " for character in text)


def next_kept_name(path: Path) -> str:
    """Return the name under which the unusable file ``path`` can be kept.

    Args:
        path: The configuration file.

    Returns:
        The first free name of ``<file>.invalid-1``, ``<file>.invalid-2`` and
        so on, without the directory.
    """
    number = 1
    # lexists, because a link to nowhere is a name in use as well.
    while os.path.lexists(path.with_name(f"{path.name}.invalid-{number}")):
        number += 1
    return f"{path.name}.invalid-{number}"


def replace_keeping_original(path: Path, values: dict[str, Any], kept_name: str) -> None:
    """Replace ``path`` by a new file with ``values`` and keep the old file.

    The order protects the old content. The new file and the copy of the old one
    are both complete and on disk before the new file takes the place of the old
    one, in one step. Until that step ``path`` is not touched.

    Args:
        path: The configuration file to replace. It must exist.
        values: The complete content of the new file.
        kept_name: The name for the old file, in the same directory.

    Raises:
        SettingsNotKeptError: If the programs would read other values from the
            new file. Nothing is written.
        FileExistsError: If ``kept_name`` exists. It is never overwritten.
        OSError: If a step fails. ``path`` still has its old content, and the
            files that this function made are removed.
    """
    text = text_with(values, values)
    original = path.read_bytes()
    kept = path.with_name(kept_name)
    new: Path | None = None
    kept_is_ours = False
    try:
        # Both files start with access for the owner only, and get the
        # permissions of the original before they get content.
        descriptor, new_name = tempfile.mkstemp(dir=path.parent, suffix=".tmp")
        new = Path(new_name)
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            copy_permissions(path, stream.fileno())
            stream.write(text)
            stream.flush()
            os.fsync(stream.fileno())

        # O_EXCL makes this fail if the name exists.
        descriptor = os.open(kept, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        kept_is_ours = True
        with os.fdopen(descriptor, "wb") as copy:
            copy_permissions(path, copy.fileno())
            copy.write(original)
            copy.flush()
            os.fsync(copy.fileno())
        _sync_directory(path.parent)

        os.replace(new, path)
    except BaseException:
        if new is not None:
            new.unlink(missing_ok=True)
        # Remove the copy only while the original is certainly in place.
        if kept_is_ours and path.read_bytes() == original:
            kept.unlink(missing_ok=True)
        raise

    try:
        _sync_directory(path.parent)
    except OSError:
        # Both files are complete. After a power cut the old one may be back.
        logger.warning("Could not confirm that %s is on disk.", path, exc_info=True)


def _sync_directory(directory: Path) -> None:
    """Wait until the names of new files in ``directory`` are on disk."""
    descriptor = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(descriptor)
    except OSError as exc:
        # Some file systems cannot do this for a directory, and say so.
        if exc.errno != errno.EINVAL:
            raise
    finally:
        os.close(descriptor)
