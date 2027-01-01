"""Measure how long the benchmark cases take to solve, and compare two measurements.

Usage::

    uv run python -m tests.benchmarks.run --output before.json
    uv run python -m tests.benchmarks.run --case 'combi*' --repeat 5
    uv run python -m tests.benchmarks.run --compare before.json after.json

Each case runs several times with one solver thread, so that the number of cores does
not count. The report has the time of every run, and for each call of the solver its
time, status, objective, proven bound and model size. The schedule of the last run is
checked against the rules in ``tests/validator``.

``--jobs`` solves several cases at the same time. That is quicker, but the cases then
share the memory and the clock speed of the processor, and may land on slower cores.
Use the same value, on an idle machine, for two reports that you compare.

``--export`` writes each model that the solver gets to an MPS file, which other solvers
can read. Such a file leaves out the constant part of the objective. The report has it
as ``constant``.

What this module does not do:
- It does not judge the times. They depend on the machine, so CI does not run it.
- It does not include the gain threshold and the control arbitration, which take no
  noticeable time.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import platform
import statistics
import subprocess
import time
from collections.abc import Sequence
from concurrent.futures import ProcessPoolExecutor
from fnmatch import fnmatch
from functools import partial
from importlib.metadata import version
from pathlib import Path
from typing import Any
from unittest.mock import patch

from mimirheim.core import model_builder
from mimirheim.core.highs_backend import HighsSolverBackend
from mimirheim.core.solver_backend import CBCSolverBackend
from tests.benchmarks.cases import CASES
from tests.solver_internals import solve_with_internals
from tests.validator import Case, validate

type Report = dict[str, Any]


def _recording_backend(solver: str, solves: list[Report], export: Path | None) -> Any:
    """Return a backend that adds a row to ``solves`` for each call of ``solve``.

    Args:
        solver: ``cbc`` or ``highs``.
        solves: Receives the rows.
        export: Start of the path of the MPS files, or None to write none.
    """

    base: Any = HighsSolverBackend if solver == "highs" else CBCSolverBackend

    class Recording(base):
        def solve(self, time_limit_seconds: float = 59.0, *, exact: bool = False) -> str:
            if export is not None:
                # python-mip only accepts a name that ends in .mps, and CBC adds .mps.gz.
                written = Path(f"{export}-{len(solves)}.mps")
                self._m.write(str(written))
                Path(f"{written}.mps.gz").rename(f"{written}.gz")
            started = time.perf_counter()
            status = super().solve(time_limit_seconds, exact=exact)
            seconds = time.perf_counter() - started
            columns, rows, integers, nonzeros = self.model_stats()
            solves.append(
                {
                    "seconds": seconds,
                    "status": status,
                    "objective": self._plan.objective if self._plan else None,
                    "bound": self._plan.bound if self._plan else None,
                    "constant": self._m.objective_const if solver == "cbc" else None,
                    "columns": columns,
                    "rows": rows,
                    "integers": integers,
                    "nonzeros": nonzeros,
                }
            )
            return status

    return Recording


def measure(
    name: str,
    *,
    repeat: int,
    threads: int,
    export_dir: Path | None = None,
    solver: str = "cbc",
) -> Report:
    """Solve one case ``repeat`` times.

    Args:
        name: Name of the case.
        repeat: Number of runs.
        threads: Value for ``solver.threads``.
        export_dir: Where to write the models, or None. They are written in a run of
            their own, which is not measured. Only for CBC.
        solver: ``cbc`` or ``highs``.

    Returns:
        ``case``, ``seconds`` with the time of each run, ``status``, ``objective``,
        ``violations`` of the schedule, and ``solves`` with the solver calls of the last
        run.
    """
    bundle, config = CASES[name]()
    settings = config.solver.model_copy(update={"threads": threads, "backend": solver})
    config = config.model_copy(update={"solver": settings})

    def run(export: Path | None = None) -> tuple[float, Case, list[Report]]:
        solves: list[Report] = []
        backend = _recording_backend(solver, solves, export)
        name_in_use = "HighsSolverBackend" if solver == "highs" else "CBCSolverBackend"
        with patch.object(model_builder, name_in_use, backend):
            started = time.perf_counter()
            result, internals = solve_with_internals(bundle, config)
            seconds = time.perf_counter() - started
        return seconds, Case(config, bundle, result, internals), solves

    if export_dir is not None:
        export_dir.mkdir(parents=True, exist_ok=True)
        run(export_dir / name)
    runs = [run() for _ in range(repeat)]
    _, case, solves = runs[-1]
    solved = bool(case.result.schedule)
    return {
        "case": name,
        "seconds": [seconds for seconds, _, _ in runs],
        "status": case.result.solve_status,
        "objective": case.result.objective_value if solved else None,
        "violations": [str(v) for v in validate(case)] if solved else ["There is no schedule."],
        "solves": solves,
    }


def percentile(values: Sequence[float], percent: float) -> float:
    """Return the smallest value that at least ``percent`` of the values do not exceed."""
    ordered = sorted(values)
    return ordered[max(0, math.ceil(percent / 100 * len(ordered)) - 1)]


def _typical(report: Report) -> dict[str, float]:
    """Return the median time of each case."""
    return {row["case"]: statistics.median(row["seconds"]) for row in report["rows"]}


def _summary(times: Sequence[float]) -> str:
    """Return one line about the times of all cases."""
    return (
        f"{len(times)} cases: median {percentile(times, 50):.2f} s, "
        f"95th percentile {percentile(times, 95):.2f} s, longest {max(times):.2f} s, "
        f"total {sum(times):.1f} s"
    )


def _gap(solve: Report) -> float | None:
    """Return how far the plan may be from the best one, as a share of its objective."""
    if solve["objective"] is None or not math.isfinite(solve["bound"]):
        return None
    largest = max(abs(solve["objective"]), abs(solve["bound"]), 1e-3)
    return abs(solve["objective"] - solve["bound"]) / largest


def _line(row: Report) -> str:
    """Return one line about one case."""
    solves = row["solves"]
    text = (
        f"{row['case']:<42} {statistics.median(row['seconds']):7.2f} s  {row['status']:<10} "
        f"{len(solves)} solves, {max(s['integers'] for s in solves):5d} integers"
    )
    gap = _gap(solves[-1])
    if row["status"] == "feasible" and gap is not None:
        text += f", up to {100 * gap:.1f}% from the best"
    return "\n".join([text, *(f"    breaks {violation}" for violation in row["violations"])])


def compare(before: Report, after: Report) -> str:
    """Return a table of the cases that both reports have.

    The objective of a better plan is lower. ``worse`` is the change as a share of the
    objective, so small changes near zero look large.
    """
    old, new = _typical(before), _typical(after)
    rows = {row["case"]: row for row in after["rows"]}
    shared = [row for row in before["rows"] if row["case"] in rows]
    if not shared:
        return "The reports have no case in common."
    lines = [f"{'case':<42} {'before':>9} {'after':>9} {'ratio':>8} {'worse':>8}"]
    for row in shared:
        name, other = row["case"], rows[row["case"]]
        text = f"{name:<42} {old[name]:7.2f} s {new[name]:7.2f} s {new[name] / old[name]:7.2f}x"
        if row["objective"] is not None and other["objective"] is not None:
            change = other["objective"] - row["objective"]
            text += f" {100 * change / max(abs(row['objective']), 1e-3):+7.2f}%"
        if row["status"] != other["status"]:
            text += f"  {row['status']} -> {other['status']}"
        if other["violations"]:
            text += f"  breaks {len(other['violations'])} rules"
        lines.append(text)
    names = [row["case"] for row in shared]
    lines.append(f"before  {_summary([old[name] for name in names])}")
    lines.append(f"after   {_summary([new[name] for name in names])}")
    return "\n".join(lines)


def _environment(arguments: argparse.Namespace) -> Report:
    """Return what the times depend on."""
    commit = subprocess.run(
        ["git", "describe", "--always", "--dirty"], capture_output=True, text=True, check=False
    )
    return {
        "commit": commit.stdout.strip(),
        "python": platform.python_version(),
        "machine": platform.machine(),
        "cores": os.cpu_count(),
        "mip": version("mip"),
        "cbcbox": version("cbcbox"),
        "highspy": version("highspy"),
        "solver": arguments.solver,
        "threads": arguments.threads,
        "jobs": arguments.jobs,
    }


def main(argv: Sequence[str] | None = None) -> int:
    """Run the command line, and return its exit code: 1 if a schedule breaks a rule."""
    parser = argparse.ArgumentParser(description="Measure the solve time of the benchmark cases.")
    parser.add_argument("--case", default="*", help="Pattern for the names of the cases.")
    parser.add_argument("--repeat", type=int, default=3, help="Runs of each case. Default 3.")
    parser.add_argument("--threads", type=int, default=1, help="Threads of the solver. Default 1.")
    parser.add_argument("--solver", choices=("cbc", "highs"), default="cbc")
    parser.add_argument("--jobs", type=int, default=1, help="Cases at the same time. Default 1.")
    parser.add_argument("--output", type=Path, help="Write the report to this JSON file.")
    parser.add_argument("--export", type=Path, help="Write the models to this directory.")
    parser.add_argument("--compare", type=Path, nargs=2, metavar=("BEFORE", "AFTER"))
    arguments = parser.parse_args(argv)

    if arguments.compare:
        before, after = (json.loads(path.read_text()) for path in arguments.compare)
        print(compare(before, after))
        return 0

    names = [name for name in CASES if fnmatch(name, arguments.case)]
    if not names:
        parser.error(f"no case matches {arguments.case!r}")
    if min(arguments.repeat, arguments.jobs) < 1:
        parser.error("--repeat and --jobs must be at least 1")
    if arguments.export and arguments.solver != "cbc":
        parser.error("--export needs --solver cbc")
    task = partial(
        measure,
        repeat=arguments.repeat,
        threads=arguments.threads,
        export_dir=arguments.export,
        solver=arguments.solver,
    )
    rows = []
    with ProcessPoolExecutor(arguments.jobs) as pool:
        for row in pool.map(task, names):
            print(_line(row), flush=True)
            rows.append(row)
    report = {"environment": _environment(arguments), "rows": rows}
    print(_summary(list(_typical(report).values())))
    if arguments.output:
        arguments.output.write_text(json.dumps(report, indent=1) + "\n")
    return 1 if any(row["violations"] for row in rows) else 0


if __name__ == "__main__":
    raise SystemExit(main())
