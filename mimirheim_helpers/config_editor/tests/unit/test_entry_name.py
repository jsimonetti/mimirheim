"""Tests for ``static/entry-name.js``, the names that the scripts of the page make.

They run the file with node, and are skipped if it is not installed. The rest of
the JavaScript of the page needs a browser and has no test here.
"""

import json
import shutil
import subprocess
from pathlib import Path
from typing import Any

import config_editor
import pytest
from config_editor.field_name import encode_part

_SCRIPT = Path(config_editor.__file__).parent / "static" / "entry-name.js"


def _run(expression: str, argument: Any) -> Any:
    """Return the value of a JavaScript expression, in which ``input`` is the argument."""
    node = shutil.which("node")
    if node is None:
        pytest.skip("node not installed")
    code = f"{_SCRIPT.read_text()}\nvar input = {json.dumps(argument)};\nconsole.log(JSON.stringify({expression}));"
    result = subprocess.run([node, "-e", code], capture_output=True, text=True, timeout=20)
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def test_the_page_escapes_a_name_as_the_server_does() -> None:
    names = [*map(chr, range(0x20, 0x250)), "rest.a", "50%2E", "\u5bb6", "\U0001f600", ""]
    assert _run("input.map(entryName.encode)", names) == [encode_part(name) for name in names]
    assert _run("input.map(entryName.encode).map(entryName.decode)", names) == names


@pytest.mark.parametrize(
    ("numbers", "expected"),
    [
        ([], "0"),
        (["0", "1"], "2"),
        # The first row was removed. The number of rows is 2, and row 2 is there.
        (["1", "2"], "3"),
        (["0", "9", "10"], "11"),
        # Rows that changed places change numbers, but the page can have any order.
        (["3", "1"], "4"),
    ],
)
def test_a_new_row_gets_a_number_after_all_others(numbers: list[str], expected: str) -> None:
    assert _run("entryName.nextNumber(input)", numbers) == expected
