# Saving a configuration keeps its comments

Status: accepted
Date: 2026-12-30 (recorded; the decision was taken earlier, in plan 56)

## Context

Users explain their settings in comments in the YAML file. The first config editor wrote the file from scratch, so one save removed all comments. Users had to choose between the editor and their notes.

## Decision

- **The existing file is changed, not replaced.** `ruamel.yaml` reads it with its comments, the new values are put in, and the result is written back. The order of the settings stays the same.
- **Writing is atomic.** The new content goes to a temporary file in the same directory, which then takes the place of the old one. A stop halfway leaves the old file intact.
- **Every save has its own `YAML` object.** ruamel.yaml keeps the state of a file in that object. When it was shared, one save on a full disk made every later save fail until a restart.
- **The new file has the owner, group, mode and access control list of the old one.** A file that did not exist gets mode 0600, because it can hold a password. The new file is at no moment open to more users than the old one. Only root can give a file to another user. If the old group cannot be kept, the group and everyone else get only the access that both had. If the access control list cannot be kept, only the owner gets access.
- **Every save gets an answer.** If the file cannot be written, for any reason, the program answers with that reason in the existing `errors` field, so an older editor shows it too. The answer names the file and the error of the operating system. For an unexpected error it gives only the kind of error, because the message can quote a value. A file that cannot be read gets the same kind of answer when the page opens (ADR-0016).
- **A list keeps its comments, as far as it is clear to which entry they belong.** An entry of a list has no name, so the program compares the values. Settings that are only added, such as defaults, make no difference.
  - An entry with the same values keeps its comments. If it moved, its comments move with it, also the ones on the lines above it.
  - If between two unchanged entries as many entries went as came, these are changed entries. They keep their comments, as a changed setting does.
  - Otherwise the entries were removed or added. The comments in a removed entry and on its lines go. The ones on the lines above it stay, as in ADR-0018. A new entry gets no comments.
  - The comments after a list always stay after it.
- **A new setting comes at the end of its section**, before the comments that follow. ruamel.yaml puts it after them, so the comment about the next section ended up in this one.
- **The settings come first.** The program reads the new text again. If it does not have exactly the settings that were submitted, with the same types, the list is written without its comments.
- **Every program uses the same function** (`mimirheim_shared/atomic_write.py`), so mimirheim and all helpers behave the same.
- **New sections get no comments.** The comments in a removed entry and on its lines go with it. The comments on the lines above it stay, because they can be a heading for more entries (ADR-0018). The comments of a renamed entry stay with it (ADR-0019).

## Rejected options

- **PyYAML.** It drops comments while reading.
- **Finding the comments and putting them back ourselves.** Fragile.
- **Writing comments from the field descriptions.** Users want their own notes.

## Known limitations

- A program that does not run as root becomes the owner of a file that belonged to another user. The log has a warning.
- A program that may write the file but not its directory cannot save, because it cannot make the temporary file. A file that is mounted by itself in a container cannot be replaced either. The old file stays as it was, and the editor shows the reason.
- Spacing and list layout can change slightly on the first save.
- The comments of a file that is not valid YAML cannot be kept in the new file. ADR-0016 describes how the user can replace such a file.
- If one entry of a list is replaced by another one, the new entry gets the comments of the old one. The program cannot tell this from a changed entry.
- If the only change is in a list on one line that has comments between its values, those comments can be lost.
- Comments cannot be edited in the editor.
