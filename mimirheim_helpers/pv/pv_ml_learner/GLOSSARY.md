# PV ML Learner

The vocabulary of the helper that learns a per-array mapping from hourly
weather to PV production, and publishes PV forecasts from it. Training and
inference draw their weather from the same kind of source: numerical weather
model output, not station observations.

## Language

### Weather data

**Weather history**:
Hourly weather for elapsed hours, taken from archived weather-model forecasts,
and paired with PV actuals to train a model.
_Avoid_: observations, KNMI data, actual weather

**Forecast snapshot**:
One fetch of hourly weather for upcoming hours, used as model input to produce
a PV forecast.
_Avoid_: Meteoserver forecast, weather forecast (when the single fetch is meant)

**Weather model**:
The numerical weather prediction model whose output supplies both weather
history and forecast snapshots.
_Avoid_: weather source, station

### Production data

**PV actuals**:
Measured hourly PV energy per array, read from Home Assistant statistics.
_Avoid_: production history, measurements

### Cycles

**Training cycle**:
A run that ingests new weather history and PV actuals, retrains every array's
model, and then performs an inference cycle.
_Avoid_: ingest, retrain

**Inference cycle**:
A run that takes a fresh forecast snapshot and publishes a PV forecast for
every array.
_Avoid_: prediction run, forecast fetch
