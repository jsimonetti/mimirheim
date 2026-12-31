# Each program sends the topics that it uses for empty fields

Status: accepted
Date: 2026-12-31

## Context

mimirheim and the helpers work together only if their topics match. A program derives the topics that the user does not set, from a prefix and from names such as that of a PV array. The editor showed only a description of this, so a mistake in a prefix or name was not visible. The editor cannot import the code of a program, and it must work with a program of another version.

## Decision

- **The program runs its own derivation to make templates.** It fills a configuration with placeholders, such as `{mqtt.topic_prefix}`, and calls the methods that derive the topics (`mimirheim_shared/default_topics.py`). There is no second copy of the naming rules, and a new topic field needs no extra work.
- **The Descriptor carries the templates in `json_schema`, under `default_topics`.** A default belongs to the validation model and not to the FormSpec (ADR-0002). `json_schema` accepts extra keys, so an older editor ignores this one. A new field in the Descriptor or in a `FieldSpec` would make an older editor refuse the whole Descriptor, and that program would disappear from its page.
- **The page only fills in the placeholders.** It uses the values on the page, before they are saved.
- **A prefix from the environment is already filled in.** `MQTT_PREFIX` replaces `mqtt.topic_prefix`, so the prefix on the page would be wrong.
- **An emptied field shows the default topic**, because a save removes the setting (ADR-0018). For an older program, which keeps it, the page shows the topic in the file.

An older program sends no templates. Its page shows no topics, as before.

## Rejected options

- **The naming rules in JavaScript.** A second copy, which can become wrong without an error.
- **Reading the template from the description of the field.** That text is a copy as well, and some descriptions do not have it.
- **Asking the program after every change.** It would need new messages, and a program can only derive topics from a complete and valid configuration.
- **A template in each `Field` of the model.** One model is used for several devices with different topics, such as `SocTopicConfig`.

## Known limitations

- A method that derives topics must be named `_derive_..._topics`. `tests/unit/test_default_topics.py` compares the templates with a validated configuration for every topic field, and fails if a field has no template.
- The editor does not check whether another program uses the same topic.
