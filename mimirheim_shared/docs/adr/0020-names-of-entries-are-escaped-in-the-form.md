# The names of entries are escaped in the form

Status: accepted
Date: 2026-12-31

## Context

The page of the Config Editor names every input after the path of its setting, joined with dots, such as `batteries.main.capacity_kwh`. The names of devices come from the user, and the programs accept any text. A device with the name `rest.a` was read back as the device `rest` with an unknown setting `a`. The page said "Saved", and the settings of the device were gone.

## Decision

- **A name of an entry is escaped as in a URL.** Only letters without accents, digits, `_` and `-` stay as they are, so `rest.a` becomes `rest%2Ea`. A path can then be split on its dots, and used in an `id` and in a selector.
- **The rule is in one place per language**, `field_name.py` and `static/entry-name.js` of the Config Editor. Nothing else joins or splits a path with the name of an entry in it.
- **The protocol does not change.** `values`, `remove` and `renamed` have the names as they are in the file, and a path is a list there.
- **A page says that its names are escaped**, with the hidden input `__names`. A page from before the update does not have it, and its names are read as they are. If one of them does not fit the settings, nothing is saved. The user gets a new page with the settings from the file.
- **A new name with `+` or `#` is refused.** The programs make MQTT topics from the names, and these characters are wildcards there. An entry that already has such a name in the file keeps it.
- **An entry without a name, or with the name of another entry, is refused on the page.** The old name comes back, with a message.

## Rejected options

- **Another separator than a dot.** Every character can be in a name.
- **Refuse names with a dot.** They work in the programs, and files have them.
- **A number instead of the name in the path.** Renaming would need no script, but it changes every part of the form.

## Known limitations

- A user who saves a page from before the update, with a dot in a name, has to enter the changes again.
- A name with a quote or backslash works in the editor and in the topics. The program puts it into templates for Home Assistant without escaping, so the entities with a forecast do not work there.
