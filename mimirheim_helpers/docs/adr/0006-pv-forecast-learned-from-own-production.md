# A PV forecast learned from own production

Status: accepted
Date: 2026-12-30 (recorded; the decision was taken earlier, in plans 41 and 53, and the change to Open-Meteo in #236)

## Context

A general solar forecast does not know the shading, orientation and losses of one roof. Home Assistant already stores the hourly production. The learner trains a model (XGBoost) on that production and past weather, and applies it to the weather forecast.

The first version trained on measurements of the Dutch weather institute KNMI and predicted with Meteoserver. Both cover only the Netherlands, and their values differ in nature. Since #236 both come from Open-Meteo: old forecasts for training, the current forecast for prediction. The model now learns from the same kind of data as it receives later.

## Decision

- **At least twelve different calendar months are needed.** This kind of model cannot predict a season it has not seen. After a summer it would be wrong in December. The user can lower the limit while data is being collected.
- **Night is decided by radiation, not by the clock.** Hours with 5 W/m2 or less are left out of training and predicted as zero. Thousands of zero hours would otherwise dominate the training.
- **Hours with limited production are left out, not marked.** Whether an inverter is limited in the future depends on the plan that mimirheim still has to make. A model cannot use that as input.
- **Missing values stay missing.** A zero in place of an unknown temperature would teach the model something false. An hour without production data gives no training row.
- **Units are converted when data is fetched.** Everything in storage has its final unit, so training and prediction cannot differ.
- **Confidence comes from the measured error of the model**, and falls after 6 and 24 hours. It stays between 0.30 and 0.95.
- **A prediction is never above 1.1 times the peak power.**
- **Training and prediction each have a trigger topic.** Planning is left to the scheduler helper or Home Assistant. Without a model, training starts at once.
- **Home Assistant's database is only read.** It is set as a database URL, as in the base load helper, so PostgreSQL and MariaDB work too. A SQLite file is opened read-only. The database drivers are separate extras.

## Rejected options

- **Sunrise and sunset to find the night.** The sun can be up without useful radiation.
- **The limited state as an input of the model.** See above.
- **A path to the database file.** It only works for SQLite. A plain path is refused with an explanation.
- **Raw sensor states from Home Assistant.** They are irregular power readings. The hourly statistics contain energy.

## Known limitations

- Leaving out limited hours (`exclude_limiting_entity_ids`) works only with numeric sensors that have an hourly mean in Home Assistant. An on/off sensor has no hourly statistics and needs a numeric helper sensor. The table with raw states was not used for this, because it usually goes back only a few days.
- Several models at once, training again after corrected data, and a user interface were left out on purpose.
