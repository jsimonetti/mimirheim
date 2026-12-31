"""Tests for pv_ml_learner.config.

All tests confirm the Pydantic schema accepts valid input and rejects invalid
input. No I/O is performed; all tests operate on in-memory dicts only.
"""

from __future__ import annotations

import pytest
from pydantic import ValidationError


def _valid_config() -> dict:
    """Return a minimal but fully valid raw config dict."""
    return {
        "mqtt": {
            "host": "localhost",
            "port": 1883,
            "client_id": "pv-learner",
            "username": None,
            "password": None,
        },
        "signal_mimir": False,
        "open_meteo": {
            "api_key": None,
            "forecast_horizon_hours": 48,
        },
        "site": {
            "latitude": 52.10,
            "longitude": 5.18,
        },
        "homeassistant": {
            "db_url": "sqlite:////config/home-assistant_v2.db",
        },
        "arrays": {
            "main": {
                "peak_power_kwp": 5.2,
                "output_topic": "mimir/input/pv_forecast/main",
                "sum_entity_ids": ["sensor.solaredge_energy_today"],
                "model_path": "/data/pv_ml_learner_main.joblib",
                "metadata_path": "/data/pv_ml_learner_main_meta.json",
            }
        },
        "storage": {
            "db_path": "/data/pv_ml_learner.db",
        },
        "training": {
            "train_trigger_topic": "mimir/input/tools/pv_ml_learner/train",
            "inference_trigger_topic": "mimir/input/tools/pv_ml_learner/infer",
            "min_months_required": 12,
            "n_cv_splits": 5,
        },
        "ha_discovery": {
            "enabled": False,
        },
    }


class TestValidConfig:
    def test_valid_full_config_parses(self) -> None:
        from pv_ml_learner.config import PvLearnerConfig

        cfg = PvLearnerConfig.model_validate(_valid_config())
        assert cfg.site.latitude == 52.10
        assert cfg.site.longitude == 5.18
        assert cfg.open_meteo.forecast_horizon_hours == 48
        assert cfg.training.min_months_required == 12

    def test_open_meteo_block_omitted_uses_defaults(self) -> None:
        from pv_ml_learner.config import PvLearnerConfig

        raw = _valid_config()
        del raw["open_meteo"]
        cfg = PvLearnerConfig.model_validate(raw)
        assert cfg.open_meteo.api_key is None
        assert cfg.open_meteo.base_url == "https://api.open-meteo.com"
        assert (
            cfg.open_meteo.historical_base_url
            == "https://historical-forecast-api.open-meteo.com"
        )
        assert cfg.open_meteo.weather_model is None
        assert cfg.open_meteo.forecast_horizon_hours == 48

    @pytest.mark.parametrize("hours", [1, 384])
    def test_forecast_horizon_hours_bounds_accepted(self, hours: int) -> None:
        from pv_ml_learner.config import PvLearnerConfig

        raw = _valid_config()
        raw["open_meteo"]["forecast_horizon_hours"] = hours
        cfg = PvLearnerConfig.model_validate(raw)
        assert cfg.open_meteo.forecast_horizon_hours == hours

    def test_exclude_limiting_entity_ids_absent_defaults_to_empty_list(self) -> None:
        """When exclude_limiting_entity_ids is omitted from an array it defaults to []."""
        from pv_ml_learner.config import PvLearnerConfig

        cfg = PvLearnerConfig.model_validate(_valid_config())
        assert cfg.arrays["main"].exclude_limiting_entity_ids == []

    def test_exclude_limiting_entity_ids_present_parses(self) -> None:
        from pv_ml_learner.config import PvLearnerConfig

        raw = _valid_config()
        raw["arrays"]["main"]["exclude_limiting_entity_ids"] = [
            "sensor.solaredge_export_limited"
        ]
        cfg = PvLearnerConfig.model_validate(raw)
        assert cfg.arrays["main"].exclude_limiting_entity_ids == [
            "sensor.solaredge_export_limited"
        ]

    def test_signal_mimir_with_trigger_topic_parses(self) -> None:
        from pv_ml_learner.config import PvLearnerConfig

        raw = _valid_config()
        raw["signal_mimir"] = True
        raw["mimir_trigger_topic"] = "mimir/input/trigger"
        cfg = PvLearnerConfig.model_validate(raw)
        assert cfg.signal_mimir is True


class TestRejectedConfig:
    def test_min_months_required_below_1_rejected(self) -> None:
        from pv_ml_learner.config import PvLearnerConfig

        raw = _valid_config()
        raw["training"]["min_months_required"] = 0
        with pytest.raises(ValidationError):
            PvLearnerConfig.model_validate(raw)

    def test_missing_site_rejected(self) -> None:
        from pv_ml_learner.config import PvLearnerConfig

        raw = _valid_config()
        del raw["site"]
        with pytest.raises(ValidationError):
            PvLearnerConfig.model_validate(raw)

    @pytest.mark.parametrize(
        ("field", "value"),
        [("latitude", -90.1), ("latitude", 90.1), ("longitude", -180.1), ("longitude", 180.1)],
    )
    def test_out_of_range_site_coordinate_rejected(self, field: str, value: float) -> None:
        from pv_ml_learner.config import PvLearnerConfig

        raw = _valid_config()
        raw["site"][field] = value
        with pytest.raises(ValidationError):
            PvLearnerConfig.model_validate(raw)

    @pytest.mark.parametrize("hours", [0, 385])
    def test_out_of_range_forecast_horizon_hours_rejected(self, hours: int) -> None:
        from pv_ml_learner.config import PvLearnerConfig

        raw = _valid_config()
        raw["open_meteo"]["forecast_horizon_hours"] = hours
        with pytest.raises(ValidationError):
            PvLearnerConfig.model_validate(raw)

    def test_empty_sum_entity_ids_rejected(self) -> None:
        from pv_ml_learner.config import PvLearnerConfig

        raw = _valid_config()
        raw["arrays"]["main"]["sum_entity_ids"] = []
        with pytest.raises(ValidationError):
            PvLearnerConfig.model_validate(raw)

    def test_signal_mimir_without_explicit_trigger_uses_derived_topic(self) -> None:
        """When signal_mimir is True and no explicit trigger topic is given, the derived topic is used."""
        from pv_ml_learner.config import PvLearnerConfig

        raw = _valid_config()
        raw["signal_mimir"] = True
        cfg = PvLearnerConfig.model_validate(raw)
        assert cfg.signal_mimir is True
        assert cfg.mimir_trigger_topic == "mimir/input/trigger"


class TestHomeAssistantDbUrl:
    def test_homeassistant_accepts_sqlite_url(self) -> None:
        """A sqlite:/// URL is accepted."""
        from pv_ml_learner.config import PvLearnerConfig

        raw = _valid_config()
        raw["homeassistant"] = {"db_url": "sqlite:////config/home-assistant_v2.db"}
        cfg = PvLearnerConfig.model_validate(raw)
        assert cfg.homeassistant.db_url == "sqlite:////config/home-assistant_v2.db"

    def test_homeassistant_accepts_postgres_url(self) -> None:
        """A postgresql:// URL is accepted."""
        from pv_ml_learner.config import PvLearnerConfig

        raw = _valid_config()
        raw["homeassistant"] = {"db_url": "postgresql+psycopg2://user:pass@host/ha"}
        PvLearnerConfig.model_validate(raw)

    def test_homeassistant_accepts_mysql_url(self) -> None:
        """A mysql:// URL is accepted."""
        from pv_ml_learner.config import PvLearnerConfig

        raw = _valid_config()
        raw["homeassistant"] = {"db_url": "mysql+pymysql://user:pass@host/ha"}
        PvLearnerConfig.model_validate(raw)

    def test_homeassistant_rejects_bare_path(self) -> None:
        """A bare filesystem path without a scheme raises ValidationError."""
        from pv_ml_learner.config import PvLearnerConfig

        raw = _valid_config()
        raw["homeassistant"] = {"db_url": "/config/home-assistant_v2.db"}
        with pytest.raises(ValidationError):
            PvLearnerConfig.model_validate(raw)

    def test_refused_url_is_not_quoted(self) -> None:
        """The message is logged and published, and the URL can hold a password."""
        from pv_ml_learner.config import PvLearnerConfig

        raw = _valid_config()
        raw["homeassistant"] = {"db_url": "postgresql//user:zebra7kiwi@host/ha"}
        with pytest.raises(ValidationError) as caught:
            PvLearnerConfig.model_validate(raw)
        assert "zebra7kiwi" not in caught.value.errors()[0]["msg"]

    def test_homeassistant_rejects_old_db_path_field(self) -> None:
        """The removed db_path field is rejected by extra='forbid'."""
        from pv_ml_learner.config import PvLearnerConfig

        raw = _valid_config()
        raw["homeassistant"] = {"db_path": "/config/home-assistant_v2.db"}
        with pytest.raises(ValidationError):
            PvLearnerConfig.model_validate(raw)

    def test_unknown_field_rejected(self) -> None:
        from pv_ml_learner.config import PvLearnerConfig

        raw = _valid_config()
        raw["unexpected_field"] = "should fail"
        with pytest.raises(ValidationError):
            PvLearnerConfig.model_validate(raw)


class TestHiooTopicDerivation:
    def test_array_output_topic_derived_from_name(self) -> None:
        """When output_topic is omitted, it is derived from mimir_topic_prefix and array name."""
        from pv_ml_learner.config import PvLearnerConfig

        raw = _valid_config()
        del raw["arrays"]["main"]["output_topic"]
        cfg = PvLearnerConfig.model_validate(raw)
        assert cfg.arrays["main"].output_topic == "mimir/input/pv/main/forecast"

    def test_array_output_topic_derived_custom_prefix(self) -> None:
        """Derivation respects a custom mimir_topic_prefix."""
        from pv_ml_learner.config import PvLearnerConfig

        raw = _valid_config()
        raw["mimir_topic_prefix"] = "mymimir"
        del raw["arrays"]["main"]["output_topic"]
        cfg = PvLearnerConfig.model_validate(raw)
        assert cfg.arrays["main"].output_topic == "mymimir/input/pv/main/forecast"

    def test_explicit_output_topic_not_overwritten(self) -> None:
        """An explicitly set output_topic is not overwritten by derivation."""
        from pv_ml_learner.config import PvLearnerConfig

        raw = _valid_config()
        # output_topic is explicitly set in _valid_config
        cfg = PvLearnerConfig.model_validate(raw)
        assert cfg.arrays["main"].output_topic == "mimir/input/pv_forecast/main"

    def test_mimir_trigger_topic_derived_from_prefix(self) -> None:
        """mimir_trigger_topic is derived from mimir_topic_prefix when not set."""
        from pv_ml_learner.config import PvLearnerConfig

        cfg = PvLearnerConfig.model_validate(_valid_config())
        assert cfg.mimir_trigger_topic == "mimir/input/trigger"

    def test_mimir_trigger_topic_custom_prefix(self) -> None:
        """mimir_trigger_topic derivation uses a custom prefix."""
        from pv_ml_learner.config import PvLearnerConfig

        raw = _valid_config()
        raw["mimir_topic_prefix"] = "mymimir"
        cfg = PvLearnerConfig.model_validate(raw)
        assert cfg.mimir_trigger_topic == "mymimir/input/trigger"


class TestHaDiscoveryConfig:
    def test_forecast_sensor_defaults_to_true(self) -> None:
        from pv_ml_learner.config import HaDiscoveryConfig

        cfg = HaDiscoveryConfig()
        assert cfg.forecast_sensor is True

    def test_forecast_sensor_true_accepted(self) -> None:
        from pv_ml_learner.config import HaDiscoveryConfig

        cfg = HaDiscoveryConfig(forecast_sensor=True)
        assert cfg.forecast_sensor is True

    def test_ha_discovery_rejects_unknown_fields(self) -> None:
        from pv_ml_learner.config import HaDiscoveryConfig

        with pytest.raises(ValidationError):
            HaDiscoveryConfig(bad_field="x")

    def test_forecast_sensor_in_full_config(self) -> None:
        from pv_ml_learner.config import PvLearnerConfig

        raw = _valid_config()
        raw["ha_discovery"]["forecast_sensor"] = True
        cfg = PvLearnerConfig.model_validate(raw)
        assert cfg.ha_discovery.forecast_sensor is True

