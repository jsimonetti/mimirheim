# Saving a configuration keeps its comments

Status: accepted
Date: 2026-12-30 (recorded; the decision was taken earlier, in plan 56)

## Context

Users explain their settings in comments in the YAML file. The first config editor wrote the file from scratch, so one save removed all comments. Users had to choose between the editor and their notes.

## Decision

- **The existing file is changed, not replaced.** `ruamel.yaml` reads it with its comments, the new values are put in, and the result is written back. The order of the settings stays the same.
- **Writing is atomic.** The new content goes to a temporary file in the same directory, which then takes the place of the old one. A stop halfway leaves the old file intact.
- **Every program uses the same function** (`mimirheim_shared/atomic_write.py`), so mimirheim and all helpers behave the same.
- **New sections get no comments.** The comments of a removed entry go with it.

## Rejected options

- **PyYAML.** It drops comments while reading.
- **Finding the comments and putting them back ourselves.** Fragile.
- **Writing comments from the field descriptions.** Users want their own notes.

## Known limitations

- Spacing and list layout can change slightly on the first save.
- A file that is not valid YAML cannot be opened or saved in the editor. The plan would have overwritten it. The code raises an error, which is only logged.
- Comments cannot be edited in the editor.
