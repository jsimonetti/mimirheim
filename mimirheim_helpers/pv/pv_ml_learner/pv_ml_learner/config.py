"""Configuration schema for the mimirheim pv_ml_learner daemon.

This module defines the Pydantic models that represent the pv_ml_learner YAML
configuration file. It is the single source of truth for field names, types,
constraints, and defaults.

What this module does not do:
- It does not import from mimirheim core or any other tool.
- It does not perform any I/O, HTTP, or MQTT operations.
- It does not import from other pv_ml_learner modules.
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field, model_validator

from helper_common.config import HomeAssistantConfig as _HelperHaDiscoveryConfig, MqttConfig
import helper_common.topics as _topics


class OpenMeteoConfig(BaseModel):
    """Open-Meteo API parameters for weather history and forecasts.

    Field names and semantics mirror ``pv_openmeteo``'s ``OpenMeteoApiConfig``
    where the two overlap. Training reads archived model runs from the
    Historical Forecast API at ``historical_base_url``; inference reads the
    current forecast from ``base_url``.

    Attributes:
        api_key: API key for a commercial Open-Meteo subscription. When None
            (the default), the free public endpoints are used.
        base_url: Forecast API base URL. Point this at
            ``https://customer-api.open-meteo.com`` for a commercial
            subscription, or at a self-hosted Open-Meteo instance.
        historical_base_url: Historical Forecast API base URL, used to fetch
            archived forecasts for training.
        weather_model: Name of the Open-Meteo weather model to request, for
            example ``icon_seamless``. When None, Open-Meteo picks the best
            available model per location (``best_match``). The same model is
            used for training and inference.
        forecast_horizon_hours: Number of hourly forecast steps to store and
            use for inference. The API supports up to 16 days (384 hours).
    """

    model_config = ConfigDict(extra="forbid")

    api_key: str | None = Field(
        default=None,
        description="Open-Meteo API key. Null = the free public endpoint."
    )
    base_url: str = Field(
        default="https://api.open-meteo.com",
        description="API base URL. Change for a commercial or self-hosted endpoint."
    )
    historical_base_url: str = Field(
        default="https://historical-forecast-api.open-meteo.com",
        description="Historical Forecast API base URL, used for training data."
    )
    weather_model: str | None = Field(
        default=None,
        description="Open-Meteo weather model name. Null lets Open-Meteo choose per location."
    )
    forecast_horizon_hours: int = Field(
        default=48,
        ge=1,
        le=384,
        description="Number of hourly forecast steps to use (1-384)."
    )

    @property
    def effective_weather_model(self) -> str:
        """The weather model Open-Meteo serves: ``weather_model``, or ``best_match`` when unset."""
        return self.weather_model or "best_match"


class SiteConfig(BaseModel):
    """Geographic location of the installation.

    Attributes:
        latitude: Site latitude in decimal degrees (positive = north).
        longitude: Site longitude in decimal degrees (positive = east).
    """

    model_config = ConfigDict(extra="forbid")

    latitude: float = Field(
        ge=-90.0,
        le=90.0,
        description="Site latitude in decimal degrees."
    )
    longitude: float = Field(
        ge=-180.0,
        le=180.0,
        description="Site longitude in decimal degrees."
    )


class HomeAssistantConfig(BaseModel):
    """Home Assistant database reader configuration.

    Per-array entity IDs and limiting sensor lists are configured on each
    ArrayConfig entry, not here. This model only holds the shared database
    connection details.

    Attributes:
        db_url: SQLAlchemy connection URL for the Home Assistant recorder
            database. Accepts any backend supported by SQLAlchemy. Examples:

            SQLite (most common for local HA installs):
                sqlite:////config/home-assistant_v2.db

            PostgreSQL (external HA database):
                postgresql+psycopg2://user:pass@host/homeassistant

            MariaDB / MySQL:
                mysql+pymysql://user:pass@host/homeassistant

            Note: bare filesystem paths (``/config/...``) are not accepted.
            The ``sqlite:///`` scheme prefix is required even for local files.
    """

    model_config = ConfigDict(extra="forbid")

    db_url: str = Field(
        description=(
            "SQLAlchemy connection URL for the HA recorder database. "
            "Examples: sqlite:////config/home-assistant_v2.db, "
            "postgresql+psycopg2://user:pass@host/homeassistant, "
            "mysql+pymysql://user:pass@host/homeassistant."
        )
    )

    @model_validator(mode="after")
    def _validate_db_url_has_scheme(self) -> HomeAssistantConfig:
        if "://" not in self.db_url:
            # The value is not quoted, because it can hold a password.
            raise ValueError(
                "homeassistant.db_url must be a full SQLAlchemy URL "
                "(e.g. sqlite:////config/home-assistant_v2.db), "
                "not a bare path."
            )
        return self


class ArrayConfig(BaseModel):
    """Configuration for a single PV array.

    Each array has its own production sensors, forecast output topic, and
    model storage paths. Multiple arrays can be configured when the
    installation has more than one inverter or independently metered array.

    The entry key in the ``arrays`` map is the array identifier. It is used
    in log messages, to key actuals rows in the database, and to derive the
    default output topic matching the mimirheim ``pv_arrays`` device name.

    Attributes:
        peak_power_kwp: Installed peak power in kWp. Predictions above
            peak_power_kwp * 1.1 are clamped to that ceiling.
        output_topic: MQTT topic on which the forecast is published (retained).
            When not set, derived as
            ``'{mimir_topic_prefix}/input/pv/{array_key}/forecast'`` where
            ``array_key`` is the ``arrays`` map key for this entry.
        sum_entity_ids: One or more HA energy sensor entity IDs whose hourly
            production is summed for this array.
        model_path: Path where the trained XGBoost model is serialised.
        metadata_path: Path for the JSON metadata file written alongside the
            model.
        exclude_limiting_entity_ids: Optional numeric sensors that are above 0
            while this array's inverter limits production, and 0 otherwise.
            Hours with an hourly mean above 0 are excluded from the dataset.
            The sensors need ``state_class: measurement``. An on/off sensor has
            no hourly statistics and needs a numeric helper sensor.
    """

    model_config = ConfigDict(extra="forbid")

    peak_power_kwp: float = Field(
        gt=0,
        description="Installed PV peak power in kWp."
    )
    output_topic: str | None = Field(
        default=None,
        description=(
            "MQTT topic for the retained forecast payload. "
            "Defaults to '{mimir_topic_prefix}/input/pv/{array_key}/forecast' when not set."
        )
    )
    sum_entity_ids: list[str] = Field(
        min_length=1,
        description="Entity IDs to sum for hourly PV production."
    )
    model_path: str = Field(description="joblib model file path.")
    metadata_path: str = Field(description="JSON metadata file path.")
    exclude_limiting_entity_ids: list[str] = Field(
        default_factory=list,
        description=(
            "Numeric sensors that are above 0 while the inverter limits production. "
            "Hours with a mean above 0 are excluded from training. "
            "Each needs state_class measurement; an on/off sensor needs a "
            "numeric helper sensor in Home Assistant."
        )
    )


class StorageConfig(BaseModel):
    """Path for the shared persistent SQLite database.

    Model and metadata paths are configured per-array in ArrayConfig.
    The SQLite database (Open-Meteo weather history, forecast snapshots, and
    all PV actuals keyed by array name) is shared across all arrays.

    Attributes:
        db_path: Path to the SQLite database.
    """

    model_config = ConfigDict(extra="forbid")

    db_path: str = Field(description="SQLite database path.")


class HyperparamConfig(BaseModel):
    """XGBoost hyperparameter search grid.

    Each field is a list of values to try in the TimeSeriesSplit grid search.
    Remove the field (or omit the entire ``hyperparams`` block) to use the
    default single-value grid.

    Attributes:
        n_estimators: Number of boosting rounds to try.
        max_depth: Maximum tree depth values to try.
        learning_rate: Learning rate (eta) values to try.
        subsample: Row subsampling fraction values to try.
        min_child_weight: Minimum child weight values to try.
    """

    model_config = ConfigDict(extra="forbid")

    n_estimators: list[int] = Field(default=[200])
    max_depth: list[int] = Field(default=[5])
    learning_rate: list[float] = Field(default=[0.08])
    subsample: list[float] = Field(default=[0.9])
    min_child_weight: list[int] = Field(default=[1])


class TrainingConfig(BaseModel):
    """Model training and inference trigger configuration.

    Training and inference are triggered by publishing any message to the
    respective MQTT topics. Scheduling is the responsibility of the caller
    (Home Assistant automation, external cron, Node-RED, etc.).

    Attributes:
        train_trigger_topic: MQTT topic that triggers a full training cycle:
            ingest new Open-Meteo weather history and HA data, retrain all arrays, then immediately
            run an inference cycle. Defaults to the canonical helper trigger
            topic derived from ``mimir_topic_prefix``.
        inference_trigger_topic: MQTT topic that triggers an inference-only
            cycle: fetch a fresh Open-Meteo forecast, run all arrays, publish.
            Defaults to the canonical helper trigger topic derived from
            ``mimir_topic_prefix``.
        min_months_required: Minimum distinct calendar months required to
            train. Default 12. Lower temporarily while data accumulates.
        hyperparams: XGBoost grid search configuration.
        n_cv_splits: Number of TimeSeriesSplit CV folds.
    """

    model_config = ConfigDict(extra="forbid")

    train_trigger_topic: str | None = Field(
        default=None,
        description="MQTT topic that triggers a training run. Defaults to '{mimir_topic_prefix}/input/tools/pv_ml_learner/train'."
    )
    inference_trigger_topic: str | None = Field(
        default=None,
        description="MQTT topic that triggers an inference run. Defaults to '{mimir_topic_prefix}/input/tools/pv_ml_learner/infer'."
    )
    min_months_required: int = Field(
        default=12,
        ge=1,
        description="Minimum distinct calendar months required to train."
    )
    hyperparams: HyperparamConfig = Field(
        default_factory=HyperparamConfig,
        description="XGBoost grid search configuration."
    )
    n_cv_splits: int = Field(
        default=5,
        ge=2,
        description="Number of TimeSeriesSplit CV folds."
    )


class HaDiscoveryConfig(_HelperHaDiscoveryConfig):
    """Home Assistant MQTT discovery configuration for pv_ml_learner.

    Extends the shared ``HomeAssistantConfig`` with a device-name default
    appropriate for the PV ML Learner. All other fields (``enabled``,
    ``discovery_prefix``, ``forecast_sensor``) are inherited.

    Attributes:
        device_name: Device name shown in HA. Default 'MIMIRHEIM PV Learner'.
    """

    device_name: str = Field(default="MIMIRHEIM PV Learner")


class PvLearnerConfig(BaseModel):
    """Top-level configuration for the pv_ml_learner daemon.

    Attributes:
        mqtt: MQTT broker connection parameters.
        signal_mimir: If True, publish an empty message to mimir_trigger_topic
            after each complete forecast publish cycle (all arrays done).
        mimir_trigger_topic: mimirheim trigger topic. Required when signal_mimir is
            True.
        open_meteo: Open-Meteo API configuration (shared across all arrays).
        site: Geographic location of the installation.
        homeassistant: Home Assistant database configuration.
        arrays: One or more PV array configurations. Each array is trained,
            predicted, and published independently.
        storage: Path for the shared SQLite database.
        training: Training and inference trigger topic configuration.
        ha_discovery: HA MQTT discovery configuration.
        stats_topic: Optional base topic for run statistics. See
            ``train_stats_topic`` and ``inference_stats_topic``.
    """

    model_config = ConfigDict(extra="forbid")

    mqtt: MqttConfig = Field(description="MQTT broker connection settings.")
    mimir_topic_prefix: str = Field(
        default="mimir",
        description="mimirheim mqtt.topic_prefix. Used to derive default array output and trigger topics."
    )
    signal_mimir: bool = Field(
        default=False,
        description="Publish to mimir_trigger_topic after each forecast cycle."
    )
    mimir_trigger_topic: str | None = Field(
        default=None,
        description="mimirheim trigger topic. Defaults to '{mimir_topic_prefix}/input/trigger'."
    )
    open_meteo: OpenMeteoConfig = Field(
        default_factory=OpenMeteoConfig,
        description="Open-Meteo API configuration for weather history and forecasts."
    )
    site: SiteConfig = Field(description="Geographic location of the installation.")
    homeassistant: HomeAssistantConfig = Field(description="Home Assistant database configuration.")
    arrays: dict[str, ArrayConfig] = Field(
        min_length=1,
        description="Named map of PV array configurations. The key is used as the array identifier and mimirheim device name."
    )
    storage: StorageConfig = Field(description="Shared SQLite storage configuration.")
    training: TrainingConfig = Field(description="Training and inference trigger configuration.")
    ha_discovery: HaDiscoveryConfig = Field(default_factory=HaDiscoveryConfig)
    stats_topic: str | None = Field(
        default=None,
        description=(
            "Base topic for run statistics. Every training run is reported on "
            "'{stats_topic}/train', also one that starts by itself because a model is missing. "
            "Every triggered prediction is reported on '{stats_topic}/infer'. "
            "Nothing is published on the base topic itself, and a retained message "
            "on it is removed, so do not share it with another program."
        )
    )

    @model_validator(mode="after")
    def _derive_mimir_topics(self) -> "PvLearnerConfig":
        """Fill in mimirheim-side topics that were not explicitly set.

        Derives ``output_topic`` for each array that has not set one explicitly,
        using the ``arrays`` map key as the mimirheim ``pv_arrays`` device name.
        Also derives the default ``training`` trigger topics and ``mimir_trigger_topic``.
        """
        p = self.mimir_topic_prefix
        if self.training.train_trigger_topic is None:
            self.training.train_trigger_topic = _topics.helper_trigger_topic(p, "pv_ml_learner", "train")
        if self.training.inference_trigger_topic is None:
            self.training.inference_trigger_topic = _topics.helper_trigger_topic(p, "pv_ml_learner", "infer")
        for key, arr in self.arrays.items():
            if arr.output_topic is None:
                arr.output_topic = _topics.pv_forecast_topic(p, key)
        if self.mimir_trigger_topic is None:
            self.mimir_trigger_topic = _topics.trigger_topic(p)
        return self

    @property
    def train_stats_topic(self) -> str | None:
        """Topic for the statistics of training runs, or None when not configured."""
        if self.stats_topic is None:
            return None
        return f"{self.stats_topic}/train"

    @property
    def inference_stats_topic(self) -> str | None:
        """Topic for the statistics of predictions, or None when not configured."""
        if self.stats_topic is None:
            return None
        return f"{self.stats_topic}/infer"

    # Pydantic runs these validators in the order in which they are defined. This
    # one needs the trigger topics that _derive_mimir_topics fills in.
    @model_validator(mode="after")
    def _stats_must_not_trigger_a_run(self) -> "PvLearnerConfig":
        """Refuse a ``stats_topic`` that makes the daemon trigger itself.

        With ``stats_topic: mimir/input/tools/pv_ml_learner`` the statistics of a
        training run would arrive on the default training trigger and start the
        next training run, without end.
        """
        published = {self.stats_topic, self.train_stats_topic, self.inference_stats_topic}
        for trigger in (
            self.training.train_trigger_topic,
            self.training.inference_trigger_topic,
        ):
            if trigger in published:
                raise ValueError(
                    f"stats_topic {self.stats_topic!r} makes the run statistics "
                    f"use the trigger topic {trigger!r}. Choose another stats_topic, "
                    f"for example '{self.stats_topic}/stats'."
                )
        return self

    @model_validator(mode="after")
    def _set_client_id_default(self) -> "PvLearnerConfig":
        """Set the default MQTT client identifier when not explicitly configured."""
        if not self.mqtt.client_id:
            self.mqtt.client_id = "mimir-pv-forecast"
        return self
