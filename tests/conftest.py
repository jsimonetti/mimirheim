"""pytest configuration and fixtures for the mimirheim test suite.

This module wires up the golden file scenario testing infrastructure and the
shared in-process MQTT broker fixture used by integration tests.

- ``--update-golden`` CLI flag: when set, each scenario test rewrites its
  ``golden.json`` if the outcome no longer matches it (see ``tests/golden.py``).
- ``--solver`` option: solves the households with the other solver.
- ``--seeds`` option: selects the households of ``tests/generated``.
- ``scenario_dir`` fixture: parameterised over all directories found under
  ``tests/scenarios/``.
- ``mqtt_broker`` fixture: starts an in-process amqtt broker on a free port and
  yields the broker URL. Used by integration tests to avoid depending on an
  external broker.

Usage:

    uv run pytest tests/scenarios/                  # assert against golden files
    uv run pytest tests/scenarios/ --update-golden  # update golden files

Input format:
    Each scenario directory must contain ``input.json`` (a serialised
    ``SolveBundle``) and ``config.yaml`` (a serialised ``MimirheimConfig``).
"""

from pathlib import Path

import asyncio
import socket

import pytest
from amqtt.broker import Broker

from mimirheim.config.schema import MimirheimConfig, SolverConfig

_SCENARIOS_DIR = Path(__file__).parent / "scenarios"


def _seeds(text: str) -> range:
    """Return the seeds in ``17`` or ``1000:3000``. The last one is not included."""
    first, _, end = text.partition(":")
    return range(int(first), int(end) if end else int(first) + 1)


def pytest_addoption(parser: pytest.Parser) -> None:
    """Register the --update-golden and --seeds options."""
    parser.addoption(
        "--seeds",
        type=_seeds,
        default=None,
        metavar="N or FIRST:END",
        help="Generated households to test, instead of the fixed set in tests/generated.",
    )
    parser.addoption(
        "--solver",
        choices=("cbc", "highs"),
        default="cbc",
        help="Solver for households that do not choose one. Temporary, like solver.backend.",
    )
    parser.addoption(
        "--update-golden",
        action="store_true",
        default=False,
        help="Rewrite the golden.json files that no longer match the outcome of their scenario.",
    )


def pytest_configure(config: pytest.Config) -> None:
    """Make the solver of ``--solver`` the default one."""
    SolverConfig.model_fields["backend"].default = config.getoption("--solver")
    SolverConfig.model_rebuild(force=True)
    MimirheimConfig.model_rebuild(force=True)


def _discover_scenarios() -> list[Path]:
    """Return a sorted list of all scenario directories that contain input.json."""
    if not _SCENARIOS_DIR.exists():
        return []
    return sorted(
        d for d in _SCENARIOS_DIR.iterdir()
        if d.is_dir() and (d / "input.json").exists()
    )


@pytest.fixture(params=_discover_scenarios(), ids=lambda p: p.name)
def scenario_dir(request: pytest.FixtureRequest) -> Path:
    """Yield the path to one scenario directory."""
    return request.param  # type: ignore[return-value]


# ---------------------------------------------------------------------------
# Integration test fixtures
# ---------------------------------------------------------------------------


def _free_port() -> int:
    """Return a local TCP port that is not in use.

    A fixed port would make two test runs on the same machine fail each other.
    """
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


@pytest.fixture
async def mqtt_broker() -> object:
    """Start an in-process amqtt broker on a free port, yield its URL, stop on teardown.

    The broker is configured with anonymous authentication and no persistence.
    All integration tests that require MQTT connectivity should receive this
    fixture.

    Yields:
        The broker URL string, e.g. ``"mqtt://127.0.0.1:40123"``.
    """
    port = _free_port()
    config = {
        "listeners": {
            "default": {"type": "tcp", "bind": f"127.0.0.1:{port}"},
        },
    }
    broker = Broker(config)
    await broker.start()
    yield f"mqtt://127.0.0.1:{port}"
    # Best-effort shutdown. When a test fails before disconnecting its paho
    # clients, wait_closed() may not complete within the timeout window. We
    # suppress the TimeoutError because the broker is torn down along with the
    # test process regardless; letting the error propagate would mask the
    # original test failure.
    try:
        await asyncio.wait_for(broker.shutdown(), timeout=5.0)
    except (asyncio.TimeoutError, TimeoutError):
        pass

