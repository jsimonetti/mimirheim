"""PV device — fixed forecast or solver-controlled generation.

An array is in exactly one of four control modes, chosen by config. The modes
describe genuinely different hardware and the schema rejects any combination of
them (see ``PvCapabilitiesConfig._validate_mutually_exclusive_modes`` and
``PvConfig._validate_production_stages``), so ``add_constraints`` dispatches on
them with a single if/elif chain.

**Fixed** (no capability enabled, no stages). mimirheim does not control the
array. The per-step forecast enters the power balance as a constant and
dispatchable devices schedule around it.

**Continuous** (``capabilities.power_limit``). Models an inverter that accepts a
power limit setpoint, such as an SMA, Kostal or Fronius. mimirheim adds a
continuous variable ``pv_kw[t]`` bounded by the forecast, so the solver can
curtail to any level when exporting would be costly. Sending zero is how such an
inverter is switched off; there is no separate on/off register.

**Binary** (``capabilities.on_off``). Models an inverter or relay with no
setpoint register at all, which can only run or not run. mimirheim adds a binary
``pv_curtailed[t]``: 0 means the array is running and produces the full
forecast, 1 means it is switched off. Curtailment carries a negligible objective
penalty (1e-6 EUR per step) so the solver defaults to running when indifferent.

**Staged** (``production_stages``). Models an inverter that accepts a fixed
enumeration of output levels including zero, such as an Enphase IQ Combiner.
mimirheim adds one binary ``stage_active[t, s]`` per step per stage, constrains
exactly one to be active, and uses the precomputed
``min(forecast[t], stage_kw[s])`` as the effective output.

``PvInputs`` is defined here because it is a direct input to this device's
``add_constraints`` method. It is not a runtime MQTT model with staleness checks
— the forecast list arrives as a single decoded payload each solve cycle.

This module does not import from ``mimirheim.io``. It does not import ``python-mip``.
"""

from collections.abc import Collection
from typing import Any, ClassVar

from pydantic import BaseModel, ConfigDict, Field

from mimirheim.config.schema import PvConfig
from mimirheim.core.bundle import DeviceSetpoint, DeviceType, SolveBundle, SolveResult
from mimirheim.core.context import ModelContext
from mimirheim.devices.contract import HouseholdTotal, StoredEnergy
from mimirheim.devices.inputs import require_forecasts


def clip_forecast(forecast_kw: list[float], max_power_kw: float) -> list[float]:
    """Clip a PV forecast into the range the array can physically produce.

    Args:
        forecast_kw: Per-step forecast power in kW, as published by whichever
            tool produced it.
        max_power_kw: The array's peak output in kW, from its configuration.

    Returns:
        A new list with every value constrained to ``[0, max_power_kw]``.
        Negative values come from sensor noise or calibration drift and must
        not pull the power balance negative. Values above the peak describe
        production the hardware cannot deliver.
    """
    return [min(max(0.0, kw), max_power_kw) for kw in forecast_kw]


class PvInputs(BaseModel):
    """Runtime PV forecast delivered to the device each solve cycle.

    Attributes:
        forecast_kw: Per-step PV generation forecast in kW, as published,
            without clipping. Must contain at least one value.
            ``add_constraints`` clips the series into ``[0, max_power_kw]``
            before storing it: negative values come from sensor noise or
            calibration drift, and values above the peak describe production
            the array cannot deliver.
    """

    model_config = ConfigDict(extra="forbid")

    forecast_kw: list[float] = Field(min_length=1, description="Per-step PV forecast in kW.")


class PvDevice:
    """Models a PV array as a fixed or solver-controlled generation source.

    In fixed mode (no capability, no stages), PV output is not a decision
    variable. All forecast generation enters the power balance as a constant,
    and other devices must absorb or export any surplus.

    When ``power_limit`` is enabled, ``pv_kw[t]`` is a continuous variable
    bounded by the forecast; the solver may curtail below the forecast value.

    When ``on_off`` is enabled, ``pv_curtailed[t]`` is a binary variable; the
    array either produces the full forecast or nothing. Note the polarity:
    0 means running, 1 means switched off. See ``add_constraints`` for why the
    variable is expressed as curtailment rather than as an "on" flag.

    When ``production_stages`` is set, one binary per stage per step selects the
    inverter register value.

    The four modes are mutually exclusive and the schema enforces that.

    Attributes:
        name: Device name matching the key in ``config.pv_arrays``. Used by the
            power balance assembler to identify this source.
        config: Static PV configuration.
    """

    setpoint_type: ClassVar[DeviceType] = "pv"
    baseline_total: ClassVar[HouseholdTotal | None] = "pv_forecast"
    is_load: ClassVar[bool] = False
    enforcer_priority: ClassVar[int] = 1
    stops_load_balancing: ClassVar[bool] = False

    def __init__(self, name: str, config: PvConfig) -> None:
        """Initialise the PV device.

        Args:
            name: Device name, matching the key in ``MimirheimConfig.pv_arrays``.
            config: Validated static PV configuration.
        """
        self.name = name
        self.config = config
        self._forecast: list[float] = []
        # Keyed by time step t. In fixed mode these dicts remain empty and
        # _net_power holds plain floats. In variable modes they hold solver
        # variable handles returned by ctx.solver.add_var.
        self._net_power: dict[int, Any] = {}
        self._pv_curtailed: dict[int, Any] = {}
        self._pv_kw: dict[int, Any] = {}
        # Keyed by (t, stage_index). Populated only in staged mode.
        # stage_active[(t, s)] is 1 when stage s is selected at step t, else 0.
        self._stage_active: dict[tuple[int, int], Any] = {}
        # stage_kw[s] holds the kW value for stage s, for use in chosen_stage_kw.
        self._stage_kw: list[float] = []
        # Solver context retained from add_constraints so that chosen_stage_kw
        # can read variable values without requiring the caller to pass ctx again.
        self._ctx: ModelContext | None = None

    def add_variables(self, ctx: ModelContext) -> None:
        """No-op — PV variables are created in add_constraints where the forecast is available.

        The device contract requires add_variables(ctx) to
        accept only the context. Because the forecast is not yet known at that
        point, variables are deferred to add_constraints.

        Args:
            ctx: The current solve context (unused).
        """

    @property
    def max_deliverable_kw(self) -> float:
        """Highest AC output this array can reach, in kW.

        Normally the configured peak. A staged inverter is also bounded by its
        highest register: the schema only requires ``max_power_kw`` to be at
        least the largest stage, so an array with stages ``[0.0, 5.0]`` and
        ``max_power_kw`` 10.0 can never deliver more than 5 kW however bright
        the day.

        This is deliberately not what ``add_constraints`` clips the forecast
        to. In staged mode the gap between the forecast and the chosen
        register is exactly what ``is_curtailed`` reports, so the stored
        forecast keeps the full ``max_power_kw`` headroom. This property is
        for callers that need the ceiling itself, such as the naive-cost
        baseline.
        """
        stages = self.config.production_stages
        if stages is not None:
            return min(self.config.max_power_kw, stages[-1])
        return self.config.max_power_kw

    def add_constraints(self, ctx: ModelContext, inputs: PvInputs) -> None:
        """Store the forecast and create any required solver variables.

        In fixed mode (no capabilities) no variables or constraints are added.
        The forecast is clipped into ``[0, max_power_kw]`` and stored as plain
        floats.

        In power_limit mode, a continuous variable ``pv_kw[t]`` is added for
        each time step with upper bound equal to the (clipped) forecast. The
        solver may choose any value in ``[0, forecast[t]]``.

        In on_off mode, a binary variable ``pv_curtailed[t]`` is added for each
        step. Production is ``forecast[t] * (1 - pv_curtailed[t])``: either the
        full forecast or zero, with no intermediate values.

        In staged mode, one binary ``stage_active[t, s]`` per stage is added and
        constrained so that exactly one is active per step.

        The modes are mutually exclusive, so exactly one branch runs per step
        and no coupling between mode variables is needed. Attempting to
        configure two of them is rejected by the schema rather than resolved
        here.

        Args:
            ctx: The current solve context.
            inputs: The per-step PV forecast for this solve cycle.
        """
        # Clip to [0, max_power_kw] once, so every reader of self._forecast
        # sees the same series (see max_deliverable_kw for why the naive-cost
        # baseline clips to a different, lower ceiling for staged inverters).
        self._forecast = clip_forecast(inputs.forecast_kw, self.config.max_power_kw)
        caps = self.config.capabilities
        stages = self.config.production_stages
        # Retain the context so chosen_stage_kw can evaluate variable values
        # without requiring a ctx argument at call sites.
        self._ctx = ctx

        for t in ctx.T:
            f = self._forecast[t]

            if stages is not None:
                # Staged mode: one binary stage_active[t, s] per registered
                # level, constrained so exactly one is active per step (an
                # explicit equality sum, simpler than an SOS1 set at these
                # stage counts). Effective output sums min(f, stage_kw[s]) —
                # precomputed in Python, so a register set above the forecast
                # (sun below the selected stage) still yields the true AC
                # output, with no nonlinear terms introduced.
                if not self._stage_kw:
                    # Populate stage_kw once (same values for every step).
                    self._stage_kw = list(stages)

                stage_vars = []
                for s, stage_kw_val in enumerate(stages):
                    effective_kw = min(f, stage_kw_val)
                    var = ctx.solver.add_var(lb=0.0, ub=1.0, integer=True)
                    self._stage_active[(t, s)] = var
                    stage_vars.append((var, effective_kw))

                # Exactly one stage active per step.
                ctx.solver.add_constraint(sum(v for v, _ in stage_vars) == 1)

                # net_power is a linear combination of binary vars with scalar
                # coefficients — a valid linear expression for CBC.
                self._net_power[t] = sum(eff * v for v, eff in stage_vars)

            elif caps.on_off:
                # pv_curtailed[t]: binary, 0 = running (full forecast), 1 =
                # switched off. net_power[t] = f * (1 - pv_curtailed[t]).
                # Modelled as curtailment rather than "on" so that a free
                # variable (forecast negligible) defaults to its lower bound
                # 0 = not curtailed, rather than a pv_on variable defaulting
                # to 0 = off, which would send a spurious off command.
                pv_curtailed = ctx.solver.add_var(lb=0.0, ub=1.0, integer=True)
                self._pv_curtailed[t] = pv_curtailed
                self._net_power[t] = f * (1 - pv_curtailed)

            elif caps.power_limit:
                # Continuous curtailment only. The solver may produce anywhere
                # in [0, forecast[t]].
                pv_kw = ctx.solver.add_var(lb=0.0, ub=f)
                self._pv_kw[t] = pv_kw
                self._net_power[t] = pv_kw

            else:
                # Fixed mode. No solver variables. Use the clipped forecast
                # directly as a constant in the power balance.
                self._net_power[t] = f

    def net_power(self, t: int) -> Any:
        """Return the PV generation at step ``t``.

        In fixed mode returns a ``float`` (the clipped forecast). In variable
        modes returns a solver variable handle or linear expression that the
        solver can incorporate into constraints and objectives.

        Args:
            t: Time step index within ``ctx.T``.

        Returns:
            PV generation in kW at step ``t``: a ``float`` in fixed mode, or a
            CBC variable / linear expression in variable modes.
        """
        return self._net_power[t]

    def objective_terms(self, t: int) -> Any:
        """Return negligible penalty terms to break solver ties.

        ``on_off`` mode: ``1e-6 * pv_curtailed[t]``, so the solver prefers
        running whenever the binary is otherwise free (e.g. forecast is zero).

        Staged mode: ``sum(1e-6 * (max_stage_kw - stage_kw[s]) *
        stage_active[t, s])``, zero at the highest stage and increasing for
        lower ones. Multiple stages can produce the same effective output
        whenever the forecast is below their value; without this tie-break the
        solver could write an unnecessarily low register value, and the
        hardware would then cap output if the sun improves before the next
        re-solve.

        The weight is 5-6 orders of magnitude below any real price term and
        cannot influence economically meaningful decisions. Returns 0 when
        neither mode is enabled.

        Args:
            t: Time step index within ``ctx.T``.

        Returns:
            A solver linear expression or 0.
        """
        if t in self._pv_curtailed:
            # on_off mode: penalise curtailment so the solver defaults to on.
            return 1e-6 * self._pv_curtailed[t]
        if self._stage_kw:
            # Staged mode: penalise choosing a lower stage register value than
            # necessary. max_stage is the top of the list (stages are ascending).
            max_stage = self._stage_kw[-1]
            return sum(
                1e-6 * (max_stage - self._stage_kw[s]) * self._stage_active[(t, s)]
                for s in range(len(self._stage_kw))
            )
        return 0

    def is_on(self, t: int) -> bool:
        """Return True if the array should be switched on at step ``t``.

        Reads the ``pv_curtailed[t]`` binary variable set by the solver (0 =
        running, 1 = switched off — see ``add_constraints`` for why it is
        modelled as curtailment rather than an "on" flag).

        Must only be called after the solver has run and only when
        ``capabilities.on_off`` is True.

        Args:
            t: Time step index within ``ctx.T``.

        Returns:
            True when the array is running, False when the solver curtailed it.

        Raises:
            RuntimeError: If called before ``add_constraints`` has run.
        """
        if self._ctx is None or t not in self._pv_curtailed:
            raise RuntimeError(
                f"is_on called on PvDevice '{self.name}' before add_constraints "
                "or when capabilities.on_off is False."
            )
        return round(self._ctx.solver.var_value(self._pv_curtailed[t])) == 0

    def chosen_stage_kw(self, t: int) -> float:
        """Return the kW register value of the stage selected at step ``t``.

        This is the value the solver instructs the inverter register to hold,
        not the effective AC output. When the forecast is below the stage's
        rated power, ``chosen_stage_kw(t) >= net_power(t)`` (after solving).

        Must only be called after the solver has run and only when
        ``config.production_stages`` is not None.

        Args:
            t: Time step index within ``ctx.T``.

        Returns:
            The kW level of the selected stage, in kW.

        Raises:
            RuntimeError: If called when staged mode was not configured or the
                device's constraints have not yet been added.
        """
        if not self._stage_kw or self._ctx is None:
            raise RuntimeError(
                f"chosen_stage_kw called on PvDevice '{self.name}' before "
                "add_constraints or when production_stages is None."
            )
        for s, stage_kw_val in enumerate(self._stage_kw):
            var = self._stage_active[(t, s)]
            if round(self._ctx.solver.var_value(var)) == 1:
                return stage_kw_val
        # Fallback: return stage 0 (off). Reached only if no variable rounded to 1,
        # which indicates a solver issue (e.g. fractional binary due to gap tolerance).
        return self._stage_kw[0]

    def is_curtailed(self, t: int) -> bool:
        """Return True if PV output is being limited below the available forecast.

        This is a mode-agnostic curtailment signal. Its meaning is consistent
        across all three controllable modes:

        - Staged mode: True when ``chosen_stage_kw(t) < forecast[t]``. The
          inverter register is set to a value below what the sun could deliver.
        - Continuous ``power_limit`` mode: True when the solver chose to produce
          below the forecast (i.e. ``pv_kw[t] < forecast[t] - tolerance``).
        - ``on_off`` mode: True when the array has been switched off.

        In all cases, False means the inverter is free to produce as much as
        the sun provides (up to ``max_power_kw``). True means mimirheim is
        intentionally limiting output, typically to avoid exporting at an
        unfavourable price.

        When the forecast is zero, this method always returns False in every
        mode: the hardware cannot produce more than zero regardless of the
        register value, so no curtailment is occurring.

        Must only be called after the solver has run and only when the device
        has a controllable capability (staged, power_limit, or on_off).

        Args:
            t: Time step index within ``ctx.T``.

        Returns:
            True when the solver is limiting PV output below the forecast,
            False when the inverter is running freely.

        Raises:
            RuntimeError: If called before ``add_constraints`` has run, or on
                a fixed-mode device (no controllable capability configured).
        """
        if self._ctx is None:
            raise RuntimeError(
                f"is_curtailed called on PvDevice '{self.name}' before add_constraints."
            )
        # Already clipped to [0, max_power_kw] by add_constraints. Comparing
        # against the raw forecast here would report an inverter sitting at its
        # nameplate output as curtailed whenever the forecast overshot it.
        f = self._forecast[t]
        if self.config.production_stages is not None:
            # Staged mode: the chosen stage register value may be below the
            # forecast, meaning the inverter would cap actual output if the
            # solar resource exceeds the register.
            return self.chosen_stage_kw(t) < f - 1e-4
        if t in self._pv_curtailed:
            # on_off mode: the array is either fully on or fully off.
            return not self.is_on(t)
        if t in self._pv_kw:
            # Continuous power_limit mode: curtailed when the solver chose
            # a value strictly below the forecast upper bound.
            val = self._ctx.solver.var_value(self._pv_kw[t])
            return val < f - 1e-4
        raise RuntimeError(
            f"is_curtailed called on PvDevice '{self.name}' in fixed mode "
            "(no controllable capability configured). This method is only valid "
            "for staged, power_limit, or on_off devices."
        )

    def stored_energy(self, ctx: ModelContext) -> StoredEnergy | None:
        """Return None: an array stores nothing."""
        return None

    def baseline_power_kw(self, ctx: ModelContext) -> list[float]:
        """Return all power that the array can deliver."""
        return clip_forecast(self._forecast[: len(ctx.T)], self.max_deliverable_kw)

    def idle_power_kw(self, bundle: SolveBundle) -> list[float] | None:
        """Return None: it follows its forecast."""
        return None

    def must_act(self, bundle: SolveBundle) -> bool:
        """Return False: idling does not change this device."""
        return False

    @property
    def can_enforce(self) -> bool:
        """Whether the inverter has a zero-export mode."""
        return self.config.capabilities.zero_export

    @property
    def enforcer_wear_eur_per_kwh(self) -> float:
        """Zero: panels have no wear cost."""
        return 0.0

    def enforcer_headroom_kw(
        self, result: SolveResult, bundle: SolveBundle, margin_kw: float
    ) -> list[float | None]:
        """Return the production per step, all of which the inverter can curtail."""
        setpoints = [step.devices.get(self.name) for step in result.schedule]
        return [None if sp is None else max(0.0, sp.kw) for sp in setpoints]

    def enforcer_efficiency(self, power_kw: float) -> float:
        """Return 0: curtailing forfeits free energy, so panels are the last resort."""
        return 0.0

    @classmethod
    def check_inputs(cls, bundle: SolveBundle, names: Collection[str]) -> None:
        """Require a forecast for each PV array, or the total for a single one."""
        require_forecasts(bundle, "pv_forecasts", "pv_forecast", "PV array", names)

    def add_constraints_from(self, ctx: ModelContext, bundle: SolveBundle) -> None:
        """Add the constraints with the inputs of this device in the bundle."""
        # Without a forecast of its own this is the only array, so the total is its.
        forecast_kw = bundle.pv_forecasts.get(self.name, bundle.pv_forecast)
        self.add_constraints(ctx, PvInputs(forecast_kw=forecast_kw))

    def read_setpoint(self, ctx: ModelContext, t: int, power_kw: float) -> DeviceSetpoint:
        """Return the solved setpoint for step ``t``."""
        caps = self.config.capabilities
        stages = self.config.production_stages
        # In staged mode the limit is the stage that the register must hold, and
        # not the power, which is lower when the sun does not reach the stage.
        power_limit_kw: float | None = None
        if stages is not None:
            power_limit_kw = self.chosen_stage_kw(t)
        elif caps.power_limit:
            power_limit_kw = power_kw
        controllable = stages is not None or caps.power_limit or caps.on_off
        return DeviceSetpoint(
            kw=power_kw,
            type=self.setpoint_type,
            power_limit_kw=power_limit_kw,
            # Arbitration sets this flag later. None means no such capability.
            zero_exchange_active=False if caps.zero_export else None,
            on_off_active=self.is_on(t) if caps.on_off else None,
            pv_is_curtailed=self.is_curtailed(t) if controllable else None,
        )
