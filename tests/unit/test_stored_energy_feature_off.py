"""Feature-off byte identity for the stored grid energy tax refund.

A configuration that does not enable the refund must serialize exactly as it
did before the feature existed: golden-file JSON, the Python dump, every MQTT
payload (schedule, current, per-device, status summary) and both debug dump
files. The expected bytes in ``fixtures/stored_energy_off/`` were produced by
running ``_feature_off_snapshot.serialize_all`` against upstream f3f56aa, the
commit this feature branches from. Outputs that involve no solver are compared
byte for byte; solver-derived ones keep exact keys, order and types, with
floats rounded to 6 decimals so a different CBC build cannot fail the test.
"""

import json
from pathlib import Path
from typing import Any

import pytest

from tests.unit import _feature_off_snapshot

_SNAPSHOTS = Path(__file__).parent / "fixtures" / "stored_energy_off"


@pytest.fixture(scope="module")
def current(tmp_path_factory: pytest.TempPathFactory) -> dict[str, str]:
    return _feature_off_snapshot.serialize_all(tmp_path_factory.mktemp("dump"))


def test_snapshot_set_is_complete(current: dict[str, str]) -> None:
    assert sorted(current) == sorted(p.name for p in _SNAPSHOTS.iterdir())


def _rounded(value: Any) -> Any:
    """Round every float in a parsed JSON value, keeping keys and their order."""
    if isinstance(value, float):
        return round(value, 6) + 0.0
    if isinstance(value, dict):
        return {k: _rounded(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_rounded(v) for v in value]
    return value


def _solver_tolerant(name: str, text: str) -> Any:
    """Parse a solver-derived snapshot, with floats rounded to 6 decimals.

    Key names, key order, types and structure must still match exactly; only
    float residuals a different CBC build could produce are absorbed.
    """
    if name.endswith(".txt"):
        lines = []
        for line in text.split("\n"):
            topic, _, payload = line.partition("\t")
            try:
                lines.append((topic, json.dumps(_rounded(json.loads(payload)))))
            except json.JSONDecodeError:
                lines.append((topic, payload))
        return lines
    return json.dumps(_rounded(json.loads(text)), indent=2)


@pytest.mark.parametrize("name", sorted(p.name for p in _SNAPSHOTS.iterdir()))
def test_feature_off_serialization_is_unchanged(current: dict[str, str], name: str) -> None:
    expected = (_SNAPSHOTS / name).read_text()
    if name.startswith("hand_") or name == "dump_input.json":
        # No solver involved: byte for byte.
        assert current[name] == expected
    else:
        assert _solver_tolerant(name, current[name]) == _solver_tolerant(name, expected)
