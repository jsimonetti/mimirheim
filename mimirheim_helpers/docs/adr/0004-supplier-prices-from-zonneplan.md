# Supplier prices from Zonneplan

Status: accepted
Date: 2026-12-30 (recorded; the decision was taken earlier, in plans 58 and 65)

## Context

Zonneplan is a Dutch supplier with dynamic prices. Its app interface returns the price a customer pays, including tax. Access requires a login: the user asks for an email and clicks the link in it.

## Decision

- **The daemon handles the login.** It sends the email and looks for the click in the background until the link expires. Then it fetches the prices without another trigger. No command inside the container is required. (Changed on 2026-12-31. Before, it looked for 30 seconds and after that only when a trigger arrived, so a later click was usually missed.)
- **One login at a time.** While a login is pending, a trigger does nothing and no second email is sent. An expired login is not repeated by itself, because nobody may be there to read the emails. The next trigger starts a new one.
- **Only a refused token leads to a new login.** HTTP 400 or 401 on the renewal counts as refused, whatever the body says. Everything else counts as an outage: no connection, a timeout, any other error status, or an answer without a token. The helper then keeps the token, sends no email and does not use the expired access token. The next trigger tries again. (Added on 2026-12-31. Before, every failure sent an email.)
- **The same rule applies after the click.** Three refusals of the one-time password end the login. After an outage the helper keeps trying every two seconds until the link expires. (Added on 2026-12-31. Before, three outages also ended the login.)
- **The login state is stored in files.** The token and the pending login survive a restart only if they are on a Docker volume.
- **A failed login never stops the daemon.** The last published prices stay on the broker.
- **The export price is a formula.** The interface has no export price per hour. The formula can use the price with and without tax.
- **Prices come from the consumer price charts.** There is one chart per hour and one per quarter, and neither needs a connection ID. The older summary per connection has only hourly prices.
- **An entry counts until its own end time.** An earlier version dropped entries by rounding the current time. It removed the hour in progress and left no prices from 12:00 to 15:00.
- **Hourly is the default.** Existing installations did not change when quarters were added.
- **The package is called `zonneplan_prices`**, so it cannot clash with a future `zonneplan` package.

## Rejected options

- **Waiting up to four minutes inside the run.** The helper would not answer triggers, configuration messages or a stop signal during that time.
- **A separate login command.** The user would need a command line inside the container.
- **Keeping the summary call next to the new one.** Nothing else used it.

## Known limitations

- The login email is valid for about five minutes. The daemon stops looking after four, to leave time for the token exchange. A click after that has no effect.
- If the answer that holds the token is lost, the one-time password may be used up. The helper cannot tell. It tries again until Zonneplan has refused the password three times or the link has expired, and then the next trigger sends a new email. How Zonneplan responds in this case is not known.
- A status such as 403 or 404 does not tell whether the token is bad, so it counts as an outage. A firewall or a changed address is a likelier cause, and a login does not solve those. If Zonneplan refused a token that way, no email would follow until the user deletes the token file. The log names the status on each trigger.
- The rate limits of the interface are not known. The helper does not use conditional requests.
