# A renamed entry keeps its own settings and comments

Status: accepted
Date: 2026-12-31

## Context

The Config Editor sends the complete set of entries of a Named Collection, and the program matches them with its file by name (ADR-0008). The page does not send every setting: an empty field, a hidden field and a value that the browser cannot show are left out. This went wrong in two ways when a user renamed a device. If the new name was free, the settings that were not sent were lost, and so were the comments. If the new name was that of a device that the user had just removed, the renamed device silently got the settings of the removed one, such as its topic. In both cases the page said "Saved".

## Decision

- **A renamed entry is the same entry.** It keeps all its settings, also those that the page does not show, and its comments. An entry that takes the name of a removed entry gets nothing from it.
- **The page remembers the name in the file.** Every entry has a hidden input, `__entry.<path>`, with that name. The script that renames an entry changes the name of the input and not its value. A new entry has the value `null`.
- **The editor names each renamed entry.** `ValidateAndWriteRequest.renamed` is a list of `path`, with the new name, and `was`, the name in the file. `was` is `null` for a new entry with the name of an entry in the file. An entry that has its own name back, and a new entry with a free name, are not in the list.
- **The program first renames in its file, all at once.** Two entries can thus swap names. After that it compares and removes settings (ADR-0018) and writes the values, as for any other entry. The paths in `remove` have the new names.
- **The program refuses the whole save if it cannot do this well.** This happens if the entry is no longer in the file, or if it shares text with another part of the file through a YAML anchor.
- **The names are changed in the text of the file**, as in ADR-0018. The comments in the entry, on its lines and above it stay where they are. If an entry goes, the comments on the lines above it stay, so they can end up above the entry that takes its name. The same now holds for an entry that is only removed. Before, that also removed the comment above the next entry.
- **The program says that it can do this**, with `can_rename_entries` in the `json_schema` of its Descriptor. An older editor ignores that key (ADR-0017).

## With different versions

| Editor | Program | The user renames an entry |
|---|---|---|
| new | new | The entry keeps its settings and comments. |
| new | old | The editor saves only if the new name is not in the file and every setting of the entry is on the page. The entry then loses its comments, as before. Otherwise it saves nothing, names the entry and says that the program is too old. |
| old | new | As before. An older editor does not say that an entry was renamed, so the settings that the page does not send are lost, or come from the removed entry. |

A page that was loaded before the editor was updated behaves as one of an older editor.

## Rejected options

- **The program guesses.** An entry that is gone and one that is new can be a rename, or a removal and a new device. A wrong guess gives a device the topic of another one.
- **The editor sends all settings of the entry, and removes those of the old one.** This needs no new field. But the page has the settings as JSON, which has no infinity and no dates, the program could not see that the entry changed in the file, and the comments would be lost or would describe another device.
- **A renamed entry starts clean.** The user changed only the name and would lose settings without a message.
- **Refuse a name that was in use.** Swapping two names would take two saves with a restart in between.

## Known limitations

- An entry in an Ordered Collection has no name. Such a list is still replaced as a whole.
- A device that was added to the file by hand after the page was opened is removed by a save, as before (ADR-0008).
- Other settings that mention the name of the entry do not change with it.
