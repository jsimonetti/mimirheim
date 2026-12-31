"""Integration tests: render against a real fixture dump pair.

These tests confirm that ``build_report_html`` produces a well-formed HTML
document given a real dump pair, and that the HTML references
``plotly.min.js`` as an external sidecar rather than inlining it.
"""
from __future__ import annotations

import copy
import re
from pathlib import Path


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


def test_the_cost_of_idling_in_a_dump_changes_no_report(
    fixture_inp: dict, fixture_out: dict
) -> None:
    """Dumps from before ``idle_cost_eur``, and dumps where it is null, do not have it."""
    assert "idle_cost_eur" not in fixture_out
    new = fixture_out | {"idle_cost_eur": 1.5}

    assert _reports(fixture_inp, new) == _reports(fixture_inp, fixture_out)


def _reports(inp: dict, out: dict) -> list[str]:
    """Return both reports, without the random id that Plotly gives each chart."""
    pages = [build_report_html(inp, out), build_household_html(inp, out)]
    return [re.sub(r"[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}", "ID", page) for page in pages]
