# One solve at a time, and keep the last good schedule

Status: accepted
Date: 2026-12-30 (recorded; taken over from IMPLEMENTATION_DETAILS)

## Context

Messages arrive at any moment, and a solve can take a minute. A solve can also fail, and automations keep following what was published last.

## Decision

- **The solver runs on the main thread, and MQTT on the thread of the paho library.** A queue with room for one bundle connects them. The lock on the inputs is held only to copy them, never during a solve.
- **One solve at a time.** Solves that overlap gain nothing. During a solve, one bundle can wait. A further one is discarded, so that old bundles do not pile up.
- **A failed solve does not touch the published schedule.** The automations continue with the last good one. The failure goes to the `last_solve` topic and the log, with the time of the trigger, which is also the name of the debug dump.
- **No retry after a solve without a solution.** The cause is nearly always the configuration or a demand that cannot be met, not something that passes.
- **An error during a solve does not end the process.** It is logged with its traceback, and the loop waits for the next trigger. The status message has one sentence that tells the user what is wrong, and never a traceback.
- **Publishing the status, writing the dump and reporting are separate steps.** A full disk or a broker problem in one does not affect the others or the next solve.
- **After a reconnect the last schedule is published again.** The broker may have lost its retained messages. The paho library reconnects by itself, with growing pauses.
- **An invalid configuration does not stop mimirheim**, except for an invalid `mqtt` section. ADR 0009 and ADR 0011 of `mimirheim_shared` explain this.

## A solve that hangs

CBC can ignore its time limit. In one generated household, a solve with a limit of 23.6 seconds was still running after 20 minutes, in a search for cuts that never looks at the clock. Nothing inside the process can stop it.

- **A watchdog thread ends the process**, with exit code 70, and what supervises the process starts it again. `python-mip` releases the lock of the Python interpreter while CBC works, so another thread can do this.
- **It uses `os._exit`.** A normal exit, a signal handler and an exception all need the main thread, which is stuck.
- **It waits twice the time limit plus 5 minutes**, about 7 minutes by default. The time limit does not cover building the model, and each run of CBC can wait 10 seconds for nothing (ADR 0001). A cycle has at most 18 runs: two for each of the solves in ADR 0003, of which there are four in the first attempt and five in the second. That is 3 minutes of waiting at most. A restart during a healthy solve is worse than one that comes late, so the margin is wide. It is not a setting.
- **It reports first**: the log, an error on `last_solve`, the state of the full-charge policy, and `offline`. That gets at most 10 seconds.
- **There is no limit on restarts.** A restart does not start a solve, only a trigger does. If the next solve hangs too, the process ends again after the same time, so there is at most one restart in 7 minutes. By then the inputs have changed, and with them the model.

## Known limitations

- During a hang, mimirheim does not react to SIGTERM.
- The error status stays until the next solve.
- A crash inside CBC ends the process without a line in the log. The broker then publishes `offline`.
