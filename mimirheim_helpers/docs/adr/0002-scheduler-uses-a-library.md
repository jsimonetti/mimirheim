# The scheduler uses APScheduler

Status: accepted
Date: 2026-12-30 (recorded; the decision was taken earlier, in plan 40 (scheduler))

## Context

The first scheduler was a loop of our own. It had two timing bugs: it fired without end within a one-second tolerance, and it fired too early when started just before a scheduled moment. Both came from writing timing code ourselves.

## Decision

- **APScheduler does the timing.** The helper only turns config lines into jobs and publishes a message when one fires.
- **Version 3, not 4.** Version 4 is a rewrite around asyncio with a different interface. This daemon uses threads.
- **Missed moments are not made up for.** A job that is more than one second late is dropped, as in standard cron.
- **Day of the week follows standard cron.** APScheduler counts Monday as 0, cron counts Sunday as 0. `scheduler/cron.py` translates. The plan assumed that both were the same, which made weekly jobs run on the wrong day.

## Rejected options

- **Repairing the loop.** The same kind of bug would return, and the project would keep owning code that a library does well.

## Known limitations

- An expression that restricts both the day of the month and the day of the week is refused. Cron runs when either matches, APScheduler when both match.
- A trigger that cannot be sent because the broker is away is logged as lost and not sent later.
