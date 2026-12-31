"""Runtime input and output models for a single mimirheim solve cycle.

This module defines two groups of Pydantic models:

Timestamped forecast step models (carried on MQTT, consumed by ReadinessState):
    PriceStep, PowerForecastStep

Input models (assembled each solve cycle from live MQTT values):
    BatteryInputs, EvInputs, DeferrableWindow, SolveBundle

Output models (produced by build_and_solve and published to MQTT):
    DeviceSetpoint, ScheduleStep, SolveResult

All models use ``extra="forbid"`` so that typos in field names and unexpected
payload fields are caught at the boundary rather than silently ignored.
The input models also have ``allow_inf_nan=False``, because the solver cannot use
``nan`` or an infinite value.

This module has no imports from ``mimirheim.io`` or ``mimirheim.config``. It is the shared
vocabulary between the IO layer (which populates the models) and the solver core
(which consumes them). Neither layer needs to know about the other.
"""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


class BatteryInputs(BaseModel):
    """Live battery state received from MQTT, validated at the system boundary.

    Attributes:
        soc_kwh: Current state of charge in kWh. Must be non-negative.
        last_full_utc: When the battery was last *measured* at or above the
            full-charge threshold of its ``soc_ratchet`` policy. None when it
            has never been seen full, or when no policy is configured. The
            value is observed rather than planned: it comes from a SOC reading
            that actually reached the threshold, never from a schedule that
            intended to. It survives restarts because it is republished to a
            retained topic and read back on startup.
    """

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    soc_kwh: float = Field(ge=0, description="State of charge in kWh.")
    last_full_utc: datetime | None = Field(
        default=None,
        description="UTC timestamp of the last measured full charge.",
    )
    care_since_utc: datetime | None = Field(
        default=None,
        description=(
            "UTC timestamp of the first SOC reading the full-charge policy saw "
            "for this battery. Used as the interval baseline until a full charge "
            "is observed, so a battery that never reaches the threshold on its "
            "own still gets its first balance charge scheduled."
        ),
    )


class EvInputs(BaseModel):
    """Live EV charger state received from MQTT, validated at the system boundary.

    Attributes:
        soc_kwh: Current vehicle state of charge in kWh. Must be non-negative.
        available: True if a vehicle is currently plugged in and ready to
            accept charge or discharge commands.
        target_soc_kwh: SOC the vehicle must reach by ``window_latest``, in kWh.
            When None, no minimum-SOC deadline constraint is applied.
        window_earliest: Earliest UTC datetime at which charging may begin.
            None if not relevant or not provided by the vehicle.
        window_latest: Latest UTC datetime by which the vehicle must reach
            ``target_soc_kwh``. None if not relevant or not provided.
    """

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    soc_kwh: float = Field(ge=0, description="State of charge in kWh.")
    available: bool
    target_soc_kwh: float | None = Field(
        default=None,
        ge=0,
        description="Required SOC at end of charging window, in kWh. None = no deadline constraint.",
    )
    window_earliest: datetime | None = None
    window_latest: datetime | None = None


class PriceStep(BaseModel):
    """A single timestamped electricity price entry from one of the MQTT price topics.

    Price data arrives from day-ahead markets at arbitrary resolution (typically
    hourly from Nordpool), and possibly from more than one topic (see
    ``config.inputs.prices``). ``ReadinessState`` stores a list of these per
    topic and merges them onto the 15-minute solver grid using
    ``core.forecast.merge_price_sources``: within each source, the price
    quoted for a given timestamp applies (as a step function) until that
    source's next known timestamp; across sources, the step with the highest
    confidence wins.

    Attributes:
        ts: UTC datetime when this price period begins.
        import_eur_per_kwh: Cost of importing 1 kWh from the grid in EUR.
            May be negative during periods of excess generation when the market
            pays consumers to absorb power (common in day-ahead markets during
            high renewable output).
        export_eur_per_kwh: Revenue for exporting 1 kWh to the grid in EUR.
            May be negative in markets that charge for export.
        confidence: Forecast confidence in [0, 1]. For confirmed day-ahead
            prices this is 1.0; for predicted prices it is lower. It only
            decides which source supplies the price of a step.
            Defaults to 1.0 when not supplied by the data source.
    """

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    ts: datetime
    import_eur_per_kwh: float = Field(description="Import price in EUR/kWh. May be negative.")
    export_eur_per_kwh: float = Field(description="Export price in EUR/kWh. May be negative.")
    confidence: float = Field(ge=0.0, le=1.0, default=1.0, description="Forecast confidence [0, 1].")


class PowerForecastStep(BaseModel):
    """A single timestamped power forecast entry for PV or static load.

    PV generation and household base-load forecasts arrive from external APIs
    at arbitrary resolution (typically hourly). ``ReadinessState`` stores a list
    of these and resamples them to the 15-minute solver grid with a
    hold-previous step function: ``kw`` is the average power over the interval
    beginning at ``ts``, so every 15-minute slot inside that interval takes the
    same value. Interpolating between adjacent points would blend two hourly
    averages and invent a ramp the data does not describe. See
    ``core.forecast.resample_power``.

    Attributes:
        ts: UTC datetime of this forecast point.
        kw: Forecast power in kW. Must be non-negative (generation for PV,
            consumption for base load — both are strictly positive quantities).
        confidence: Forecast confidence in [0, 1]. Defaults to 1.0 when
            not supplied by the data source.
    """

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    ts: datetime
    kw: float = Field(ge=0, description="Forecast power in kW.")
    confidence: float = Field(ge=0.0, le=1.0, default=1.0, description="Forecast confidence [0, 1].")


class HybridInverterInputs(BaseModel):
    """Live state for a DC-coupled hybrid inverter, received from MQTT.

    Combines the battery state-of-charge reading with the per-step PV DC power
    forecast for the inverter's MPPT input. Both values are required before the
    solver can build a complete sub-model for the hybrid inverter.

    Attributes:
        soc_kwh: Current battery state of charge in kWh. Must be non-negative.
        pv_forecast_kw: PV DC power forecast in kW for each time step in the
            current horizon. ``SolveBundle`` rejects one that is shorter than the
            horizon. Values beyond the horizon are not used.
    """

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    soc_kwh: float = Field(ge=0, description="Battery state of charge in kWh.")
    pv_forecast_kw: list[float] = Field(
        min_length=1,
        description="PV DC power forecast in kW per step for this inverter.",
    )

    def panel_ac_power_kw(self, max_pv_kw: float, inverter_efficiency: float) -> list[float]:
        """Return the AC power per step that the panels deliver while the battery rests.

        The naive baseline and the idle schedule both use this, because they
        must agree: idling is chosen because it should cost about what the
        baseline does.

        Args:
            max_pv_kw: Peak power of the panels in kW, from the configuration.
            inverter_efficiency: Fraction of DC power that reaches the AC side.

        Returns:
            Power in kW per step: the forecast clipped to ``[0, max_pv_kw]``,
            after the conversion loss of the inverter. Never negative.
        """
        return [min(max(0.0, kw), max_pv_kw) * inverter_efficiency for kw in self.pv_forecast_kw]


class SpaceHeatingInputs(BaseModel):
    """Live space heating demand received from MQTT, validated at the system boundary.

    Attributes:
        heat_needed_kwh: Total thermal energy in kWh that the heat pump must
            produce this horizon. Computed externally (e.g. from degree-days)
            and published to MQTT by the home automation system. Zero means no
            heating is currently needed, and the device stays off at any price.
            Ignored when building_thermal is configured on the device; the
            comfort envelope takes over then.
        current_indoor_temp_c: Current mean indoor temperature in degrees
            Celsius. Required when the device has building_thermal configured.
            Provides the initial condition for the BTM dynamics equation at
            t=0 of each solve cycle.
        outdoor_temp_forecast_c: Per-step outdoor temperature forecast in
            degrees Celsius, one value per 15-minute step. Must cover at least
            as many steps as the solve horizon. Required when the device has
            building_thermal configured.
    """

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    heat_needed_kwh: float = Field(
        ge=0.0,
        description="Total thermal energy in kWh to produce this horizon.",
    )
    current_indoor_temp_c: float | None = Field(
        default=None,
        description="Current indoor temperature in °C. Required for BTM.",
    )
    outdoor_temp_forecast_c: list[float] | None = Field(
        default=None,
        description="Per-step outdoor temperature forecast in °C. Required for BTM.",
    )


class CombiHeatPumpInputs(BaseModel):
    """Live combined DHW and space heating heat pump state from MQTT.

    Attributes:
        current_temp_c: Current DHW water temperature in degrees Celsius, as
            read from the tank sensor. Used as the initial temperature for the
            first step's temperature-dynamics constraint.
        heat_needed_kwh: Total space heating thermal energy in kWh required
            this horizon. Computed externally from degree-days data. Zero means
            no space heating is needed: the HP does not heat the house at any
            price, and may still run in DHW mode.
            Ignored when building_thermal is configured on the device.
        current_indoor_temp_c: Current mean indoor temperature in degrees
            Celsius. Required when the device has building_thermal configured.
            Provides the initial condition for the BTM dynamics equation at
            t=0 of each solve cycle.
        outdoor_temp_forecast_c: Per-step outdoor temperature forecast in
            degrees Celsius, one value per 15-minute step. Must cover at least
            as many steps as the solve horizon. Required when the device has
            building_thermal configured.
    """

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    current_temp_c: float = Field(
        description="Current DHW water temperature in °C."
    )
    heat_needed_kwh: float = Field(
        ge=0.0,
        description="Total space heating thermal energy required this horizon in kWh.",
    )
    current_indoor_temp_c: float | None = Field(
        default=None,
        description="Current indoor temperature in °C. Required for BTM.",
    )
    outdoor_temp_forecast_c: list[float] | None = Field(
        default=None,
        description="Per-step outdoor temperature forecast in °C. Required for BTM.",
    )


class ThermalBoilerInputs(BaseModel):
    """Live thermal boiler state received from MQTT, validated at the system boundary.

    Attributes:
        current_temp_c: Current water temperature in degrees Celsius, as read
            from the tank sensor. The solver uses this as the initial temperature
            for the first step's temperature-dynamics constraint.
    """

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    current_temp_c: float = Field(
        description="Current water temperature in °C, as read from sensor."
    )


class DeferrableWindow(BaseModel):
    """Time window within which a deferrable load must run.

    Attributes:
        earliest: The earliest UTC datetime at which the load may begin.
        latest: The latest UTC datetime by which the load must have started
            (or completed, depending on device config).
    """

    model_config = ConfigDict(extra="forbid")

    earliest: datetime
    latest: datetime


class SolveBundle(BaseModel):
    """Complete snapshot of all runtime inputs for one mimirheim solve cycle.

    Assembled by ``ReadinessState.snapshot()`` from the latest retained MQTT
    values immediately before each solve. The forecast arrays are already
    resampled to the 15-minute solver grid and clipped to the available horizon
    at assembly time. Passed as a single validated argument to
    ``build_and_solve()``, which is a pure function with no I/O.

    Every list in this model and in the models inside it has one value per step.
    The solve loop relies on this when it cuts a bundle to the longest horizon,
    so another kind of collection must not be a list.

    ``model_dump()`` of this object is the canonical format for debug dump
    input files and golden file input files. See ``debug_dump`` in
    ``mimirheim/core/model_builder.py`` and ``tests/golden.py``.

    Attributes:
        strategy: Active optimisation strategy name. Populated from the
            ``mimir/input/strategy`` MQTT topic. Defaults to ``"minimize_cost"``
            when that topic has not been received.
        solve_time_utc: Start of the 15-minute slot in which this solve
            occurred. Always floored to the slot boundary (e.g. a trigger at
            19:34 UTC yields 19:30 UTC). Used as the origin for all
            step-to-datetime conversions: EV and deferrable load window
            mapping, schedule step timestamps, and chart publisher alignment.
        triggered_at_utc: Wall-clock UTC time when the trigger message was
            received and ``snapshot()`` was called. Unlike ``solve_time_utc``
            this is not floored; it is the actual moment the solve was
            initiated. Used for dump file naming and human-visible labels (so
            two solves that fall in the same 15-minute slot can be
            distinguished). May be ``None`` when a bundle is constructed
            outside the normal IO loop (tests, benchmarks).
        horizon_prices: Import price in EUR/kWh for each fifteen-minute step
            in the horizon. Length is dynamic (at least 1) — exactly the number
            of steps available from aligned data coverage across all forecasts.
        horizon_export_prices: Export price (feed-in tariff) in EUR/kWh for
            each step. May be zero or negative in markets with export charges.
        horizon_confidence: Confidence in [0, 1] per step of the price source
            that supplied the price. The solver does not use it: a price counts
            as published. The reporter reads it from the dump, to mark
            predicted prices.
        pv_forecast: PV generation forecast in kW per step. Positive = power
            flowing from the PV array into the home. Sum of all configured
            PV arrays, resampled to the 15-minute grid with a hold-previous
            step function.
        pv_forecasts: Per-array PV forecast in kW per step, keyed by
            pv_arrays device name. Both the power balance and the naive-cost
            baseline are built from these, each array clipped to its own
            ceiling first. The summed pv_forecast is retained for
            backward-compatible dump files and is the baseline's fallback when
            no PV array is configured.
        base_load_forecast: Forecast of non-controllable (static) household
            load in kW per step. Sum of all configured static loads, resampled
            the same way.
        static_load_forecasts: Per-load forecast in kW per step, keyed by
            static_loads device name. The power balance gives each load its
            own series. The summed base_load_forecast is retained for the
            reporter and backward-compatible dump files, and is the
            baseline's fallback when no static load is configured.
        battery_inputs: Keyed by battery device name (matching config). Empty
            if no batteries are configured or their MQTT state is stale.
        ev_inputs: Keyed by EV device name. Empty if no EV is plugged in.
        deferrable_windows: Keyed by deferrable load device name. Empty if
            no deferrable loads have active scheduling windows.
    """

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    strategy: str = Field(
        default="minimize_cost",
        description="Active optimisation strategy.",
    )
    solve_time_utc: datetime = Field(
        description="15-minute slot boundary at which this solve cycle started (floor of trigger time).",
    )
    triggered_at_utc: datetime | None = Field(
        default=None,
        description="Wall-clock time when the trigger was received. Not floored. Used for dump naming and display labels.",
    )
    horizon_prices: list[float] = Field(
        min_length=1,
        description="Import price in EUR/kWh per 15-minute step.",
    )
    horizon_export_prices: list[float] = Field(
        min_length=1,
        description="Export price in EUR/kWh per 15-minute step.",
    )
    horizon_confidence: list[float] = Field(
        min_length=1,
        description="Forecast confidence in [0, 1] per step.",
    )
    pv_forecast: list[float] = Field(
        min_length=1,
        description="PV generation forecast in kW per step (sum of all arrays).",
    )
    pv_forecasts: dict[str, list[float]] = Field(
        default_factory=dict,
        description=(
            "Per-array PV forecast in kW per step, keyed by pv_arrays device "
            "name. Required whenever more than one array is configured; with "
            "a single array it may be omitted, in which case pv_forecast is "
            "used for that array. Kept alongside the summed pv_forecast so "
            "older dump files stay loadable."
        ),
    )
    base_load_forecast: list[float] = Field(
        min_length=1,
        description="Static household load forecast in kW per step.",
    )
    static_load_forecasts: dict[str, list[float]] = Field(
        default_factory=dict,
        description=(
            "Per-load static forecast in kW per step, keyed by static_loads "
            "device name. Required whenever more than one static load is "
            "configured; with a single load it may be omitted, in which case "
            "base_load_forecast is used for that load. Kept alongside the "
            "summed base_load_forecast so older dump files stay loadable."
        ),
    )
    battery_inputs: dict[str, BatteryInputs] = Field(
        default_factory=dict,
        description="Live battery state keyed by device name.",
    )
    ev_inputs: dict[str, EvInputs] = Field(
        default_factory=dict,
        description="Live EV state keyed by device name.",
    )
    hybrid_inverter_inputs: dict[str, HybridInverterInputs] = Field(
        default_factory=dict,
        description="Live hybrid inverter state keyed by device name.",
    )
    thermal_boiler_inputs: dict[str, ThermalBoilerInputs] = Field(
        default_factory=dict,
        description="Live thermal boiler state keyed by device name.",
    )
    space_heating_inputs: dict[str, SpaceHeatingInputs] = Field(
        default_factory=dict,
        description="Live space heating demand keyed by device name.",
    )
    combi_hp_inputs: dict[str, CombiHeatPumpInputs] = Field(
        default_factory=dict,
        description="Live combined heat pump state keyed by device name.",
    )
    deferrable_windows: dict[str, DeferrableWindow] = Field(
        default_factory=dict,
        description="Active scheduling windows keyed by device name.",
    )
    deferrable_start_times: dict[str, datetime] = Field(
        default_factory=dict,
        description=(
            "Actual start datetimes for deferrable loads that are currently running, "
            "keyed by device name. Published to topic_committed_start_time by the external "
            "automation when the load physically begins."
        ),
    )

    @model_validator(mode="after")
    def _series_cover_the_horizon(self) -> "SolveBundle":
        """Reject bundles whose series do not have one value per step.

        The horizon is the length of ``horizon_prices``. A shorter series would
        fail in the middle of the solve, and longer ones mean that the prices
        are cut short, which would give a shorter plan without a warning.

        The forecast of a hybrid inverter may be longer. The solve reads only
        the steps that it needs, and recorded inputs have such a forecast. A
        device checks its outdoor temperatures itself, because they arrive on a
        topic of their own that may cover more or fewer steps.
        """
        steps = len(self.horizon_prices)
        for field in (
            "horizon_export_prices", "horizon_confidence", "pv_forecast", "base_load_forecast"
        ):  # fmt: skip
            found = len(getattr(self, field))
            if found != steps:
                raise ValueError(f"{field} has {found} steps but horizon_prices has {steps}.")
        for name, inputs in self.hybrid_inverter_inputs.items():
            found = len(inputs.pv_forecast_kw)
            if found < steps:
                raise ValueError(
                    f"The pv_forecast_kw of hybrid inverter {name!r} has {found} steps but "
                    f"horizon_prices has {steps}."
                )
        return self

    @model_validator(mode="after")
    def _pv_forecasts_consistent(self) -> "SolveBundle":
        """Reject bundles whose per-array series disagree with the summed series.

        The power balance and the naive-cost baseline are both built from
        ``pv_forecasts``, while dump files and consumers such as the reporter
        read the summed ``pv_forecast``. If the two diverge, the schedule and
        the picture drawn of it describe different days. The tolerance
        of 0.005 kW per step allows for per-array values that were rounded
        to 3 decimals independently of the rounded sum (dump files).
        """
        if not self.pv_forecasts:
            return self
        n = len(self.pv_forecast)
        for name, series in self.pv_forecasts.items():
            if len(series) != n:
                raise ValueError(
                    f"pv_forecasts[{name!r}] has {len(series)} steps but "
                    f"pv_forecast has {n}."
                )
        for t in range(n):
            total = sum(series[t] for series in self.pv_forecasts.values())
            if abs(total - self.pv_forecast[t]) > 0.005:
                raise ValueError(
                    f"pv_forecasts sum to {total:.4f} kW at step {t} but "
                    f"pv_forecast says {self.pv_forecast[t]:.4f} kW. The "
                    "summed series must equal the per-array series."
                )
        return self

    @model_validator(mode="after")
    def _static_load_forecasts_consistent(self) -> "SolveBundle":
        """Reject bundles whose per-load series disagree with the summed series.

        The power balance and the naive-cost baseline use the static loads,
        while the reporter reads the summed ``base_load_forecast``. The baseline
        reads that sum only when no static load is configured. The same 0.005 kW tolerance as for
        ``pv_forecasts`` allows for values rounded independently in dumps.
        """
        if not self.static_load_forecasts:
            return self
        n = len(self.base_load_forecast)
        for name, series in self.static_load_forecasts.items():
            if len(series) != n:
                raise ValueError(
                    f"static_load_forecasts[{name!r}] has {len(series)} steps but "
                    f"base_load_forecast has {n}."
                )
        for t in range(n):
            total = sum(series[t] for series in self.static_load_forecasts.values())
            if abs(total - self.base_load_forecast[t]) > 0.005:
                raise ValueError(
                    f"static_load_forecasts sum to {total:.4f} kW at step {t} but "
                    f"base_load_forecast says {self.base_load_forecast[t]:.4f} kW. "
                    "The summed series must equal the per-load series."
                )
        return self


# Every device type, by the name that its setpoints carry in published payloads.
# ``mimirheim/devices/registry.py`` has the class for each.
DeviceType = Literal[
    "battery",
    "pv",
    "ev_charger",
    "deferrable_load",
    "static_load",
    "hybrid_inverter",
    "thermal_boiler",
    "space_heating_hp",
    "combi_heat_pump",
]


# What a combined heat pump does in a step: heat the hot water tank, heat the
# house, or nothing.
HeatPumpMode = Literal["dhw", "sh", "off"]


class DeviceSetpoint(BaseModel):
    """A single device's power setpoint for one time step.

    Attributes:
        kw: Net power in kW. Positive means the device is producing power
            (e.g. V2H discharge, PV generation). Negative means the device is
            consuming power (e.g. battery charging, EV charging).
        type: The type of the device. Used by the MQTT publisher to route the
            setpoint to the correct output topic.
        power_limit_kw: For PV devices only. The production limit setpoint in
            kW that mimirheim instructs the inverter to apply. None for all
            non-PV devices and for PV devices whose inverter does not support
            power limiting (``capabilities.power_limit`` is False).
        zero_exchange_active: For battery, EV, and PV devices with closed-loop
            capability. True when mimirheim asserts the device's closed-loop
            zero-exchange or zero-export register for this step. False when the
            register is explicitly de-asserted. None when the device class has
            no closed-loop capability configured.

            For PV devices, this maps to the ``zero_export_mode`` output topic.
            For battery and EV devices, it maps to the ``exchange_mode`` output
            topic.
        on_off_active: For PV devices with ``capabilities.on_off`` enabled.
            True when the solver has decided the array should produce power at
            this step. False when the array should be switched off. None when
            the device has no on/off capability configured.

            Maps to the ``outputs.on_off_mode`` topic: ``"true"`` when on,
            ``"false"`` when off.
        loadbalance_active: For EV chargers with ``capabilities.loadbalance``
            enabled. True when the load-balance mode is asserted for this step.
            False when the mode is explicitly de-asserted. None when the device
            has no load-balance capability configured.
        pv_is_curtailed: For PV devices with any controllable capability
            (staged, ``capabilities.power_limit``, or ``capabilities.on_off``).
            True when mimirheim is actively limiting PV output below the
            available forecast at this step. False when the inverter is free
            to produce as much as the sun provides. None for fixed-mode PV
            arrays (no capability configured) and for all non-PV devices.

            This is a mode-agnostic signal: its meaning is consistent across
            all three controllable modes. In staged mode, True means the
            chosen stage register value is below the forecast. In
            ``power_limit`` mode, True means the solver chose a value
            strictly below the forecast. In ``on_off`` mode, True means the
            array has been switched off.

            Maps to the ``outputs.is_curtailed`` MQTT topic.
        soc_kwh: Terminal state of charge in kWh at the end of this time step.
            Populated for storage devices (batteries, EV chargers, hybrid
            inverters) only. None for all other device types, and for an EV
            charger without a car, whose charge is unknown.
        mode: For combined heat pumps only. ``dhw`` when the unit heats the hot
            water tank in this step, ``sh`` when it heats the house and ``off``
            when it does not run. None for all other device types, and in a
            schedule from before this field existed. A None is left out when
            the setpoint is written, so other devices have no ``mode`` at all.
    """

    model_config = ConfigDict(extra="forbid")

    kw: float
    type: DeviceType
    power_limit_kw: float | None = None
    zero_exchange_active: bool | None = None
    on_off_active: bool | None = None
    loadbalance_active: bool | None = None
    pv_is_curtailed: bool | None = None
    soc_kwh: float | None = None
    mode: HeatPumpMode | None = Field(default=None, exclude_if=lambda mode: mode is None)


class ScheduleStep(BaseModel):
    """The complete power dispatch for a single 15-minute time step.

    Attributes:
        t: Zero-based time step index within the horizon. The horizon length is
            variable, set per solve by the available forecast coverage, so the
            highest index differs between cycles. Use ``SolveResult.solve_time_utc``
            plus ``t * 15 minutes`` to turn an index into a wall-clock time.
        grid_import_kw: Power imported from the grid in kW. Non-negative.
        grid_export_kw: Power exported to the grid in kW. Non-negative.
        devices: Per-device setpoints for this step, keyed by device name.
            Storage devices (batteries, EV chargers, hybrid inverters) have
            their ``soc_kwh`` field populated; all other device types have
            ``soc_kwh=None``, and so has an EV charger without a car.
    """

    model_config = ConfigDict(extra="forbid")

    t: int
    grid_import_kw: float
    grid_export_kw: float
    devices: dict[str, DeviceSetpoint]


class BatteryCareStatus(BaseModel):
    """Where one battery's full-charge policy stands after a solve.

    Published retained, and read back by mimirheim on startup: this payload is
    both the observability requirement and the persistence mechanism. A floor
    that moves invisibly is precisely the failure mode the policy exists to
    replace, and a timestamp that does not survive a restart means the policy
    resets on every deploy and the cells never balance.

    Attributes:
        last_full_utc: When the battery was last measured at or above the
            threshold. None when it has never been observed full.
        care_since_utc: When the policy first saw a reading for this battery.
            It is the interval baseline until a full charge is observed, so a
            battery that never reaches the threshold unaided is still brought
            up eventually rather than left dormant.
        floor_kwh: The dynamic floor the ratchet contributed to this solve, in
            kWh. Zero when the policy is satisfied or disabled. This is the
            ratchet's own contribution, not the enforced floor, which is the
            higher of this and ``min_soc_kwh``.
        hours_since_full: Hours between the last measured full charge and this
            solve. None when never observed full.
        full_target_kwh: The SOC the solver was asked to reach by the deadline,
            or None when no full charge was due inside the horizon.
        deadline_step: Horizon step the policy asked for the target by, or
            None. The step actually constrained is ``enforced_step``, which is
            at or after this one.
        enforced_target_kwh: The SOC actually required of the model, in kWh,
            and the field to watch. Equal to ``full_target_kwh`` in the normal
            case. A lower value is a floor the solve was held to when no
            trajectory reaching the full target was found — usually because the
            load, the import limit or the charge power is outrunning the
            policy, though it can also be a trajectory the probe simply did not
            find (see ``model_builder._probe_care_targets``). 0 means that the
            probe finished and found no charge at all for this battery, for
            example when it is empty and nothing can charge it; it requires
            nothing of the solve. None means
            nothing was imposed at all: either no target was due, in which case
            ``full_target_kwh`` is None too, or one was due and the probe could
            not settle it within its budget, in which case ``full_target_kwh``
            is set. The two are distinguished by that pairing.
        enforced_step: The horizon step ``enforced_target_kwh`` was pinned to.
            At or after ``deadline_step``; later when the battery could not be
            full by the deadline itself. None whenever
            ``enforced_target_kwh`` is None.
        hold_steps: The configured hold, ``hold_hours`` rounded up to whole
            steps. A property of the policy, not of this cycle's demand: it is
            reported whenever the policy is enabled, whether or not a target
            is pending, and it does not change when one is satisfied. 0 for a
            touch.
        enforced_hold_steps: How many whole intervals the solve was actually
            held at ``enforced_target_kwh``. The last constrained boundary is
            ``enforced_step + enforced_hold_steps`` when the charge arrives on
            ``enforced_step``, and one less when the battery was already at
            the target as the horizon began, because the measured starting SOC
            then counts as the first boundary -- except that a touch always
            pins ``enforced_step`` itself, whichever case applies. Equal to
            ``hold_steps`` in the normal case, 0 for a touch. Lower when the run was clipped by the end of the horizon,
            in which case the next rolling solve continues it, or when the
            probe found the model could not sustain the top for that long --
            a load with no grid to serve it, typically. Read it the way
            ``enforced_target_kwh`` is read: what was proven and imposed, not
            a ceiling on the hardware. None whenever ``enforced_target_kwh``
            is None.
    """

    model_config = ConfigDict(extra="forbid")

    last_full_utc: datetime | None = Field(
        default=None, description="UTC timestamp of the last measured full charge."
    )
    care_since_utc: datetime | None = Field(
        default=None,
        description="UTC timestamp of the first SOC reading the policy saw.",
    )
    floor_kwh: float = Field(ge=0.0, description="Dynamic ratchet floor in kWh.")
    hours_since_full: float | None = Field(
        default=None, description="Hours since the last measured full charge."
    )
    full_target_kwh: float | None = Field(
        default=None, description="SOC required at the deadline step, in kWh."
    )
    deadline_step: int | None = Field(
        default=None, description="Horizon step the policy asked for the full-charge target by."
    )
    enforced_target_kwh: float | None = Field(
        default=None,
        ge=0.0,
        description=(
            "SOC in kWh the solve was actually required to reach. 0 when the solver "
            "finished and found no way to charge the battery."
        ),
    )
    enforced_step: int | None = Field(
        default=None,
        ge=0,
        description="Horizon step the enforced full-charge target was pinned to.",
    )
    hold_steps: int = Field(
        default=0,
        ge=0,
        description="Configured hold at the target, in whole steps.",
    )
    enforced_hold_steps: int | None = Field(
        default=None,
        ge=0,
        description="Intervals after enforced_step the solve was actually held at the target.",
    )


class SolveResult(BaseModel):
    """Complete output of one mimirheim solve cycle.

    Returned by ``build_and_solve()`` and consumed by both the MQTT publisher
    and the golden file test infrastructure.

    ``model_dump()`` of this object is the payload of the
    ``mimir/strategy/schedule`` MQTT topic. The golden files of the scenario
    tests record its outcome (see ``tests/golden.py``).

    Attributes:
        strategy: The strategy that was active during this solve.
        strategy_degraded: True when the requested strategy could not be
            carried out in full and a weaker one produced this schedule. Set by
            ``minimize_consumption`` in three cases: the first phase finds no
            solution, so no volume is locked and the second phase solves for
            cost alone; the first phase stops at the time limit, so the locked
            volume is achievable but not proven to be the minimum; or the
            second phase finds no solution, so this is the plan of the first
            phase, which ignores prices. ``strategy`` still names what was
            asked for, so this flag is the only thing saying that the schedule
            is not all that this name promises.
        solve_time_utc: The 15-minute slot boundary that step 0 of ``schedule``
            refers to, copied from ``SolveBundle.solve_time_utc``. This is the
            single time origin for the whole result: every consumer that needs
            to turn a step index into a wall-clock time must use it rather than
            reading the clock, otherwise a result published or re-published
            later is silently attributed to the wrong quarter hour. ``None``
            only for results constructed outside ``build_and_solve`` (tests and
            golden files predating this field).
        objective_value: The objective function value returned by the solver.
            The sign convention follows the solver: lower is better for
            minimisation strategies.
        solve_status: One of ``"optimal"`` (provably optimal), ``"feasible"``
            (time-limited incumbent found but not proven optimal), or
            ``"infeasible"`` (no feasible solution exists). When infeasible,
            ``schedule`` is empty and the previous retained schedule is used.
        naive_cost_eur: Estimated cost in EUR of the naive baseline over the
            horizon: the same service as the plan, without any optimisation.
            No storage dispatch; a plugged-in charge-only EV takes the cell
            energy the plan gives it at full power from the first step, or
            from ``window_earliest`` if that is later, capped by any charge
            derating at each step's start-of-step SOC; a deferrable load the
            solver scheduled runs from the start of its window, and a running
            or committed one as planned. Heat pumps and boilers use the
            electricity the plan gives them at full power from the first
            step, with power stages at the top stage. The grid
            covers base load plus those loads minus PV (the arrays and any
            hybrid inverter's own panels) at the import price, and a surplus
            is exported at the export price. Zero for infeasible solves.
            When ``dispatch_suppressed`` is True, all three costs are still
            those of the plan that was not carried out.
        optimised_cost_eur: Raw grid cash flow in EUR of the solved schedule:
            import cost minus export revenue, with no adjustment for stored
            energy. Computed as
            ``sum(grid_import[t] * import_price[t] * dt - grid_export[t] * export_price[t] * dt)``.
            Zero for infeasible solves.
        soc_credit_eur: Estimated future value in EUR of the net change in
            stored energy across all batteries, hybrid inverters and plugged-in
            V2H-capable EVs over the horizon. A charge-only EV (no discharge
            segments) is consumption, not storage, and contributes nothing.
            Nor does heat in a tank: the baseline buys the same electricity
            for it.
            Positive when the horizon ends with more energy stored than it
            started with. Uses the published prices.
            Computed as
            ``avg_import_price × soc_delta_cell_kwh × avg_discharge_eff``
            per device, summed across all storage devices. Subtract from
            ``optimised_cost_eur`` to compare fairly against ``naive_cost_eur``:
            ``effective_cost = optimised_cost_eur - soc_credit_eur``.
            Zero for infeasible solves.
        idle_cost_eur: Grid cost in EUR of the idle schedule, with storage at
            rest, computed like ``optimised_cost_eur``. The plan gains
            ``idle_cost_eur - optimised_cost_eur + soc_credit_eur`` over it, and
            that is what ``min_dispatch_gain_eur`` is compared with. None when
            idling was not an option, so that there was nothing to compare: see
            ``mimirheim.core.post_process.apply_gain_threshold``, which sets it.
        schedule: Ordered list of ScheduleStep objects, one per time step in
            the horizon. Empty if the solve was infeasible.
        deferrable_recommended_starts: Solver-chosen start datetimes for
            deferrable loads that were in binary scheduling state during this
            solve. Keyed by device name. The value is the UTC datetime of the
            first step where the schedule assigns nonzero power to the load.
            Only present for loads that were actively optimised; absent for
            loads in running, committed, or unscheduled state.
    """

    model_config = ConfigDict(extra="forbid")

    strategy: str
    strategy_degraded: bool = Field(
        default=False,
        description=(
            "True when the requested strategy could not be carried out and a "
            "weaker one produced this schedule."
        ),
    )
    solve_time_utc: datetime | None = Field(
        default=None,
        description=(
            "The 15-minute slot boundary that schedule step 0 refers to. Copied "
            "from SolveBundle.solve_time_utc. The single time origin for the "
            "whole result; consumers must not substitute the current clock."
        ),
    )
    objective_value: float
    solve_status: str
    dispatch_suppressed: bool = Field(
        default=False,
        description=(
            "True when the gain of the optimised schedule was below "
            "config.objectives.min_dispatch_gain_eur and mimirheim published an idle "
            "schedule instead of the optimised one. The costs are still those of the "
            "optimised one."
        ),
    )
    naive_cost_eur: float = Field(
        default=0.0,
        description=(
            "Estimated cost in EUR of the naive baseline: no storage dispatch, a "
            "charge-only EV charged at full (derated) power from the first step or from its "
            "window_earliest, a scheduled deferrable load started at the start of its window, "
            "and heat pumps and boilers using the electricity of the plan at full power from "
            "the first step. Base load plus those loads minus PV, imported or exported at each "
            "step's price. An idle schedule (dispatch_suppressed) keeps the costs of the plan "
            "that it replaced."
        ),
    )
    optimised_cost_eur: float = Field(
        default=0.0,
        description=(
            "Raw grid cash flow in EUR of the solved schedule: import cost minus export "
            "revenue. sum(grid_import[t] * import_price[t] * dt - grid_export[t] * "
            "export_price[t] * dt). No SOC adjustment applied."
        ),
    )
    soc_credit_eur: float = Field(
        default=0.0,
        description=(
            "Estimated future value in EUR of the net change in stored energy over the "
            "horizon. avg_import_price * soc_delta_cell_kwh * avg_discharge_eff per device. "
            "Subtract from optimised_cost_eur for a fair comparison against naive_cost_eur."
        ),
    )
    idle_cost_eur: float | None = Field(
        default=None,
        description=(
            "Grid cost in EUR of the idle schedule, with storage at rest. The gain that is "
            "compared with config.objectives.min_dispatch_gain_eur is idle_cost_eur - "
            "optimised_cost_eur + soc_credit_eur. Null when idling was not an option: without "
            "a threshold, with minimize_consumption, when work must happen, or when the idle "
            "schedule would exceed a grid limit."
        ),
    )
    schedule: list[ScheduleStep]
    deferrable_recommended_starts: dict[str, datetime] = Field(
        default_factory=dict,
        description=(
            "Solver-chosen start datetimes for deferrable loads in binary scheduling "
            "state, keyed by device name. The datetime is the first step in the schedule "
            "where the load has a nonzero power setpoint."
        ),
    )
    battery_care: dict[str, BatteryCareStatus] = Field(
        default_factory=dict,
        description=(
            "Full-charge policy status per battery, for batteries with soc_ratchet "
            "enabled. Empty when no battery configures the policy."
        ),
    )
