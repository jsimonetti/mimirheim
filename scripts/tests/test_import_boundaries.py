"""Tests for scripts/import_boundaries.py, run through its command line."""

import subprocess
import sys
from pathlib import Path

_CHECKER = Path(__file__).parents[1] / "import_boundaries.py"


def _check(root: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(_CHECKER), str(root)], capture_output=True, text=True, check=False
    )


def test_recorded_exceptions_are_accepted(tree: Path) -> None:
    result = _check(tree)
    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stdout == ""


def test_forbidden_imports_are_reported_with_file_and_rule(tree: Path) -> None:
    planted = [
        ("mimirheim/devices/x1.py", "from mimirheim.io.mqtt_client import M", "devices-not-io"),
        ("mimirheim/devices/x2.py", "import mimirheim.io.input_parser as p", "devices-not-io"),
        ("mimirheim/devices/x3.py", "from mimirheim import io", "devices-not-io"),
        ("mimirheim/devices/x4.py", "from ..io import mqtt_client", "devices-not-io"),
        ("mimirheim/devices/x5.py", "def f(): import mimirheim.io", "devices-not-io"),
        ("mimirheim/config/x1.py", "import mimirheim.core.bundle", "config-not-core-or-io"),
        ("mimirheim/config/x2.py", "from mimirheim.io import a, b", "config-not-core-or-io"),
        ("mimirheim/config/x3.py", "import helper_common.topics", "config-not-helpers"),
        ("mimirheim/core/x1.py", "from mimirheim.devices.pv import P", "core-not-devices"),
        ("mimirheim_helpers/reporter/reporter/x.py", "import mimirheim", "helpers-not-core"),
        ("mimirheim_helpers/common/helper_common/x.py", "from mimirheim.config import schema", "helpers-not-core"),
        ("mimirheim/config/x4.py", "from mimirheim.devices import pv", "config-not-devices"),
        ("mimirheim/core/bundle.py", "from mimirheim.config import schema", "bundle-standalone"),
        ("tests/validator/x1.py", "from mimirheim.devices.battery import B", "validator-independent"),
        ("tests/validator/x2.py", "from mimirheim.core import model_builder", "validator-independent"),
        ("tests/validator/x3.py", "from tests.validator_support import solve", "validator-independent"),
        ("tests/validator/x4.py", "from ..validator_support import solve", "validator-independent"),
        ("tests/validator/x5.py", "import mip", "validator-independent"),
        ("tests/validator/x6.py", "import importlib", "validator-independent"),
        ("tests/generated/households.py", "from mimirheim.devices import ev", "generator-independent"),
    ]
    (tree / "tests" / "generated").mkdir()
    for path, statement, _ in planted:
        # The leading comment puts the import on line 2.
        (tree / path).write_text(f"# planted\n{statement}\n")
    result = _check(tree)
    assert result.returncode == 1
    reported = [line.split(": ")[:2] for line in result.stdout.splitlines()]
    assert sorted(reported) == sorted([f"{path}:2", rule] for path, _, rule in planted)


def test_helper_tests_may_import_core_and_shared_is_not_core(tree: Path) -> None:
    helper = tree / "mimirheim_helpers" / "reporter"
    (helper / "tests" / "test_x.py").write_text("import mimirheim.core.bundle\n")
    (helper / "reporter" / "x.py").write_text("import mimirheim_shared.formspec\n")
    assert _check(tree).returncode == 0


def test_validator_may_import_itself_the_schema_and_the_bundle(tree: Path) -> None:
    (tree / "tests" / "validator" / "x.py").write_text(
        "import math\n"
        "from mimirheim.config.schema import BatteryConfig\n"
        "from mimirheim.core.bundle import SolveResult\n"
        "from tests.validator.engine import Case\n"
        "from .storage import steps\n"
    )
    result = _check(tree)
    assert result.returncode == 0, result.stdout


def test_an_exception_that_is_no_longer_needed_is_reported(tree: Path) -> None:
    readiness = tree / "mimirheim" / "core" / "readiness.py"
    readiness.write_text(readiness.read_text().replace("from mimirheim.devices.ev import", "from x import"))
    result = _check(tree)
    assert result.returncode == 1
    assert "mimirheim/core/readiness.py" in result.stdout
    assert "mimirheim.devices.ev" in result.stdout
    assert "remove" in result.stdout
