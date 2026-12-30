# Base load from recorder statistics

Status: accepted
Date: 2026-12-30 (recorded; the decision was taken earlier, in plan 51)

## Context

The helper `baseload_ha_db` averages the hourly statistics of Home Assistant per hour of the day. At first it could only read power sensors. It also trusted every value. An inverter of 2,500 W once wrote 250,255 W and 118,845 W to the database, both at the same hour of the day. The forecast then showed a peak of 7 kW every evening.

## Decision

- **The unit decides how a sensor is read.** A power unit uses the hourly mean. An energy unit uses the difference between two counter values. There is no setting for it. An unknown unit is an error.
- **Extreme values are dropped, not capped.** A capped value still distorts the average, and nobody sees it. Each dropped value is logged.
- **The limit is ten times the 99th percentile of the sensor's own values.** The factor can be set per sensor. The percentile is only used for this limit, never as a forecast.
- **If that percentile is zero, the values above zero are used.** Otherwise every reading of a mostly idle device would be dropped.
- **With fewer than 24 values nothing is dropped.** A limit from less than one day means nothing.
- **A falling counter is dropped.** It points to an error in the data.
- **Everything is converted to kWh per hour when it is read.** The forecast code does not know units.

## Rejected options

- **The 95th percentile**, as planned. A washing machine is idle for more than 95 percent of the hours. Its limit then lies in the idle range, and real washing cycles are dropped.
- **The highest value as a fallback for idle devices**, as planned. The highest value can be the error itself.
- **A setting for the sensor type.** The unit already tells it.
