"""Tests for scripts/check.py, run through its command line in a small repository.

The repository holds copies of the real scripts, stub sources and a few trivial
tests, so a run takes about a second and the real suite does not run itself.
"""

import importlib.util
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

_SCRIPTS = Path(__file__).parents[1]

_PYPROJECT = """
[tool.ruff.lint]
select = ["F"]
[tool.pytest.ini_options]
addopts = "-m 'not integration' --import-mode=importlib"
testpaths = ["tests", "mimirheim_helpers/reporter/tests"]
markers = ["integration: needs a broker"]
[tool.mypy]
files = ["mimirheim"]
explicit_package_bases = true
# The stub sources import modules that do not exist here.
ignore_missing_imports = true
"""


@pytest.fixture
def repo(tree: Path) -> Path:
    """Return a small repository in which every check passes."""
    shutil.copytree(_SCRIPTS, tree / "scripts", ignore=shutil.ignore_patterns("__pycache__", "tests"))
    (tree / "pyproject.toml").write_text(_PYPROJECT)
    (tree / "scripts" / "type_baseline.txt").write_text("")
    # The real one runs mimirheim, which the stub sources do not contain.
    (tree / "scripts" / "contract_snapshot.py").write_text("")
    for tests in ("tests", "mimirheim_helpers/reporter/tests"):
        (tree / tests).mkdir(exist_ok=True)
        (tree / tests / "test_ok.py").write_text("def test_ok():\n    assert True\n")
    _write_integration_test(tree, "True")
    return tree


def _write_integration_test(repo: Path, condition: str) -> None:
    file = repo / "tests" / "integration" / "test_broker.py"
    file.parent.mkdir(exist_ok=True)
    file.write_text(
        "import pytest\n\n\n@pytest.mark.integration\n"
        f"def test_broker():\n    assert {condition}\n"
    )


def _check(repo: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(repo / "scripts" / "check.py"), *args],
        capture_output=True,
        text=True,
        check=False,
    )


def test_a_clean_repository_prints_one_line_per_step(repo: Path) -> None:
    result = _check(repo)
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


def test_every_failure_is_shown_and_passing_output_is_not(repo: Path) -> None:
    (repo / "mimirheim" / "devices" / "bad.py").write_text(
        "import os\nfrom mimirheim.io import mqtt_client\nprint(mqtt_client)\nx: int = 'a'\n"
    )
    failing = "".join(f"def test_bad_{i}():\n    assert {i} == -1\n" for i in range(60))
    (repo / "tests" / "test_bad.py").write_text(failing)
    # Broken as well, but outside the core tier.
    (repo / "mimirheim_helpers/reporter/tests/test_bad.py").write_text(failing)
    _write_integration_test(repo, "1 == 2")

    result = _check(repo, "core")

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


def test_generated_households_have_their_own_step_in_the_full_tier(repo: Path) -> None:
    (repo / "tests" / "generated").mkdir()
    (repo / "tests" / "generated" / "test_many.py").write_text("def test_x():\n    assert 1 == 2\n")
    # More than one file, so that the directory above it is split.
    (repo / "tests" / "test_more.py").write_text("def test_more():\n    assert True\n")
    core, full = _check(repo, "core"), _check(repo)
    assert core.returncode == 0, core.stdout
    failed = [line.split()[1] for line in full.stdout.splitlines() if line.startswith("FAIL ")]
    assert failed == ["generated"]


def test_a_test_file_outside_testpaths_fails(repo: Path) -> None:
    stray = repo / "mimirheim_helpers" / "scheduler" / "tests"
    stray.mkdir(parents=True)
    (stray / "test_stray.py").write_text("def test_stray():\n    assert True\n")
    result = _check(repo, "core")
    assert result.returncode == 1
    assert "mimirheim_helpers/scheduler/tests/test_stray.py" in result.stdout
    assert "testpaths" in result.stdout
