# zonneplan\_prices

Fetches electricity prices from the Zonneplan API and publishes them to
an MQTT topic in the format expected by mimirheim. Intended to be used alongside
the mimirheim solver as a drop-in replacement for the Nordpool prices helper.

Zonneplan is a Dutch energy supplier that publishes dynamic all-in consumer
prices, either hourly or in 15-minute (quarter-hourly) blocks depending on
configuration. Unlike Nordpool, no API key is needed — authentication uses
an email OTP flow that the daemon handles automatically.

---

## How it works

1. On each trigger message the daemon checks whether a valid access token is
   available on disk.
2. If no token exists, or the token has expired and Zonneplan refuses to renew
   it, the daemon sends a login email to the configured address and looks for the click
   in the background. **The user must click the link in the email once, within
   four minutes.**
3. Once authenticated, the daemon fetches the configured consumer-price chart
   (hourly or quarter-hourly, see `price_interval` below) from
   `GET /api/consumer-prices/charts/{chart_name}`, applies the configured
   price formulas, and publishes the result retained to the output topic.
4. The token is persisted to disk and automatically refreshed on subsequent
   cycles — the email link is only needed once per token lifetime.

---

## Configuration

```yaml
mqtt:
  host: localhost
  port: 1883
  client_id: zonneplan-prices

trigger_topic: mimir/input/tools/prices/trigger
output_topic: mimir/input/prices   # optional; defaults to {mimir_topic_prefix}/input/prices

zonneplan:
  email: your@email.com            # required for first-time authentication
  token_file: /data/zonneplan_token.json   # must be on a persistent volume
  price_interval: hourly           # optional; "hourly" (default) or "quarter_hourly"
  import_formula: "price"          # optional; see Formulas section
  export_formula: "0.0"            # optional; see Formulas section

# Optional — trigger a mimirheim solve after each successful price fetch.
signal_mimir: false
mimir_trigger_topic: mimir/trigger

# Optional — publish HA MQTT discovery (creates a button in Home Assistant).
ha_discovery:
  enabled: true
  discovery_prefix: homeassistant
  device_name: "Zonneplan Prices"

# Optional — publish per-cycle statistics.
stats_topic: mimir/stats/zonneplan
```

### Formulas

Both `import_formula` and `export_formula` are Python expressions evaluated
per price step. Three variables are available:

| Variable | Type | Description |
|---|---|---|
| `price` | float | All-in import price incl. VAT, EUR/kWh |
| `price_excl_tax` | float | Import price excl. VAT, EUR/kWh |
| `ts` | datetime | Step start time (UTC-aware) |

Examples:

```yaml
import_formula: "price"                               # pass through all-in price (default)
import_formula: "price_excl_tax * 1.21 + 0.05"        # add fixed markup to excl-VAT price
import_formula: "price + (0.05 if ts.hour < 7 else 0.10)"  # time-of-day tariff
export_formula: "price_excl_tax * 0.8"                # 80% of excl-VAT price
```

---

## Docker deployment

The token file **must be on a persistent Docker volume**. If it lives inside the
container filesystem it is lost on every container restart and the email auth
flow repeats from scratch each time.

Mount the directory containing `config.yaml` as a volume and set `token_file`
to a path within it:

```yaml
# config.yaml
zonneplan:
  token_file: /data/zonneplan_token.json
```

```yaml
# docker-compose.yml (excerpt)
volumes:
  - ./data:/data
```

---

## Authentication flow detail

The daemon handles authentication without any CLI commands:

1. **First run with no token**: at the first trigger the daemon sends a login email and logs a WARNING. Check your inbox and click the activation link within four minutes.
2. **Waiting for the click**: the daemon asks Zonneplan every two seconds whether you clicked, in the background. Meanwhile it handles other messages, such as those of the config editor. A trigger does not send a second email and does not fetch prices. It logs a WARNING (`Still waiting for Zonneplan activation`).
3. **After the click**: the daemon saves the token, and fetches and publishes the prices at once. No restart and no new trigger are needed. If `stats_topic` is set, this fetch is reported as a run of its own.
4. **No click within four minutes**: the daemon logs once that the link has expired and stops looking. It does not send a new email by itself. The next trigger does, for example the button in Home Assistant.
5. **Subsequent runs**: the access token is refreshed automatically. The login email is only sent again if the refresh token itself expires (typically after weeks or months).

The pending login is stored in a `_pending.json` file next to the token file. If the container restarts while a login is pending, the daemon continues to look for the click for the rest of the four minutes, without a trigger and without a new email. If you corrected a wrong email address, the new address is used after the pending login has expired.

If Zonneplan cannot be reached or reports a fault while the daemon renews the token, the daemon keeps the token and sends no email. It logs a WARNING (`Could not renew the Zonneplan token`) with the reason, leaves the last prices in place, and tries again at the next trigger. Only HTTP 400 or 401 counts as a refused token (`Zonneplan refused the stored token`) and leads to a login email. If the first message keeps coming back while Zonneplan works, delete the token file. The next trigger then sends a login email.

If the connection to Zonneplan fails while the daemon waits for the click, or while it fetches the token after the click, it keeps trying until the link expires. If Zonneplan refuses the login three times after the click (HTTP 400 or 401), the daemon stops, and the next trigger sends a new email. This can also happen when the connection failed at the moment that Zonneplan returned the token, because the login can be used only once.

---

## Output format

Each step in the published JSON array:

```json
{
  "ts": "2026-05-28T10:00:00+00:00",
  "import_eur_per_kwh": 0.154619,
  "export_eur_per_kwh": 0.0,
  "confidence": 1.0
}
```

The payload is published retained. mimirheim reads it on the configured prices
input topic.
