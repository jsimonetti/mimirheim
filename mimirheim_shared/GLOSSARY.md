# Config Service

The protocol and vocabulary for how mimirheim core and every helper expose
their own on-disk configuration for discovery, presentation, and editing.
This context is about the mechanism of configuring a process; it is not
about what any particular configuration field means (that vocabulary
belongs to the context that owns the field, e.g. the solver domain for
battery or PV settings).

## Language

**Config Owner**:
A process — mimirheim core or a helper, whether in-process or running in a
separate container — that holds exactly one configuration file and is the
only entity permitted to validate and write it.
_Avoid_: helper (a Config Owner may be core, not a helper), publisher

**Config Editor**:
The consumer of the Config Service: discovers Config Owners via their
Descriptors, renders forms from their FormSpecs, and submits Candidate
Values for validation and writing. Never writes a configuration file
itself.
_Avoid_: the app, the UI, the editor backend

**Broker Settings**:
The subset of a Config Owner's own configuration — broker host, port, and
credentials — needed only to connect and become reachable over MQTT.
Validated on its own, before the rest of a Config Owner's configuration; a
Config Owner cannot reach any Operational State without valid Broker
Settings, and a Broker Settings failure is always fatal, never Awaiting
Configuration.
_Avoid_: mqtt config, connection settings

**Descriptor**:
The payload a Config Owner publishes, retained, describing its
configuration: the validation schema together with its FormSpec. Describes
what a Config Owner can be configured as; never whether its current
configuration is valid or running — that is Operational State.
_Avoid_: schema (ambiguous between the validation shape and the
presentation layer)

**Operational State**:
Whether a Config Owner is currently running its own function or withholding
it because its configuration does not yet fully validate: `Operational` or
`Awaiting Configuration`. Published retained on its own topic, separate
from the Descriptor, and updated in lockstep with it. Unrelated to
mimirheim core's own internal solver readiness tracking (stale-input
detection ahead of a solve), which is a different, non-Config-Service
concept.
_Avoid_: readiness, status, health

**Awaiting Configuration**:
The Operational State of a Config Owner that has valid Broker Settings and
is connected, but whose configuration fails full validation (or does not
exist yet). It still publishes its Descriptor and accepts Candidate Values
and a Restart Request, but runs none of its own function until its
configuration validates in full.
_Avoid_: degraded, disabled (disabled describes a Config Owner's container
not running at all, a different and unrelated condition)

**Operational**:
The Operational State of a Config Owner whose configuration fully validates
and which is running its own function — the solve loop, a helper's
fetch/trigger cycle, or the Config Editor's HTTP server — alongside the
Config Service protocol.

**FormSpec**:
The presentation-only counterpart to a Config Owner's validation model:
labels, help text, documentation links, Tier, grouping, Tab placement, and
Conditional Visibility. Carries no validation rules of its own.
_Avoid_: UI schema, schema extension, x- annotations

**Field Shape**:
A FormSpec field's structural kind — scalar, nested object, Named
Collection, Ordered Collection, optional object, or enum select — derived
automatically from the Config Owner's validation model. Distinct from
Tier, which classifies a field's presentation priority, not its structure.
_Avoid_: field type (ambiguous with the validation model's own type),
widget

**Shape Override**:
An explicit FormSpec setting that renders a field with a simpler Field
Shape than the one derived from its validation model, e.g. a nested object
shown as opaque raw text instead of recursed into. Only ever simplifies;
never gives a field structure its validation model doesn't have.
_Avoid_: widget override, type coercion

**Named Collection**:
A Field Shape for a mapping of entries that all validate against the same
nested model, each identified by a name (e.g. one battery per key).
_Avoid_: dict field, map field

**Ordered Collection**:
A Field Shape for a sequence of entries that all validate against the same
nested model, identified by position rather than name (e.g. a battery's
efficiency segments).
_Avoid_: list field, array field

**Tier**:
A FormSpec field's classification as Basic or Expert, controlling whether
it is shown by default or hidden behind an Advanced disclosure.
_Avoid_: level, mode (mode implies a single global switch; tiering is
per-field)

**Tab**:
A FormSpec-level grouping that partitions a Config Owner's fields into
top-level navigable panes. A field with no Tab set belongs to the default
Tab, "General".
_Avoid_: section, page

**Subtab**:
A second, nested level of Tab, scoped within one Tab. The Tab/Subtab
hierarchy is exactly two levels deep; it does not nest further.
_Avoid_: sub-group, nested tab

**Conditional Visibility**:
A declarative, serializable rule on a FormSpec field — a comparison
against another field's value, optionally combined with AND/OR — that
determines whether the field is shown given the current Candidate Values.
Never expressed as executable code.
_Avoid_: visibility logic, dynamic field

**Presence Toggle**:
The control that expresses whether an optional nested object field exists
at all, independent of whatever values its own fields hold once present.
_Avoid_: null checkbox, optional flag

**Suggested Value**:
A FormSpec-authored hint value for a scalar field, shown as static help
text alongside the field rather than pre-filled into it. Distinct from the
Config Owner's own schema default (which does pre-fill the field) and from
Candidate Values (the submission payload); a Suggested Value never
validates and never submits on its own.
_Avoid_: default (reserved for the schema's own default), placeholder

**Default Topic**:
The MQTT topic that a Config Owner derives for a topic field that is left
empty, from its prefix and names. The Descriptor carries it as a template,
which the Config Editor fills in with the values on the page.
_Avoid_: placeholder topic, suggested topic

**Candidate Values**:
The set of proposed field values a Config Editor submits to a Config Owner
for validation and writing. Distinct from the values currently on disk.
_Avoid_: form data, payload, submission

**Emptied Setting**:
A setting that the page showed with its value from the file, and of which the
user emptied the field or switched off the Presence Toggle. Only such a setting
is removed from the file. A field that was already empty, a section that was
already off, or one that the page did not send, is not one.
_Avoid_: deleted field, null value

**Renamed Entry**:
An entry of a Named Collection that the user gave another name. It is still the
same entry, so it keeps its settings and comments. An entry that is new and only
has the name of an entry in the file is not one: it gets nothing from that entry.
_Avoid_: moved entry, copied entry

**Restart Request**:
A Config Service action, parallel to a Candidate Values submission, by
which the Config Editor asks a Config Owner to give up its process so its
container supervisor restarts it against whatever configuration is
currently on disk. Not scoped to a preceding Save; usable on any Config
Owner at any time as a general recovery action.
_Avoid_: reload, hot-reload (a Restart Request never reconstructs a Config
Owner's own running objects in place; it always exits and lets the
supervisor start a fresh process)
