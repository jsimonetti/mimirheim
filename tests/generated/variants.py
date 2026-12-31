"""Changes a household into another one whose optimum is known relative to the first.

The relation checks solve both and compare them. A variant need not have a plan
that proves it valid, so when no variant of a pair has a schedule there is
nothing to compare.

The periodic full charge is switched off in every variant. How much of it is
enforced depends on what the rest of the household can do, so two optima with
it are not comparable.
"""

from __future__ import annotations

import random
from dataclasses import dataclass
from typing import Any

from mimirheim.config.schema import (
    BatteryConfig,
    HybridInverterConfig,
    MimirheimConfig,
    PvConfig,
    SocRatchetConfig,
)
from mimirheim.core.bundle import BatteryInputs, HybridInverterInputs, SolveBundle
from tests.generated.households import Household

NAME = "added"


@dataclass(frozen=True)
class Variant:
    """A changed household, ready to be solved."""

    config: MimirheimConfig
    bundle: SolveBundle


def plain(household: Household) -> Variant:
    """Return the household itself, without the periodic full charge."""
    batteries = {
        name: battery.model_copy(update={"soc_ratchet": SocRatchetConfig()})
        for name, battery in household.config.batteries.items()
    }
    return Variant(
        household.config.model_copy(update={"batteries": batteries}), household.bundle
    )


def with_battery(household: Household) -> tuple[Variant, float]:
    """Return the household with one more battery, and that battery's initial charge in kWh."""
    base = plain(household)
    settings, soc_kwh = _battery(household.seed)
    return _with_battery(base, _as_battery(settings), soc_kwh), soc_kwh


def with_separate_and_with_hybrid(household: Household) -> tuple[Variant, Variant]:
    """Return the household with a battery and panels, and with one hybrid inverter instead.

    The inverter converts without loss and the panels of both can be limited
    to any power, so both can do exactly the same. A wear cost then also means
    the same for both. With conversion losses neither the schedules nor the
    wear can be compared: the panels of a hybrid inverter charge its battery
    without a conversion, and its wear is counted before the inverter, while
    that of a battery is counted on the AC side. The batteries that the
    household already has are removed: they would share their direction with a
    battery, but not with a hybrid inverter.
    """
    base = plain(household)
    base = Variant(
        base.config.model_copy(update={"batteries": {}}),
        base.bundle.model_copy(update={"battery_inputs": {}}),
    )
    rng = random.Random(f"panels {household.seed}")
    settings, soc_kwh = _battery(household.seed)
    peak_kw = round(rng.uniform(1.0, 6.0), 1)
    sun = [round(rng.uniform(0.0, peak_kw), 2) for _ in base.bundle.horizon_prices]

    separate = _with_battery(base, _as_battery(settings), soc_kwh)
    panels = PvConfig.model_validate(
        {"max_power_kw": peak_kw, "capabilities": {"power_limit": True}}
    )
    separate = Variant(
        separate.config.model_copy(
            update={"pv_arrays": base.config.pv_arrays | {f"{NAME}_panels": panels}}
        ),
        separate.bundle.model_copy(
            update={
                "pv_forecasts": base.bundle.pv_forecasts | {f"{NAME}_panels": sun},
                "pv_forecast": [
                    a + b for a, b in zip(base.bundle.pv_forecast, sun, strict=True)
                ],
            }
        ),
    )

    hybrid = HybridInverterConfig.model_validate(
        settings | {"inverter_efficiency": 1.0, "max_pv_kw": peak_kw}
    )
    inputs = HybridInverterInputs(soc_kwh=soc_kwh, pv_forecast_kw=sun)
    combined = Variant(
        base.config.model_copy(
            update={"hybrid_inverters": base.config.hybrid_inverters | {NAME: hybrid}}
        ),
        base.bundle.model_copy(
            update={"hybrid_inverter_inputs": base.bundle.hybrid_inverter_inputs | {NAME: inputs}}
        ),
    )
    return separate, combined


def _battery(seed: int) -> tuple[dict[str, Any], float]:
    """Return a battery in the words of a hybrid inverter, and its initial charge."""
    rng = random.Random(f"battery {seed}")
    capacity = round(rng.uniform(2.0, 12.0), 1)
    minimum = rng.choice((0.0, 0.5))
    settings: dict[str, Any] = {
        "capacity_kwh": capacity,
        "min_soc_kwh": minimum,
        "max_charge_kw": round(rng.uniform(1.0, 5.0), 1),
        "max_discharge_kw": round(rng.uniform(1.0, 5.0), 1),
        "battery_charge_efficiency": round(rng.uniform(0.85, 1.0), 2),
        "battery_discharge_efficiency": round(rng.uniform(0.85, 1.0), 2),
    }
    if rng.random() < 0.3:
        settings |= {"min_charge_kw": 0.4, "min_discharge_kw": 0.3}
    if rng.random() < 0.3:
        settings |= {
            "reduce_charge_above_soc_kwh": round(capacity * 0.8, 2),
            "reduce_charge_min_kw": 0.5,
            "reduce_discharge_below_soc_kwh": round(minimum + capacity * 0.2, 2),
            "reduce_discharge_min_kw": 0.5,
        }
    soc_kwh = round(rng.uniform(minimum, capacity), 2)
    settings["wear_cost_eur_per_kwh"] = rng.choice((0.0, 0.02, 0.1))
    return settings, soc_kwh


def _as_battery(settings: dict[str, Any]) -> BatteryConfig:
    """Return the battery with these settings, which are those of a hybrid inverter."""
    own = dict(settings)
    for direction in ("charge", "discharge"):
        own[f"{direction}_segments"] = [
            {
                "power_max_kw": own.pop(f"max_{direction}_kw"),
                "efficiency": own.pop(f"battery_{direction}_efficiency"),
            }
        ]
    return BatteryConfig.model_validate(own)


def _with_battery(base: Variant, battery: BatteryConfig, soc_kwh: float) -> Variant:
    inputs = BatteryInputs(soc_kwh=soc_kwh)
    return Variant(
        base.config.model_copy(update={"batteries": base.config.batteries | {NAME: battery}}),
        base.bundle.model_copy(
            update={"battery_inputs": base.bundle.battery_inputs | {NAME: inputs}}
        ),
    )
