"""Run the script that renews the committed dump pair of these tests.

Nothing else runs ``scripts/refresh_reporter_fixtures.py`` between two renewals.
The household in it has to follow the solver input, for example when a device needs
a new input. The test writes to a temporary directory and leaves the committed pair
alone.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

from reporter.household import build_household_html
from reporter.render import build_report_html

_SCRIPT = Path(__file__).parents[4] / "scripts" / "refresh_reporter_fixtures.py"


def test_the_script_writes_a_dump_pair_that_the_reports_accept(
    tmp_path: Path, fixture_dump_pair: tuple[Path, Path], fixture_inp: dict, fixture_out: dict
) -> None:
    run = subprocess.run(
        [sys.executable, str(_SCRIPT), "--output-dir", str(tmp_path)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert run.returncode == 0, run.stdout + run.stderr

    # A renewal has to replace the committed pair, so the names must be the same.
    assert {file.name for file in tmp_path.iterdir()} == {file.name for file in fixture_dump_pair}
    inp, out = (json.loads((tmp_path / file.name).read_text()) for file in fixture_dump_pair)

    assert out["solve_status"] == "optimal"
    assert len(out["schedule"]) == len(fixture_out["schedule"])
    assert out["schedule"][0]["devices"].keys() == fixture_out["schedule"][0]["devices"].keys()
    # The totals say how much the arrays can produce together. An array that gets the
    # total as its own forecast produces it twice.
    for step, forecast_kw in zip(out["schedule"], inp["pv_forecast"], strict=True):
        produced_kw = sum(d["kw"] for d in step["devices"].values() if d["type"] == "pv")
        assert produced_kw <= forecast_kw + 0.01, step["t"]

    assert "Economic summary" in build_report_html(inp, out)
    assert "<!DOCTYPE html>" in build_household_html(inp, out)
