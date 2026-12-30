"""Shared setup for the tests of the scripts.

The source tree is written here instead of copied from the repository. With a copy, a
mistake in the real sources would also fail these tests and be reported twice.
"""

import sys
from pathlib import Path

import pytest

# The scripts import each other by name, as they do when one of them is run.
sys.path.insert(0, str(Path(__file__).parents[1]))

# Each accepted import that scripts/import_boundaries.py records as an exception.
_ACCEPTED = {
    "mimirheim/config/schema.py": "import helper_common.topics as topics\n",
    "mimirheim/core/control_arbitration.py": "from mimirheim.devices.derating import line\n",
    "mimirheim/core/model_builder.py": (
        "from mimirheim.devices.contract import Device\nfrom mimirheim.devices.grid import Grid\n"
        "from mimirheim.devices.registry import DEVICE_CLASSES\n"
    ),
    "mimirheim/core/objective.py": "from mimirheim.devices.grid import Grid\n",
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
