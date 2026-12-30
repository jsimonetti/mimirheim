# Topics derived in the config model

Status: accepted
Date: 2026-12-30 (recorded; the decision was taken earlier, in plans 49 and 50)

## Context

Every topic used to be written out in the config, although nearly all follow from the prefix and the device name. Changing the prefix meant changing every topic, and one default contained the prefix as fixed text.

## Decision

- **Every topic is optional.** The config model fills in what is missing, once, after validation. Code that uses the config always finds a complete topic.
- **An explicit topic always wins.** This is meant for a shared broker or an existing topic.
- **Inputs live under the mimirheim prefix**, not under the names of Home Assistant sensors. Renaming a sensor then does not break mimirheim, and it works without Home Assistant. The user adds an automation that republishes the sensor value.
- **`unit` stays required for a state of charge.** It cannot be guessed.
- **Output topics exist even when the capability is off.** They are not published, but a user can subscribe before turning the capability on.
- **The strategy and trigger topics cannot be changed separately.** They follow the prefix.

## Rejected options

- **Filling in the topic where it is used.** Each new use could forget it and read an empty value.
- **An error when a capability is on without a topic.** This existed before, and is not needed now that the topic is derived.
