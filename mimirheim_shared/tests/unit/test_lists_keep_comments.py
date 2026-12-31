"""Tests for the comments in and after a list when a configuration is saved.

They go through ``handle_validate_and_write``, as a request does, and look at
the text of the file. The settings in the file must always be the ones that were
submitted, whatever happens to a comment.
"""

from pathlib import Path
from typing import Any

import pytest
import yaml
from mimirheim_shared.config_service import (
    ValidateAndWriteRequest,
    ValidateAndWriteResult,
    handle_validate_and_write,
)
from pydantic import BaseModel, ConfigDict


class _Segment(BaseModel):
    model_config = ConfigDict(extra="forbid")

    power: float
    efficiency: float = 1.0
    stages: list[float] = []


class _Battery(BaseModel):
    model_config = ConfigDict(extra="forbid")

    capacity: float = 5.0
    segments: list[_Segment] = []
    note: str = "none"


class _Config(BaseModel):
    model_config = ConfigDict(extra="forbid")

    prices: list[str | None] = []
    stages: list[float] = []
    batteries: dict[str, _Battery] = {}
    limit: float = 1.0


_PRICES = """\
# Our sources
prices:  # in this order
# The best one
- a/b  # paid
# The free one
- c/d  # since May

# About the limit
limit: 5.0
# The end
"""

_BATTERIES = """\
batteries:
  main:
    segments:
    # Slow
    - power: 1.0  # measured
      # From the manual
      efficiency: 0.9
      stages: []
    # Fast
    - power: 3.0
      efficiency: 0.8  # guess
      stages: []
    # What we know about it
    note: old
    capacity: 5.0
# About the limit
limit: 5.0
"""


@pytest.fixture
def path(tmp_path: Path) -> Path:
    return tmp_path / "config.yaml"


def _save(path: Path, text: str, values: dict[str, Any]) -> str:
    """Save ``values`` over a file with ``text``. Return the new text."""
    path.write_text(text)
    payload = ValidateAndWriteRequest(request_id="r", values=values).model_dump_json().encode()
    result = ValidateAndWriteResult.model_validate_json(handle_validate_and_write(payload, path, _Config))
    assert result.success, result.errors
    return path.read_text()


def _segments(*segments: tuple[float, float]) -> dict[str, Any]:
    return {"batteries": {"main": {"segments": [{"power": p, "efficiency": e} for p, e in segments]}}}


def test_an_unchanged_list_keeps_every_comment(path: Path) -> None:
    assert _save(path, _PRICES, {"prices": ["a/b", "c/d"], "limit": 5}) == _PRICES


def test_an_unchanged_list_of_sections_keeps_every_comment(path: Path) -> None:
    assert _save(path, _BATTERIES, _segments((1, 0.9), (3, 0.8))) == _BATTERIES


@pytest.mark.parametrize(
    "stages",
    [
        "stages: [1, 2]  # both",
        "stages:\n- 1  # low\n- 2  # high",
        "stages:\n  # low\n  - 1\n  - 2",
    ],
)
def test_whole_numbers_become_decimal_and_the_comments_stay(path: Path, stages: str) -> None:
    text = _save(path, f"{stages}\n# About the limit\nlimit: 5.0\n", {"stages": [1, 2]})

    assert [type(value) for value in yaml.safe_load(text)["stages"]] == [float, float]
    assert text.endswith("# About the limit\nlimit: 5.0\n")
    assert text.count("#") == stages.count("#") + 1


def test_an_added_entry_comes_after_the_others(path: Path) -> None:
    text = _save(path, _PRICES, {"prices": ["a/b", "c/d", "e/f"]})
    assert text == _PRICES.replace("# since May\n", "# since May\n- e/f\n")


def test_the_comments_of_a_removed_entry_go_except_the_ones_above_it(path: Path) -> None:
    text = _save(path, _PRICES, {"prices": ["c/d"]})
    assert text == _PRICES.replace("- a/b  # paid\n", "")

    text = _save(path, _PRICES, {"prices": ["a/b"]})
    assert text == _PRICES.replace("- c/d  # since May\n", "")


def test_a_changed_entry_keeps_its_comments(path: Path) -> None:
    text = _save(path, _PRICES, {"prices": ["a/b", "x y: z"]})
    assert text == _PRICES.replace("c/d ", "'x y: z' ")

    text = _save(path, _BATTERIES, _segments((1, 0.9), (3, 0.7)))
    assert text == _BATTERIES.replace("0.8", "0.7")


def test_entries_that_change_places_take_their_comments(path: Path) -> None:
    text = _save(path, _PRICES, {"prices": ["c/d", "a/b"]})
    assert "# The free one\n- c/d  # since May\n" in text
    assert "# The best one\n- a/b  # paid\n" in text
    assert "# About the limit\nlimit: 5.0\n# The end\n" in text


def test_a_removed_and_a_new_entry_do_not_exchange_comments(path: Path) -> None:
    text = _save(path, _BATTERIES, _segments((3, 0.8), (7, 0.5), (9, 0.4)))
    assert "measured" not in text
    assert "From the manual" not in text
    assert "    # Fast\n    - power: 3.0\n      efficiency: 0.8  # guess\n" in text
    assert "    # What we know about it\n    note: old\n" in text


def test_a_missing_setting_comes_before_the_comment_that_follows(path: Path) -> None:
    """The page sends the defaults too. The comment about what follows must stay below them."""
    text = """\
batteries:
  main:
    segments:
    - power: 1.0  # measured
    # Fast
    - power: 3.0
# About the limit
limit: 5.0
"""
    values = _segments((1, 1), (3, 1))
    values["batteries"]["main"] |= {"note": "new", "capacity": 6}

    assert _save(path, text, values) == """\
batteries:
  main:
    segments:
    - power: 1.0  # measured
      efficiency: 1.0
      stages: []
    # Fast
    - power: 3.0
      efficiency: 1.0
      stages: []
    note: new
    capacity: 6.0
# About the limit
limit: 5.0
"""


@pytest.mark.parametrize("prices", [[], ["n/w"], ["c/d", "x", "a/b", "y"], [None, "a/b"], ["yes", "0o7", "1", "#", ""]])
@pytest.mark.parametrize(
    "text",
    [
        _PRICES,
        "prices: [a/b, c/d]  # both\n\n# About the limit\nlimit: 5.0\n",
        "prices: [a/b,  # one\n  c/d]\n# About the limit\nlimit: 5.0\n",
        "prices:\n  -   a/b\n  - |\n    c/d\n\n# About the limit\nlimit: 5.0\n",
        'prices:\n- "a/b"\n- # odd\n  c/d\n# About the limit\nlimit: 5.0\n',
    ],
)
def test_any_other_list_gets_the_submitted_entries_and_keeps_what_follows(
    path: Path, text: str, prices: list[str | None]
) -> None:
    result = _save(path, text, {"prices": prices})

    assert yaml.safe_load(result) == {"prices": prices, "limit": 5.0}
    assert "\n# About the limit\nlimit: 5.0\n" in result


def test_a_list_that_is_used_twice_is_changed_in_one_place(path: Path) -> None:
    text = "batteries:\n  a:\n    segments: &both\n    - power: 1.0  # x\n  b:\n    segments: *both\n"
    segments = [{"power": 2.0, "efficiency": 1.0, "stages": []}]

    result = yaml.safe_load(_save(path, text, {"batteries": {"a": {}, "b": {"segments": segments}}}))

    assert result["batteries"] == {"a": {"segments": [{"power": 1.0}]}, "b": {"segments": segments}}
