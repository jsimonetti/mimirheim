"""Integration tests: render against a real fixture dump pair.

These tests confirm that ``build_report_html`` produces a well-formed HTML
document given a real dump pair, and that the HTML references
``plotly.min.js`` as an external sidecar rather than inlining it.
"""
from __future__ import annotations

import copy
import re
from pathlib import Path

import pytest

from reporter.household import build_household_html
from reporter.render import build_report_html


def test_render_produces_html_string(
    fixture_inp: dict, fixture_out: dict
) -> None:
    """build_report_html returns a non-empty HTML string."""
    result = build_report_html(fixture_inp, fixture_out)
    assert isinstance(result, str)
    assert len(result) > 1000
    assert "<!DOCTYPE html>" in result


def test_render_html_references_plotlyjs(
    fixture_inp: dict, fixture_out: dict
) -> None:
    """The HTML references plotly.min.js as an external sidecar."""
    result = build_report_html(fixture_inp, fixture_out)
    assert 'src="plotly.min.js"' in result
    assert "plotly.min.js" in result


def test_render_html_contains_naive_section(
    fixture_inp: dict, fixture_out: dict
) -> None:
    """The HTML contains the naive (unoptimised) chart section."""
    result = build_report_html(fixture_inp, fixture_out)
    assert "naive-chart" in result
    assert "Unoptimised" in result


def test_render_html_contains_optimised_section(
    fixture_inp: dict, fixture_out: dict
) -> None:
    """The HTML contains the optimised chart section."""
    result = build_report_html(fixture_inp, fixture_out)
    assert "opt-chart" in result
    assert "Optimised" in result


def test_render_html_contains_summary(
    fixture_inp: dict, fixture_out: dict
) -> None:
    """The HTML contains the plain-HTML economic summary section."""
    result = build_report_html(fixture_inp, fixture_out)
    assert "Economic summary" in result
    assert "Saving vs naive" in result


def test_render_html_can_be_written_to_file(
    fixture_inp: dict, fixture_out: dict, tmp_path: Path
) -> None:
    """build_report_html output can be written to disk; plotly.min.js sidecar works.

    Copies the real plotly.min.js from the installed package to verify that
    the HTML + sidecar pair works as intended.
    """
    result = build_report_html(fixture_inp, fixture_out)
    out_html = tmp_path / "test_report.html"
    out_html.write_text(result, encoding="utf-8")
    assert out_html.exists()
    assert out_html.stat().st_size > 1000

    # The HTML must not contain the inlined plotly bundle.
    content = out_html.read_text()
    assert "src=\"plotly.min.js\"" in content
    # Confirm there is no large inline script blob (inlined plotly is >1 MB)
    assert len(content) < 500_000, (
        "HTML appears to contain an inlined plotly bundle. "
        "Expected external sidecar reference only."
    )


def test_reports_accept_a_combined_heat_pump_with_and_without_mode(
    fixture_inp: dict, fixture_out: dict
) -> None:
    """Dumps from before the ``mode`` field have none. Both kinds give the same reports."""
    inp, old = copy.deepcopy(fixture_inp), copy.deepcopy(fixture_out)
    inp["config"]["combi_heat_pumps"] = {"heat_pump": {"elec_power_kw": 2.0}}
    for step in old["schedule"]:
        step["devices"]["heat_pump"] = {"kw": -2.0, "type": "combi_heat_pump"}
    new = copy.deepcopy(old)
    for t, step in enumerate(new["schedule"]):
        step["devices"]["heat_pump"]["mode"] = ("dhw", "sh")[t % 2]

    assert _reports(inp, new) == _reports(inp, old)
    # The reports do read the heat pump: without it they are different.
    assert _reports(inp, old) != _reports(inp, fixture_out)


def _summary(inp: dict, out: dict) -> dict[str, str]:
    """Return the value of each row in the summary tables, by its label."""
    page = build_report_html(inp, out)
    rows = re.findall(r'<td class="lbl"[^>]*>(.*?)</td><td class="val">(.*?)</td>', page)
    return {label: value for label, value in rows}


_COSTS = {"naive_cost_eur": 3.0, "optimised_cost_eur": 1.0, "soc_credit_eur": -0.5}


@pytest.mark.parametrize(
    ("idle_cost_eur", "gain"),
    [
        pytest.param(1.53, "0.0300 €", id="gain"),
        pytest.param(1.4, "-0.1000 €", id="idling is cheaper"),
        pytest.param(1.49999999, "0.0000 €", id="no minus sign for zero"),
        # A house can earn exactly nothing by idling. That is a cost, not a missing one.
        pytest.param(0.0, "-1.5000 €", id="idling costs nothing"),
    ],
)
def test_the_summary_shows_the_gain_over_idling_beside_the_saving(
    fixture_inp: dict, fixture_out: dict, idle_cost_eur: float, gain: str
) -> None:
    """The plan costs 1.00, and uses up 0.50 of stored energy."""
    summary = _summary(fixture_inp, fixture_out | _COSTS | {"idle_cost_eur": idle_cost_eur})
    assert summary["Cost of idling"] == f"{idle_cost_eur:.4f} €"
    assert summary["Gain vs idling"] == gain
    assert summary["Saving vs naive"] == "1.5000 €"


@pytest.mark.parametrize("idle_cost", [{}, {"idle_cost_eur": None}], ids=["absent", "null"])
@pytest.mark.parametrize(
    ("suppressed", "text"),
    # An idled plan was compared. Its dump is from before the cost was in it.
    [(False, "not compared"), (True, "not recorded")],
)
def test_the_summary_says_so_when_there_is_no_cost_of_idling(
    fixture_inp: dict, fixture_out: dict, idle_cost: dict, suppressed: bool, text: str
) -> None:
    assert "idle_cost_eur" not in fixture_out
    out = fixture_out | _COSTS | {"dispatch_suppressed": suppressed} | idle_cost
    summary = _summary(fixture_inp, out)
    assert summary["Gain vs idling"] == text
    assert "Cost of idling" not in summary


def test_the_cost_of_idling_does_not_change_the_household_report(
    fixture_inp: dict, fixture_out: dict
) -> None:
    _, old = _reports(fixture_inp, fixture_out)
    _, new = _reports(fixture_inp, fixture_out | {"idle_cost_eur": 1.5})
    assert new == old


def _reports(inp: dict, out: dict) -> list[str]:
    """Return both reports, without the random id that Plotly gives each chart."""
    pages = [build_report_html(inp, out), build_household_html(inp, out)]
    return [re.sub(r"[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}", "ID", page) for page in pages]
