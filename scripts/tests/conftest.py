"""Shared setup for the tests of the scripts.

The source tree is written here instead of copied from the repository. With a copy, a
mistake in the real sources would also fail these tests and be reported twice.
"""

import os
import shutil
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path

import pytest

# The scripts import each other by name, as they do when one of them is run.
sys.path.insert(0, str(Path(__file__).parents[1]))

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

# Each accepted import that scripts/import_boundaries.py records as an exception.
_ACCEPTED = {
    "mimirheim/config/schema.py": "import helper_common.topics as topics\n",
    "mimirheim/core/model_builder.py": (
        "from mimirheim.devices.contract import Device\nfrom mimirheim.devices.grid import Grid\n"
        "from mimirheim.devices.registry import DEVICE_CLASSES\n"
    ),
    "mimirheim/core/objective.py": (
        "from mimirheim.devices.contract import Device\nfrom mimirheim.devices.grid import Grid\n"
    ),
    "mimirheim/core/readiness.py": "from mimirheim.devices.ev import limit\n",
    "tests/validator/engine.py": "import importlib\n",
}


@pytest.fixture
def tree(tmp_path: Path) -> Path:
    """Return a small source tree that satisfies every import boundary."""
    for name in (
        "mimirheim/devices",
        "mimirheim_helpers/common/helper_common",
        "mimirheim_helpers/reporter/reporter",
        "mimirheim_helpers/reporter/tests",
    ):
        (tmp_path / name).mkdir(parents=True)
    for path, source in _ACCEPTED.items():
        file = tmp_path / path
        file.parent.mkdir(parents=True, exist_ok=True)
        # The noqa keeps lint quiet about names this stub never uses.
        file.write_text("# ruff: noqa: F401\n" + source)
    return tmp_path


@pytest.fixture
def repo(tree: Path) -> Path:
    """Return a small repository in which every check passes.

    It holds copies of the real scripts, stub sources and a few trivial tests, so
    a run takes about a second and the real suite does not run itself.
    """
    shutil.copytree(_SCRIPTS, tree / "scripts", ignore=shutil.ignore_patterns("__pycache__", "tests"))
    (tree / "pyproject.toml").write_text(_PYPROJECT)
    (tree / "scripts" / "type_baseline.txt").write_text("")
    # The real one runs mimirheim, which the stub sources do not contain.
    (tree / "scripts" / "contract_snapshot.py").write_text("")
    for tests in ("tests", "mimirheim_helpers/reporter/tests"):
        (tree / tests).mkdir(exist_ok=True)
        (tree / tests / "test_ok.py").write_text("def test_ok():\n    assert True\n")
    broker = tree / "tests" / "integration" / "test_broker.py"
    broker.parent.mkdir()
    broker.write_text(
        "import pytest\n\n\n@pytest.mark.integration\ndef test_broker():\n    assert True\n"
    )
    return tree


@pytest.fixture
def check(repo: Path) -> Callable[..., subprocess.CompletedProcess[str]]:
    """Return a function that runs the check command of ``repo`` with the given arguments."""

    # The tests in ``repo`` need no plugins, and loading those of this environment
    # takes most of the time of a run.
    environment = os.environ | {"PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1"}

    def run(*args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, str(repo / "scripts" / "check.py"), *args],
            capture_output=True,
            text=True,
            check=False,
            env=environment,
        )

    return run
