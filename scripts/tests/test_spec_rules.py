"""Tests for scripts/spec_rules.py."""

import contextlib
import io
import sys
from pathlib import Path

import pytest
import spec_rules

_SPEC = """# Pump

| ID | Rule | Source |
|---|---|---|
| PU-01 | It pumps. | README |

Text between two tables.

| ID | Rule | Source |
|---|---|---|
| PU-02 | It stops. | From the code |
"""
_TESTS = """import pytest

@pytest.mark.rule("PU-01")
def test_pumps(): ...

@pytest.mark.parametrize("x", [pytest.param(1, marks=pytest.mark.rule("PU-02")), 2])
def test_stops(x): ...
"""


def _check(root: Path) -> tuple[int, str]:
    """Return the exit code and the output of the script for ``root``."""
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(sys, "argv", ["spec_rules.py", str(root)])
        with contextlib.redirect_stdout(io.StringIO()) as output:
            code = spec_rules.main()
    return code, output.getvalue()


def _write(root: Path, path: str, text: str) -> None:
    (root / path).parent.mkdir(parents=True, exist_ok=True)
    (root / path).write_text(text)


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    """A repository with one spec of two rules, a test for each, and a validator rule."""
    _write(tmp_path, "mimirheim/docs/specs/pump.md", _SPEC)
    _write(tmp_path, "tests/unit/test_pump.py", _TESTS)
    _write(tmp_path, "tests/validator/rules/pump.py", '@rule("PU-01")\ndef pumps(case): ...\n')
    return tmp_path


def test_a_spec_with_a_test_for_each_rule_passes(repo: Path) -> None:
    assert _check(repo) == (0, "")


def test_a_rule_without_a_test_is_reported(repo: Path) -> None:
    # A name or a comment with the ID is not enough.
    _write(repo, "tests/unit/test_pump.py", _TESTS.replace('@pytest.mark.rule("PU-01")', "# PU-01"))
    assert _check(repo) == (1, "mimirheim/docs/specs/pump.md:5: no test is marked with PU-01\n")


def test_a_mark_on_something_that_is_not_a_test_does_not_count(repo: Path) -> None:
    _write(repo, "tests/unit/test_pump.py", _TESTS.replace("def test_pumps", "def pumps"))
    assert _check(repo) == (1, "mimirheim/docs/specs/pump.md:5: no test is marked with PU-01\n")


def test_a_benchmark_does_not_count(repo: Path) -> None:
    (repo / "tests/benchmarks").mkdir()
    (repo / "tests/unit/test_pump.py").rename(repo / "tests/benchmarks/test_pump.py")
    assert _check(repo)[1].count("no test is marked") == 2


def test_an_unknown_id_is_reported(repo: Path) -> None:
    _write(repo, "tests/unit/test_more.py", _TESTS.replace("PU-01", "PU-09").replace("PU-02", "XX-01"))
    code, output = _check(repo)
    assert code == 1
    assert output.splitlines() == [
        "tests/unit/test_more.py:3: PU-09 is in no spec",
        "tests/unit/test_more.py:6: XX-01 is in no spec",
    ]


def test_an_id_that_is_not_written_out_is_reported(repo: Path) -> None:
    _write(repo, "tests/unit/test_more.py", _TESTS.replace('"PU-01"', "RULE"))
    assert _check(repo) == (1, "tests/unit/test_more.py:3: write the rule ID as one string\n")


def test_a_validator_rule_must_be_in_the_spec_that_uses_its_prefix(repo: Path) -> None:
    _write(
        repo,
        "tests/validator/rules/pump.py",
        '@rule("PU-03")\ndef a(case): ...\n\n@rule("BAT-01")\ndef b(case): ...\n',
    )
    # No spec uses the prefix BAT yet, so its rules are only in the validator.
    assert _check(repo) == (1, "tests/validator/rules/pump.py:1: PU-03 is in no spec\n")


@pytest.mark.parametrize(
    "row", ["| PU-1 | It hums. | README |", "| PU-03 | It hums. | |", "| PU-03 | It hums. |"]
)
def test_a_row_that_cannot_be_read_is_reported(repo: Path, row: str) -> None:
    _write(repo, "mimirheim/docs/specs/pump.md", _SPEC + row + "\n")
    code, output = _check(repo)
    assert code == 1
    assert output == "mimirheim/docs/specs/pump.md:12: a rule needs an ID such as EV-03, a text and a source\n"


def test_a_second_spec_needs_no_change_and_cannot_reuse_an_id(repo: Path) -> None:
    _write(repo, "docs/specs/fan.md", _SPEC.replace("PU-", "FAN-"))
    assert _check(repo)[1].count("no test is marked with FAN-") == 2
    _write(repo, "tests/unit/test_fan.py", _TESTS.replace("PU-", "FAN-"))
    assert _check(repo) == (0, "")
    _write(repo, "docs/specs/fan.md", _SPEC)
    code, output = _check(repo)
    assert code == 1
    assert "mimirheim/docs/specs/pump.md:5: PU-01 is also in docs/specs/fan.md:5\n" in output


def test_a_spec_without_rules_is_reported(repo: Path) -> None:
    _write(repo, "docs/specs/fan.md", "# Fan\n\nIt blows.\n")
    assert _check(repo) == (1, "docs/specs/fan.md:1: no rules found\n")
