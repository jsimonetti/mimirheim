"""Tests for the benchmark cases and the runner in ``tests/benchmarks``.

These check that every case is a complete household and that the runner measures
what it says. They do not measure speed and solve only the smallest case.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from mimirheim.config.schema import MimirheimConfig
from tests.benchmarks.cases import CASES
from tests.benchmarks.run import _gap, compare, main, measure, percentile
from tests.validator.rules.balance import DEVICE_SECTIONS


@pytest.mark.parametrize("name", CASES)
def test_a_case_is_complete_and_repeatable(name: str) -> None:
    bundle, config = CASES[name]()
    again, same_config = CASES[name]()

    assert (bundle, config) == (again, same_config)
    steps = len(bundle.horizon_prices)
    assert steps <= config.solver.max_horizon_steps
    for series in (
        bundle.horizon_export_prices,
        bundle.horizon_confidence,
        bundle.base_load_forecast,
        bundle.pv_forecast,
        *bundle.pv_forecasts.values(),
    ):
        assert len(series) == steps


def test_the_cases_cover_every_device_and_strategy() -> None:
    households = [build() for build in CASES.values()]

    for section in DEVICE_SECTIONS:
        assert any(getattr(config, section) for _, config in households), section
    strategies = {bundle.strategy for bundle, _ in households}
    assert strategies == {"minimize_cost", "minimize_consumption", "balanced"}


def test_measure_reports_time_and_result_of_each_solve(tmp_path: Path) -> None:
    row = measure("minimal_home_24h", repeat=2, threads=1, export_dir=tmp_path)

    assert row["status"] == "optimal"
    assert row["violations"] == []
    assert len(row["seconds"]) == 2
    assert row["solves"][-1]["integers"] > 0
    assert row["solves"][-1]["seconds"] <= max(row["seconds"])
    assert row["solves"][-1]["bound"] <= row["objective"] + 1e-6
    assert [file.name for file in tmp_path.iterdir()] == ["minimal_home_24h-0.mps.gz"]


def test_percentile_takes_the_value_that_was_measured() -> None:
    assert percentile([3.0, 1.0, 2.0], 50) == 2.0
    assert percentile([float(n) for n in range(1, 101)], 95) == 95.0
    assert percentile([4.0], 95) == 4.0


def test_gap_is_the_share_that_is_not_proven() -> None:
    assert _gap({"objective": 10.0, "bound": 9.0}) == pytest.approx(0.1)
    assert _gap({"objective": None, "bound": None}) is None
    assert _gap({"objective": 10.0, "bound": float("-inf")}) is None


def test_compare_shows_a_slower_case_and_a_changed_objective() -> None:
    def report(seconds: float, objective: float, status: str = "optimal") -> dict:
        row = {"case": "home", "seconds": [seconds], "status": status, "objective": objective}
        return {"rows": [row | {"violations": []}]}

    text = compare(report(1.0, 10.0), report(2.0, 10.5, "feasible"))

    assert "home" in text
    assert "2.00x" in text
    assert "+5.00%" in text
    assert "optimal -> feasible" in text


def test_main_writes_a_report_that_can_be_compared(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    output = tmp_path / "report.json"

    assert main(["--case", "minimal_home_24h", "--repeat", "1", "--output", str(output)]) == 0
    report = json.loads(output.read_text())
    assert [row["case"] for row in report["rows"]] == ["minimal_home_24h"]
    assert report["environment"]["cbcbox"]

    assert main(["--compare", str(output), str(output)]) == 0
    assert "1.00x" in capsys.readouterr().out


def test_main_rejects_a_pattern_without_cases() -> None:
    with pytest.raises(SystemExit):
        main(["--case", "no_such_case"])


def test_the_reference_house_holds_no_private_names() -> None:
    _, config = CASES["reference_house_winter_53h"]()
    assert isinstance(config, MimirheimConfig)
    assert set(config.batteries) == {"battery"}
    assert set(config.pv_arrays) == {"roof"}
