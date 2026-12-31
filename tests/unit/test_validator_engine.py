"""Tests for the parts of the validator that all rules share."""

import re
from collections.abc import Iterator
from pathlib import Path

import pytest

from tests.validator import Case, Finding, KnownFault, assert_valid, rule, rule_ids
from tests.validator_support import bundle, household, schedule


def _unbalanced() -> Case:
    """Imports 1 kW that nothing uses, which breaks BAL-01."""
    return Case(config=household(), bundle=bundle(1), result=schedule([1.0], optimised_cost_eur=0.0625))


def test_every_rule_is_shown_to_fail() -> None:
    """Each rule ID is the expected outcome of an ``assert_breaks`` call."""
    tests = "".join(f.read_text() for f in Path(__file__).parent.glob("test_validator_*.py"))
    shown = set(re.findall(r'"([A-Z]+-\d\d)",\s*step=', tests))
    assert set(rule_ids()) - shown == set()


def test_a_violation_names_rule_step_and_message() -> None:
    with pytest.raises(AssertionError, match=r"BAL-01 \[step 0\]: supply is 1.0000 kW"):
        assert_valid(_unbalanced())


def test_a_known_fault_does_not_hide_another_fault() -> None:
    """An expected failure must not absorb a rule that broke for a new reason."""
    with pytest.raises(KnownFault, match="BAL-01"):
        assert_valid(_unbalanced(), known_faults={"BAL-01"})
    with pytest.raises(AssertionError, match="BAL-01"):
        assert_valid(_unbalanced(), known_faults={"POST-01"})


def test_a_rule_id_can_be_used_once() -> None:
    def check(case: Case) -> Iterator[Finding]:
        yield from ()

    assert "BAL-01" in rule_ids()
    with pytest.raises(ValueError, match="BAL-01"):
        rule("BAL-01")(check)


def test_unpublished_values_must_be_passed_in() -> None:
    """A rule that needs them fails without them, instead of passing unchecked."""
    case = _unbalanced()
    with pytest.raises(LookupError, match="hot_water_kw.*heat_pump"):
        case.internal("heat_pump", "hot_water_kw")
    case = Case(case.config, case.bundle, case.result, {("heat_pump", "hot_water_kw"): [1.5]})
    assert case.internal("heat_pump", "hot_water_kw") == [1.5]
