# ADR-0001: Agent-first codebase

Status: accepted
Date: 2026-12-23
Revised and accepted: 2026-12-30

## Context

AI agents write and maintain most of this codebase. Its structure, tests, and documentation were designed for human readers and reviewers, and agent instructions were added later. As a result, correctness depends on prose and line-by-line review.

The prose has drifted from the code, and most past solver bugs passed the test suite. They were often one bug repeated per device type, or a device type missing from central code. See Evidence.

## Scope

`mimirheim/` and `mimirheim_shared/` are fully covered. `mimirheim_helpers/` is covered by items 1, 6, and 8 only.

## Decision

Automated checks are the primary authority on correctness. Prose is secondary.

1. **One check command.** It runs types, lint, module boundaries, and tests, and its output is short. A core tier finishes in under 20 seconds (maintainer, 2026-12-31; the limit was 10 seconds) and runs after every edit. The full tier finishes in under 60 seconds on a machine with 4 cores or more (maintainer, 2026-12-31), and runs before every commit. Solver expressions are typed `Any`, so the type checker does not verify the MILP model.
2. **Rule IDs.** Every behavior rule has an ID (for example `EV-03`) in the spec of its module, and its test carries the same ID. The test must have been shown to fail when the rule is broken. This is piloted on one device before CI enforces it elsewhere.
3. **Independent checks on solved schedules.** They share no code with the MILP model and run over generated households and golden scenarios:
   - Physical: the schedule obeys the physical rules, compared with the household inputs and not only with the devices present in the schedule.
   - Feasibility: a valid household yields a schedule.
   - Accounting: cost, naive baseline, and stored-energy credit match values recomputed from the inputs and the schedule.
   - Relations: for example, a battery and an equivalent hybrid inverter give the same result, and adding a battery that may stay idle never worsens the objective.
4. **Golden scenarios** compare the objective value, the cost recomputed from the schedule, and the published flags. They do not compare exact schedules, because different schedules can have equal cost. Every golden scenario must pass the checks in item 3.
5. **One typed device contract.** Every device type implements it. It covers power, stored energy, baseline load, and setpoint type. Central code iterates over the contract instead of naming device types. Where a central list of device types remains, the check fails if a type is missing. Shared physics lives in one place.
6. **One source per reference fact.** Config and topic reference tables are generated from the code and published to the wiki after a merge to `main`. The wiki is a separate repository, so a pull request cannot fail on a stale page. A snapshot of mimirheim's public contract is committed instead, and the check command fails when it does not match the code. The checks in item 3 restate model rules on purpose and are exempt.
7. **Root `CLAUDE.md` is about 100 lines:** commands, module map, and rules that no check can enforce.
8. **ADRs record reasons.** Task plans are deleted after merge, once no code refers to them. Text that restates code is deleted.

A spec is ratified when the maintainer has merged it. A ratified spec wins over code. Without a ratified spec, a conflict between prose and code is a question for the maintainer. If a ratified spec looks wrong, the agent stops and asks.

## Maintainer approval

The project has one maintainer. The maintainer's merge is the approval. No second reviewer, CODEOWNERS file, or required GitHub review is needed.

Four kinds of change need the maintainer's attention: behavior specs, golden scenarios, the rules in item 3, and the public contract (MQTT topics, payloads, YAML config).

- An agent that makes such a change says so at the top of the pull request: what changed, and why.
- CI lists these changes in its summary and in a comment on the pull request, so one that the agent did not mention is still visible. The list informs and does not block. Contract changes are found by comparing a snapshot of the config schema, topics, and payloads. The list also shows every change to the import rules and every type error added to the baseline, because relaxing a check needs the maintainer's permission (maintainer, 2026-12-31).
- Agents do not merge pull requests or push to `main` unless the maintainer asks for it.

Other changes need no line-by-line review when the check command passes.

## Order of adoption

1. Repair the golden scenarios `flat_price`, `high_price_spread`, and `ev_not_plugged`, and remove false statements from `CLAUDE.md` and `README.md`.
2. Add the check command, with import boundaries and a type checker.
3. Add the checks in item 3.
4. Introduce the device contract.
5. Pilot rule IDs on one device. Then decide on wider use, and on whether each device gets its own folder.

## Consequences

- A forgotten device type fails a check instead of reaching users.
- A device change can still touch central files. The contract makes those places explicit.
- An agent that writes the rule, the code, and the test can repeat one mistake in all three. Item 3 and human review of specs reduce this risk but do not remove it.
- A wrong rule in a spec propagates to code, so human review concentrates there.
- Checks and specs cost effort before any module moves.

## Rejected options

- Human review of every line as the main safeguard: does not scale with agent output.
- More documentation without checks: it drifts from the code, and agents trust it anyway.
- One folder per device as the first step: it does not reduce the central files a device change touches.
- Accepting repetition between devices: the same bug then has to be found once per device.
- Mandatory review by a second person: the project has one maintainer, and GitHub does not count an author's own approval.

## Reopen when

Single-device changes still regularly need edits in several central files after the device contract exists, or a check tier exceeds its time limit.

## Evidence

Measured on 2026-12-30 at commit `9a967e6`.

- **Speed:** `pytest` ran 3765 tests in 37 seconds. `pytest tests` ran 1107 tests in 4 seconds. Integration tests and benchmarks were not included.
- **Drift:** `README.md` documents `capabilities.zero_export_mode` for batteries and EV chargers, and the schema rejects it. `IMPLEMENTATION_DETAILS/08_mip_model_design.md` describes rounding for `staged_power`, and no code implements it.
- **Repeated bugs:** the double count fixed for PV arrays in #143 was fixed again for static loads in #228. Hybrid inverters were missing from the stored-energy credit (#185), the naive baseline (#186), and forecast clipping (#190).
- **Central files:** of 9 behavioral commits to `mimirheim/devices/` since 2026-08-01, 7 also changed production code outside that folder (`git log --name-only`).
- **Bug replay:** nine fixed bugs were replayed on the code before and after each fix, using small random households. Physical checks caught #143, #155, and #228. Feasibility caught #190. Accounting caught #185 and #186. Relations and similar properties caught #75, #158, and `59481d4`. The checks were written with these bugs known, so expect a lower rate on new bugs. The script was not kept.
- **Golden scenarios:** the three scenarios listed for repair configure no static load, so the household load is missing from the solve. In #216 a solver upgrade reordered two equal-cost steps and forced a golden update.
