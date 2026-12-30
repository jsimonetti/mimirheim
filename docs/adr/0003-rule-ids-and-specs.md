# Rule IDs and specs

Status: accepted
Date: 2026-12-30

Item 2 of [ADR-0001](0001-agent-first-reset.md) asks for a pilot of rule IDs on one device before wider use. This ADR records the pilot on space heating and what the maintainer decided on 2026-12-30.

## What the pilot built

- **One spec**, `mimirheim/docs/specs/space-heating.md`, with 25 rules. Each has an ID and a source. Rules that are not decided are in a table of their own.
- **A marker on tests:** `@pytest.mark.rule("SH-01")`.
- **One script**, `scripts/spec_rules.py`, as a step of the check command. It takes 0.2 seconds. It fails for a rule without a test or without a source, and for a test with an unknown ID. It finds a second spec by itself.
- **One set of IDs.** The validator in `tests/validator` uses the IDs of the spec, so a violation names the rule to read. It has a check of its own for 7 of the 25 rules. The others are mostly about costs, configuration, logging and refused solves, which a finished schedule does not show.

## What it found

Every rule was broken in the code, in 58 ways in total. For each of them, a test with the ID of that rule fails.

- **Missing tests.** 9 of the 58 failed no older unit test and no golden scenario. They concern mixing stages that are not adjacent, the wear cost with stages, a high demand beside a building model, the outdoor forecast after the first step, hot water before a cold room, and three checks of input or configuration. The generated households find one of them, the outdoor forecast.
- **A documented rule that the code did not enforce:** the order of the stages. A wrong order is now rejected.
- **Rules that nobody had decided:** seven. The maintainer has since confirmed five and chosen to change two.
- **The script alone finds none of this.** It passed while three rules had a test that did not fail for one of the breaks. Only breaking the rule showed that.

## Effort

One agent needed about half an hour for the script, the spec, 21 new test functions and all the breaks. The script took a small part of that and is not needed again. One round of all 58 breaks takes about 4 minutes with 6 processes. For the maintainer it is a spec of 46 lines to read, with seven rules to decide on.

## Decision

1. **Use it more widely, one module at a time.** Write the spec when the behaviour of a module is about to change, starting with the battery, which has the most validator rules. Do not write specs for modules that nobody touches. The exception is a rule whose only source is IMPLEMENTATION_DETAILS: it gets a spec before that document is removed.
2. **Format:** a table with ID, rule and source, and a second table for rules that are not decided. The spec does not name tests or code, so it does not go stale when those move.
3. **Place:** `<package>/docs/specs/<subject>.md`, beside the ADRs. `scripts/review_summary.py` already lists changes there for the maintainer.
4. **No folder per device.** The code behind these 25 rules is in more than five modules, and only `space_heating.py` belongs to space heating alone. A folder would hold that one file.
5. **Merging a spec to `main` makes its rules binding,** except the rules in the table of undecided ones.
6. **Break each rule by hand** when its spec is written, and again when its test changes. Doing that in CI costs more time than the check command may take.

## Consequences

- A change of behaviour also changes the spec. That is where the maintainer sees it.
- A rule can still be wrong in the spec, the code and the test at once. Reading the spec is the main safeguard against that.
- One marked test is enough for the script, also when a rule holds for two devices or two modes. Whoever writes the spec has to break the rule for each of them.

## Alternatives

- **The ID in the name of the test.** It needs no marker, but a good test that already exists must then be renamed, and one test cannot protect two rules.
- **The validator as the spec.** It covers only what a finished schedule shows, and the maintainer would have to read Python.
- **A second set of IDs for the spec.** Two IDs for one rule need a table that keeps them together.
