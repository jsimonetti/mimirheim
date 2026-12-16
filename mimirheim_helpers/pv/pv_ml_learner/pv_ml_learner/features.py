"""Feature engineering for PV production forecasting.

This module converts ``TrainingRow`` dataclasses into a pandas DataFrame/Series
pair ready for XGBoost training, and converts a single forecast step
into an equivalent inference row.

The feature set is identical at training and inference time:

- Weather: ``ghi_wm2`` and ``rain_mm`` always; ``wind_ms``, ``temp_c``,
  ``direct_wm2``, ``diffuse_wm2``, ``snowfall_cm`` and ``snow_depth_m`` when
  the weather model reports them.
- Sun geometry: ``sun_elevation_deg`` and ``sun_azimuth_deg`` for the site,
  taken at the middle of the hour because the weather values are hourly means.
- Calendar: ``month`` and ``week_nr``, for seasonal effects that the sun's
  position does not explain, such as foliage shading.

An optional column is excluded from the feature matrix when it is absent from
all training rows, and the same feature list must be passed to
``build_inference_row`` at inference time. A column in the saved feature list
that cannot be derived raises ``ValueError``.

This module does not read from or write to disk, perform network I/O, or
interact with the database.
"""

from __future__ import annotations

import datetime
import logging

import pandas as pd

from pv_ml_learner.config import SiteConfig
from pv_ml_learner.dataset_builder import TrainingRow
from pv_ml_learner.solar_position import solar_position
from pv_ml_learner.storage import ForecastRow

logger = logging.getLogger(__name__)

# Columns that are always present in both training and inference.
_REQUIRED_COLS: list[str] = [
    "ghi_wm2",
    "rain_mm",
    "sun_elevation_deg",
    "sun_azimuth_deg",
    "month",
    "week_nr",
]

# Optional weather columns: included only when they are not uniformly None in
# training data. A partly missing column is kept; XGBoost handles NaN natively.
_OPTIONAL_COLS: list[str] = [
    "wind_ms",
    "temp_c",
    "direct_wm2",
    "diffuse_wm2",
    "snowfall_cm",
    "snow_depth_m",
]

_HALF_HOUR_S = 1800


def _derived_features(hour_start_ts: int, site: SiteConfig) -> dict[str, object]:
    """Return the sun geometry and calendar features for one hour."""
    sun = solar_position(hour_start_ts + _HALF_HOUR_S, site.latitude, site.longitude)
    date = datetime.datetime.fromtimestamp(hour_start_ts, tz=datetime.timezone.utc)
    return {
        "sun_elevation_deg": sun.elevation_deg,
        "sun_azimuth_deg": sun.azimuth_deg,
        "month": date.month,
        "week_nr": date.isocalendar()[1],
    }


def build_training_matrix(
    rows: list[TrainingRow],
    site: SiteConfig,
) -> tuple[pd.DataFrame, pd.Series]:
    """Convert a list of training rows into a feature matrix and target series.

    Optional weather columns are excluded when they are ``None`` for every row
    in the list. This prevents the model receiving a column with no values.

    Args:
        rows: Pre-filtered training rows from ``dataset_builder.build_training_rows``.
        site: Location of the installation, used for the sun geometry.

    Returns:
        A tuple ``(X, y)`` where ``X`` is a ``pd.DataFrame`` of features and
        ``y`` is a ``pd.Series`` of ``kwh_actual`` values aligned by index.
    """
    optional = [col for col in _OPTIONAL_COLS if any(getattr(r, col) is not None for r in rows)]
    col_order = _REQUIRED_COLS + optional

    records = []
    for row in rows:
        rec: dict[str, object] = {
            "ghi_wm2": row.ghi_wm2,
            "rain_mm": row.rain_mm,
            **_derived_features(row.hour_utc, site),
        }
        for col in optional:
            rec[col] = getattr(row, col)
        records.append(rec)

    # float for the optional columns turns None into NaN rather than object dtype.
    X = pd.DataFrame(records, columns=col_order).astype({col: float for col in optional})
    y = pd.Series([r.kwh_actual for r in rows], name="kwh_actual")
    return X, y


def build_inference_row(
    step_ts: datetime.datetime,
    forecast_row: ForecastRow,
    feature_list: list[str],
    site: SiteConfig,
) -> pd.DataFrame:
    """Build a single-row feature DataFrame for one forecast step.

    The returned DataFrame has exactly the columns in ``feature_list``, which
    must match the columns produced by ``build_training_matrix`` for the current
    model.  The feature list is stored in the model metadata at training time
    and loaded at inference time.

    Args:
        step_ts: UTC-aware datetime of the start of the forecast hour.
        forecast_row: Forecast data for the step.
        feature_list: Ordered list of column names produced during training.
            Determines which optional columns are included.
        site: Location of the installation, used for the sun geometry.

    Returns:
        A one-row ``pd.DataFrame`` with columns equal to ``feature_list``. A
        missing optional weather value is NaN.

    Raises:
        ValueError: If a column in ``feature_list`` cannot be derived from
            ``forecast_row`` or ``step_ts``.
    """
    available: dict[str, object] = {
        "ghi_wm2": forecast_row.ghi_wm2,
        "rain_mm": forecast_row.rain_mm,
        **_derived_features(int(step_ts.timestamp()), site),
        **{col: getattr(forecast_row, col) for col in _OPTIONAL_COLS},
    }

    missing = [col for col in feature_list if col not in available]
    if missing:
        raise ValueError(
            f"Inference feature list contains columns that cannot be derived "
            f"from the forecast row: {missing}."
        )

    record = {col: available[col] for col in feature_list}
    optional = [col for col in feature_list if col in _OPTIONAL_COLS]
    return pd.DataFrame([record], columns=feature_list).astype({col: float for col in optional})
