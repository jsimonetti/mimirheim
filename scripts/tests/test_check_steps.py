"""Tests for scripts/check.py: which tests each tier runs.

See ``test_check_command.py`` for the other half.
"""

import importlib.util
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path

import pytest


_Check = Callable[..., subprocess.CompletedProcess[str]]


def test_a_split_test_directory_runs_every_file_once(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    names = ["b_test.py", "deeper/test_c.py", *(f"test_{i}.py" for i in range(8)), "test_ok.py"]
    (repo / "tests" / "deeper").mkdir()
    for name in names:
        (repo / "tests" / name).touch()
    # Reading the steps instead of running them keeps this test fast.
    spec = importlib.util.spec_from_file_location("check_copy", repo / "scripts" / "check.py")
    assert spec is not None and spec.loader is not None
    check = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, spec.name, check)
    spec.loader.exec_module(check)

    steps = [step for step in check.build_steps() if step.name.startswith("tests:tests")]

    assert len(steps) > 1
    assert len({step.name for step in steps}) == len(steps)
    assert all(step.core for step in steps)
    files = [arg for step in steps for arg in step.command if arg.startswith("tests/")]
    assert sorted(files) == sorted(f"tests/{name}" for name in names)


def test_generated_households_have_their_own_step_in_the_full_tier(repo: Path, check: _Check) -> None:
    (repo / "tests" / "generated").mkdir()
    (repo / "tests" / "generated" / "test_many.py").write_text("def test_x():\n    assert 1 == 2\n")
    # More than one file, so that the directory above it is split.
    (repo / "tests" / "test_more.py").write_text("def test_more():\n    assert True\n")
    core, full = check("core"), check()
    assert core.returncode == 0, core.stdout
    failed = [line.split()[1] for line in full.stdout.splitlines() if line.startswith("FAIL ")]
    assert failed == ["generated"]


def test_a_test_file_outside_testpaths_fails(repo: Path, check: _Check) -> None:
    stray = repo / "mimirheim_helpers" / "scheduler" / "tests"
    stray.mkdir(parents=True)
    (stray / "test_stray.py").write_text("def test_stray():\n    assert True\n")
    result = check("core")
    assert result.returncode == 1
    assert "mimirheim_helpers/scheduler/tests/test_stray.py" in result.stdout
    assert "testpaths" in result.stdout
