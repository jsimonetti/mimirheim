"""Tests for scripts/check.py: what it prints, run through its command line.

``repo`` in ``conftest.py`` is the small repository that it runs in. The tests on
which tests a tier runs are in ``test_check_steps.py``. ``check.py`` divides test
files over parallel steps, and one file with all of these is too slow for one step.
"""

import subprocess
from collections.abc import Callable
from pathlib import Path


_Check = Callable[..., subprocess.CompletedProcess[str]]


def test_a_clean_repository_prints_one_line_per_step(check: _Check) -> None:
    result = check()
    assert result.returncode == 0, result.stdout + result.stderr
    lines = result.stdout.splitlines()
    assert sorted(line.split()[1] for line in lines[:-1]) == [
        "contract",
        "imports",
        "integration",
        "lint",
        "specs",
        "tests:mimirheim_helpers/reporter/tests",
        "tests:tests",
        "types",
    ]
    assert all(line.startswith("ok ") for line in lines[:-1])
    assert lines[-1].startswith("full check passed")


def test_every_failure_is_shown_and_passing_output_is_not(repo: Path, check: _Check) -> None:
    (repo / "mimirheim" / "devices" / "bad.py").write_text(
        "import os\nfrom mimirheim.io import mqtt_client\nprint(mqtt_client)\nx: int = 'a'\n"
    )
    failing = "".join(f"def test_bad_{i}():\n    assert {i} == -1\n" for i in range(60))
    (repo / "tests" / "test_bad.py").write_text(failing)
    # Broken as well, but outside the core tier.
    (repo / "mimirheim_helpers/reporter/tests/test_bad.py").write_text(failing)
    broker = repo / "tests" / "integration" / "test_broker.py"
    broker.write_text(broker.read_text().replace("assert True", "assert 1 == 2"))

    result = check("core")

    assert result.returncode == 1
    assert "mimirheim/devices/bad.py:1:8: F401" in result.stdout
    assert "mimirheim/devices/bad.py:2: devices-not-io" in result.stdout
    assert "mimirheim/devices/bad.py:4: Incompatible types" in result.stdout
    assert "assert 0 == -1" in result.stdout
    assert "60 failed" in result.stdout
    assert "reporter" not in result.stdout
    assert "integration" not in result.stdout
    assert len(result.stdout.splitlines()) < 70
    logs = [log.read_text() for log in (repo / ".check-logs").glob("tests_tests*.log")]
    assert len(logs) == 1
    assert "FAILED tests/test_bad.py::test_bad_30" in logs[0]
