# Supplier prices from Zonneplan

Status: accepted
Date: 2026-12-30 (recorded; the decision was taken earlier, in plans 58 and 65)

## Context

Zonneplan is a Dutch supplier with dynamic prices. Its app interface returns the price a customer pays, including tax. Access requires a login: the user asks for an email and clicks the link in it.

## Decision

- **The daemon handles the login.** It sends the email, waits a short time for the click, and continues at the next trigger if needed. No command inside the container is required.
- **The login state is stored in files.** The token and the pending login survive a restart only if they are on a Docker volume.
- **A failed login never stops the daemon.** The last published prices stay on the broker.
- **The export price is a formula.** The interface has no export price per hour. The formula can use the price with and without tax.
- **Prices come from the consumer price charts.** There is one chart per hour and one per quarter, and neither needs a connection ID. The older summary per connection has only hourly prices.
- **An entry counts until its own end time.** An earlier version dropped entries by rounding the current time. It removed the hour in progress and left no prices from 12:00 to 15:00.
- **Hourly is the default.** Existing installations did not change when quarters were added.
- **The package is called `zonneplan_prices`**, so it cannot clash with a future `zonneplan` package.

## Rejected options

- **A separate login command.** The user would need a command line inside the container.
- **Keeping the summary call next to the new one.** Nothing else used it.

## Known limitations

- The login email is valid for a few minutes. The daemon looks for the click for 30 seconds and after that only when a trigger arrives. With a few triggers per day, a click after those 30 seconds is missed, and the next trigger sends a new email.
- The rate limits of the interface are not known. The helper does not use conditional requests.
