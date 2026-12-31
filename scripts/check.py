"""Run the checks that decide whether a change is acceptable.

Usage::

    uv run python scripts/check.py core   # after every edit
    uv run python scripts/check.py        # full tier, before every commit

Both tiers run lint, import boundaries, type checks, tests, a comparison with
the contract snapshot, and a comparison of the specs with the tests. The core
tier leaves out the tests of ``mimirheim_helpers``, the integration tests and
the generated households. CI runs the full tier.

The output is one line per step, followed by a shortened report for each step
that failed. The complete output of a failed step is in ``.check-logs/``.

To add a step, add it to ``build_steps``. A step is any command that exits with
a non-zero status when something is wrong.

What this script does not do:
- It does not run benchmarks. They are a separate stage.
- It does not install dependencies. Run ``uv sync --all-extras`` for that.
"""

from __future__ import annotations

import argparse
import os
import re
import shutil
import subprocess
import sys
import time
import tomllib
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LOG_DIR = ROOT / ".check-logs"

# Tools are taken from the environment that runs this script.
BIN = Path(sys.executable).parent

# Several agents can share one machine, so a run does not claim every core of a
# large one.
MAX_PARALLEL = 8

# These test directories run as several steps, so that no single step uses up the
# time limit of the core tier, or most of that of the full tier.
TEST_PARTS = {
    "tests": 5,
    "mimirheim_shared/tests": 3,
    "scripts/tests": 4,
    "tests/integration": 3,
}

# A failure report longer than this loses its middle part. The end is kept
# because pytest puts its list of failed tests and its totals there.
REPORT_HEAD_LINES = 25
REPORT_TAIL_LINES = 12
REPORT_LINE_WIDTH = 200

# These tests start their own MQTT broker on a free port, so they can run in parallel.
INTEGRATION_TESTS = "tests/integration"

# These solve many random households, which takes too long for the core tier.
GENERATED_TESTS = "tests/generated"


@dataclass(frozen=True)
class Step:
    """One command to run.

    Attributes:
        name: Name printed for the step.
        command: Program and arguments, run from the repository root.
        core: Whether the core tier includes the step.
    """

    name: str
    command: list[str]
    core: bool = True


def _testpaths() -> list[str]:
    """Return the test directories that pytest is configured with."""
    with (ROOT / "pyproject.toml").open("rb") as file:
        return tomllib.load(file)["tool"]["pytest"]["ini_options"]["testpaths"]


def _test_files(directory: str) -> list[str]:
    """Return the files in a directory that pytest collects tests from."""
    files = {
        file for pattern in ("test_*.py", "*_test.py") for file in (ROOT / directory).rglob(pattern)
    }
    return sorted(file.relative_to(ROOT).as_posix() for file in files)


def _test_steps(pytest: list[str], path: str) -> list[Step]:
    """Return the steps that together run one test directory.

    The integration tests and the generated households have steps of their own.
    """
    core = not path.startswith("mimirheim_helpers/")
    # A part with only integration tests would fail, because none are selected.
    files = [
        file
        for file in _test_files(path)
        if not any(Path(file).is_relative_to(own) for own in (INTEGRATION_TESTS, GENERATED_TESTS))
    ]
    return _split(f"tests:{path}", pytest, path, files, core)


def _split(name: str, pytest: list[str], path: str, files: list[str], core: bool) -> list[Step]:
    """Return the steps that divide the files of a directory over ``TEST_PARTS``."""
    parts = min(TEST_PARTS.get(path, 1), len(files))
    if parts < 2:
        return [Step(name, [*pytest, path], core)]
    return [
        Step(f"{name}:{part + 1}/{parts}", [*pytest, *files[part::parts]], core)
        for part in range(parts)
    ]


def build_steps() -> list[Step]:
    """Return the steps of the full tier.

    Each test directory has steps of its own. That lets them run in parallel,
    and it keeps equally named test modules of different packages apart.
    """
    pytest = [str(BIN / "pytest"), "-q", "--tb=short", "--no-header", "--disable-warnings"]
    # Parallel runs would overwrite each other's cache.
    pytest += ["-p", "no:cacheprovider"]
    generated = [Step("generated", [*pytest, GENERATED_TESTS], core=False)]
    return [
        Step("lint", [str(BIN / "ruff"), "check", "--quiet", "--output-format=concise", "."]),
        Step("imports", [sys.executable, "scripts/import_boundaries.py"]),
        Step("specs", [sys.executable, "scripts/spec_rules.py"]),
        Step("types", [sys.executable, "scripts/type_check.py"]),
        Step("contract", [sys.executable, "scripts/contract_snapshot.py", "--check"]),
        # First of the tests, because they take longest and mostly wait. The
        # empty -m undoes the deselection of integration tests in addopts.
        *_split(
            "integration",
            [*pytest, "-m", ""],
            INTEGRATION_TESTS,
            _test_files(INTEGRATION_TESTS),
            core=False,
        ),
        *(generated if _test_files(GENERATED_TESTS) else []),
        *(step for path in _testpaths() for step in _test_steps(pytest, path)),
    ]


def _find_unlisted_tests() -> list[str]:
    """Return the test files that no entry of ``testpaths`` covers.

    Without this, the tests of a new package would silently never run.
    """
    listed = _testpaths()
    return [
        file
        for top in ("mimirheim", "mimirheim_helpers", "mimirheim_shared", "scripts", "tests")
        for file in _test_files(top)
        if not any(Path(file).is_relative_to(path) for path in listed)
    ]


def _run(step: Step) -> tuple[Step, int, str, float]:
    """Run one step and return it with its exit code, output and duration."""
    # The machine learning libraries start one thread per core. On the small
    # test data sets those threads mostly wait for each other: one thread takes
    # the pv_ml_learner tests from 27 to 4 seconds on a 20-core machine.
    env = {"OMP_NUM_THREADS": "1", "OPENBLAS_NUM_THREADS": "1", **os.environ}
    start = time.monotonic()
    result = subprocess.run(
        step.command,
        cwd=ROOT,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        errors="replace",
        check=False,
    )
    return step, result.returncode, result.stdout, time.monotonic() - start


def _shorten(output: str) -> str:
    """Return the part of a failed step's output that explains the failure."""
    lines = [line[:REPORT_LINE_WIDTH] for line in output.strip().splitlines()]
    # pytest prints its progress dots before the first of these headings.
    for index, line in enumerate(lines):
        if re.fullmatch(r"=+ (ERRORS|FAILURES) =+", line):
            lines = lines[index:]
            break
    omitted = len(lines) - REPORT_HEAD_LINES - REPORT_TAIL_LINES
    if omitted > 0:
        lines[REPORT_HEAD_LINES:-REPORT_TAIL_LINES] = [f"... {omitted} lines omitted ..."]
    return "\n".join(lines)


def main() -> int:
    """Run the selected tier and return the process exit code."""
    parser = argparse.ArgumentParser(description="Check whether a change is acceptable.")
    parser.add_argument("tier", nargs="?", choices=("core", "full"), default="full")
    tier = parser.parse_args().tier

    start = time.monotonic()
    shutil.rmtree(LOG_DIR, ignore_errors=True)
    steps = [step for step in build_steps() if step.core or tier == "full"]
    reports: list[str] = []

    unlisted = _find_unlisted_tests()
    if unlisted:
        reports.append(
            "--- test files outside testpaths in pyproject.toml, so they never run\n"
            + "\n".join(unlisted)
        )

    # One more than the cores, because the integration step mostly waits.
    workers = min(MAX_PARALLEL, (os.process_cpu_count() or 1) + 1)
    with ThreadPoolExecutor(workers) as pool:
        for future in as_completed([pool.submit(_run, step) for step in steps]):
            step, code, output, seconds = future.result()
            print(f"{'FAIL' if code else 'ok  '} {step.name} {seconds:.1f}s", flush=True)
            if code:
                LOG_DIR.mkdir(exist_ok=True)
                log = LOG_DIR / (re.sub(r"[^\w.-]", "_", step.name) + ".log")
                log.write_text(output, encoding="utf-8")
                reports.append(
                    f"--- {step.name} (exit code {code}, full output: {log.relative_to(ROOT)})\n"
                    + _shorten(output)
                )

    for report in reports:
        print(f"\n{report}")
    verdict = "FAILED" if reports else "passed"
    print(f"{tier} check {verdict} in {time.monotonic() - start:.1f}s")
    return 1 if reports else 0


if __name__ == "__main__":
    sys.exit(main())
