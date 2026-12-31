# An emptied field removes the setting from the file

Status: accepted
Date: 2026-12-31

## Context

A save left out empty fields, and the program kept the value from its file. A user could not go back to a default from the editor. An empty field alone does not say what the user wants: the setting may never have been in the file, or the page could not show it. A setting that is lost by accident is worse than one that stays.

## Decision

- **The page remembers what it showed.** Beside each field with a value from the file is a hidden input with that value. A setting is emptied only if this input comes back with an empty field. There is no hidden input if the browser cannot show the value, such as `5 kW` in a number field. A section that is switched off sends neither the field nor the hidden input, so its settings stay.
- **The editor names each setting to remove, with the value that the user saw.** `ValidateAndWriteRequest.remove` is a list of `path` and `shown`. A setting that is only absent from `values` still stays.
- **The program compares before it removes.** If the file has another value than `shown`, the program refuses the whole save. The page then shows the value from the file. If the setting is already gone, there is nothing to do.
- **The result is validated without the setting.** A required setting is refused with a message that says so. A required setting that the environment supplies can go.
- **A list or collection is removed when its last entry is removed on the page.** This also makes the removal of the last battery work. Before, it stayed in the file.
- **Only the lines of the setting go.** A comment on the same line goes with it, and so do comments between the entries of a removed list. All other comments stay, also those on the lines above the setting, because they can be a heading for more settings. A section that loses its last setting stays as `{}`.
- **The program says that it can do this**, with `can_remove_settings` in the `json_schema` of its Descriptor. An older editor ignores that key (ADR-0017).

ADR-0008 rejected a delete marker inside the values of a collection. That still holds. `remove` is separate from the values, and is for settings that have no complete set to compare with.

## With different versions

| Editor | Program | The user empties a field |
|---|---|---|
| new | new | The setting is removed, and the page names it. |
| new | old | The editor sends nothing. The page says that the program is too old, and shows the old value again, so that the other changes can be saved. |
| old | new | The setting stays, as before. The old editor never sends `remove`. |

A page that was loaded before the editor was updated has no hidden inputs. Nothing is removed, and the page after the save shows the setting again. If only the program was updated, the comparison with the file still protects the setting.

## Rejected options

- **Every setting that is absent from the values is removed.** An older editor, a hidden field and a section that is switched off would all remove settings.
- **`null` in the values.** An older program would write `null` to the file. For some settings `null` is also a real value.
- **Only the path, without the value.** A setting that was changed by hand after the page was opened would be lost.
- **Save the rest and warn about the setting that stays.** The user would have to compare the page with the file to know what was saved.
- **Deleting the setting with ruamel.yaml.** It keeps the comment above a setting with the setting before it, so the comment of the next setting would be lost.

## Known limitations

- A choice or a switch is never empty, so its setting cannot be removed from the page.
- Switching off a section does not remove it from the file.
- A save writes every value that the page shows, including defaults. A setting that was removed comes back as its default with the next save, if that default is not empty.
- A setting that shares its value with another part of the file, through a YAML anchor, is refused. The user removes it by hand.
- The hidden input repeats a password that the page already shows as text.
