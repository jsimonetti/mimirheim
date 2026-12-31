# One Home Assistant discovery message

Status: accepted
Date: 2026-12-30 (recorded; the decision was taken earlier, in plans 47, 61 and 63)

## Context

mimirheim used to publish one retained discovery message per entity, 20 to 50 in total. Removing an entity meant finding old messages with a second connection and a waiting time.

## Decision

- **One retained message describes the device and all its entities.** It requires Home Assistant 2024.11 or later. An empty message removes everything. For about 30 entities it is 9 to 12 kB, far below broker limits.
- **Availability is set once for the device.**
- **Planned values have no `state_class`**, so Home Assistant does not build long-term statistics from forecasts.
- **Values that Home Assistant already has are not repeated**, such as a battery level or room temperature. Inputs it does not know, such as a forecast, get a diagnostic entity.
- **Forecasts are attributes of the setpoint and grid sensors.** A template in the discovery message takes them from the schedule topic, so no new topic is needed. Charts can use the entities directly.
- **Templates use `devices["name"]`**, because a name with a hyphen does not work with a dot.
- **Tests run the templates** against an example schedule. Checking the text of a template does not find a wrong key or a broken loop.
- **Whether an output is published is decided in one place**, a property on the config model, used by both the publisher and discovery. The two copies had to be kept equal by hand before.

## Rejected options

- **Supporting the old format as well.** Two formats at once are harder to reason about than one change of version.

## Known limitations

- Attributes are stored by the Home Assistant recorder, about 16 kB per storage device per day at four solves a day. Users can exclude the entities.
