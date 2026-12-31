# A file that is not valid YAML is replaced only on request, and kept

Status: accepted
Date: 2026-12-30

## Context

A program whose configuration file is not valid YAML waits for a repair from the config editor (ADR-0009, ADR-0011). ADR-0015 changes the existing file so that comments survive, which is impossible if that file cannot be read. Both requests of the editor therefore failed without an answer, and the user saw a timeout.

## Decision

- **The editor shows what is wrong and on which line, and never quotes the file.** The messages of PyYAML can contain a value, and the file can hold a password. Only causes with a fixed wording are shown.
- **The same holds at the start.** The log and the retained reason for "awaiting configuration" use the same text. For a file that can be read but has a wrong setting, they name the setting and what is wrong with it, not its value. The error text of Pydantic shows the values around the error, with a correct password. The name of an unknown setting is left out if it can be a value: if it has no value of its own, or a character that no name has, as in `password:secret` without a space. A validator must not quote a setting that can hold a secret.
- **The same holds for messages.** A message between the editor and a program holds the whole configuration. A malformed one is logged with the program, the kind of message and the wrong field, not with its text. Another failure while a message or a page is handled is logged with its traceback, but without the message of the error, which can quote a value. The code uses `describe_failure` for this instead of `logger.exception`.
- **The user can replace the file after a warning.** The warning says that comments and all settings that are not entered again are lost, and names the file in which the old content is kept.
- **The old file is never lost.** It is kept in the same directory as `<file>.invalid-1`, or the next free number. The new file and the copy are both complete and on disk before the new file takes the place of the old one in one step. After a failure at any point, the original is still in place. An earlier kept file is never overwritten. Both files have the permissions of the original.
- **The user agrees to one name.** The program sends the name, the save repeats it, and the program compares it with the name that is free now. The save is refused if the names differ or if the file can be read again. A repair by hand is thus never overwritten, and a request cannot choose a path.
- **New fields are sent only when they are needed.** Both sides refuse a message with an unknown field. `invalid_file` is only in the answer about an unreadable file, and `keep_invalid_file_as` only in a save after such an answer. All other messages are the same as before.

## With different versions

| Editor | Program | File is not valid YAML |
|---|---|---|
| new | new | The error, the warning and the choice. |
| new | old | A timeout, as before. The editor never sends the new field. |
| old | new | A timeout when the page opens, as before. A save is refused with the error and the line. |

## Rejected options

- **Only show the error.** A user of the Home Assistant add-on may have no easy way to edit the file.
- **Overwrite without keeping the old file.** This was the original plan. It destroys the comments and all settings of the user for one wrong character.
- **Rename the old file first.** Between the two steps there would be no configuration file.
- **A flag instead of the name.** The name in the warning could then differ from the name on disk.

## Known limitations

- The kept files are not removed. The user does that.
- The page shows default values, because the settings in the file cannot be read.
- A file with a setting that occurs twice can be read but not changed. A save is refused with the line. The user corrects the file by hand.
