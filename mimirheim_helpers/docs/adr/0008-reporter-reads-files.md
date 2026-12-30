# The reporter reads files and only listens to MQTT

Status: accepted
Date: 2026-12-30 (recorded; the decision was taken earlier, in plans 45, 48, 62 and 64)

## Context

mimirheim makes a new plan about every 15 minutes. The reporter turns each one into a web page. It needs the full input and result of the solve, 60 to 150 KB of JSON.

## Decision

- **The data goes through a shared directory.** MQTT only carries a short message with the file names. Many home brokers do not accept messages of this size.
- **That message is not retained.** A retained message would make the reporter process the last plan again after every reconnect. At startup the reporter looks for files without a report, so nothing is lost.
- **`reporting` is separate from `debug`.** Reports are for normal use at a normal log level.
- **Reports are static files.** They open from disk without a server or an internet connection, and they can be archived. All reports in a directory share one copy of the chart library.
- **The user's `index.html` is not overwritten.** It may have been changed.
- **All drawing code is in the reporter package** and does not import mimirheim. `scripts/analyse_dump.py` uses the same code.
- **The reporter publishes no results.** mimirheim adds the total import, export and self-sufficiency to its own status message. They are computed while publishing and are not part of `SolveResult`, because every golden file would then change.

## Rejected options

- **Chart data on MQTT, published by the reporter.** This existed. It was removed when the forecast and setpoint sensors got the same data as attributes. Two sources for one figure is one too many.
- **Sending charts to Home Assistant through its own interface.** It would tie the reporter to one address and one access token.
- **Accepting the removed settings silently.** The old sections `chart_publishing` and `ha_discovery` are refused at startup, so the user knows that they have no effect.

## Known limitations

- A changed `index.html` in a new version does not reach existing users, because the old file stays.
