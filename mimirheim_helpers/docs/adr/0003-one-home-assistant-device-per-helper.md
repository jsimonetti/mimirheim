# One Home Assistant device per helper

Status: accepted
Date: 2026-12-30 (recorded; the decision was taken earlier, in plans 46, 59 and 60)

## Context

Helpers announce entities to Home Assistant through MQTT discovery: a button to start a run, sensors for the run statistics, and a sensor that shows the forecast. The entities of one helper belong together. Retained discovery messages of removed entities must also disappear.

## Decision

- **Cleaning up needs no search.** A helper knows every discovery topic it could ever use. On each connect it publishes the topics it needs now and clears the others. Clearing a topic that holds nothing does no harm.
- **Several calls can share a device.** The PV learner has two buttons and one forecast sensor per array. Each has its own entity name, and all pass the same `device_id`.
- **The forecast sensor shows the first element of the published list.** Home Assistant templates cannot reliably compare the timestamps in a list with the current time. Helpers publish only current and future steps, so the first one is close enough. The full list is available as an attribute for charts.
- **Price sensors have no device class.** The class `monetary` does not fit a price per kWh.

## Rejected options

- **Asking the broker which topics exist.** This needs a second connection and a guess at how long to wait for the answers.
- **One call with a list of buttons.** It would change every caller and the clean-up code for one helper.
- **Sensors that are disabled by default.** The plan chose this to keep the recorder small. It was built the other way around, and the reason was not recorded. Whoever does not want the sensor sets `forecast_sensor: false`.

## Known limitations

- When an array is removed from the PV learner, its forecast sensor stays in Home Assistant until the retained message is cleared by hand. The name is no longer known at that point.
- The statistics sensors for training and for inference read the same topic, so they always show the same run. The plan expected them to differ.
