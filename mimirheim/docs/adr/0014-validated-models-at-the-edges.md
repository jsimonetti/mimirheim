# Validated models for configuration and inputs

Status: accepted
Date: 2026-12-30 (recorded; taken over from IMPLEMENTATION_DETAILS)

## Context

Configuration comes from a file that a person edits. Inputs come over MQTT from inverters, sensors and scripts that mimirheim does not control.

## Decision

- **Pydantic models hold both.** Type, limits, default and description of a field are declared once. The reference tables of the wiki and the contract snapshot are generated from them.
- **Unknown fields are an error** (`extra="forbid"`), in every model. A renamed or misspelled field then gives a clear message, and not a value that is silently ignored. This is also why the configuration has no version number.
- **Each type of device has its own section** (`batteries`, `pv_arrays`), not one list of devices with a `type` field. Each section then has one schema, which a form can show. The type in the output follows from the section. Names must be unique over all sections, because they are the keys of the output.
- **Inputs are checked when they arrive.** A battery that reports -999 kWh is rejected, and not planned around. Conversion from raw messages happens in one place.
- **All inputs of a solve are in one `SolveBundle`.** It is written to a debug dump and read back without a list of fields, so a solve can be repeated from its dump.
- **A device takes its configuration model as it is.** A new field is then available in the device without changing a constructor, and its limits have been checked.
- **Devices get their inputs handed to them.** They never read MQTT or files. Configuration does not import the core or MQTT.
- **The result of a solve depends only on the bundle and the configuration.** The solver, the MQTT layer and the tests can then be used without each other. The clock is read only for the time budget.
- **Confidence comes from the publisher of a forecast.** mimirheim does not calculate it. A formula inside mimirheim, such as an exponential decay, would not suit every source, would make forecast quality a solver setting, and would keep publishers from using better models.
- **Power forecasts are not interpolated.** A value holds until the next one, because forecast services give the average power of an interval. Interpolation would invent a slow rise at sunrise that the data does not have.
- **No series is extended past its last value.**

- **Debug dumps are off by default.** Writing files after every solve would fill the disk.

## Known limitations

- A dump contains prices, states of charge, whether a car is plugged in, and the schedule. It contains no passwords, because the `mqtt` section is left out. Restrict the access to its directory to the user that runs mimirheim.
