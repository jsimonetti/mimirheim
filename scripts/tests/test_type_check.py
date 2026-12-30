"""Tests for scripts/type_check.py, run through its main function.

They use the mypy settings of the real pyproject.toml on a one-file package. All
tests share one repository and one process, so mypy starts and builds its cache
only once. The tests of scripts/check.py run the script as a separate process.
"""

import contextlib
import io
import runpy
import shutil
import sys
from pathlib import Path
from typing import NamedTuple

import pytest

_SCRIPTS = Path(__file__).parents[1]

_CLEAN = "def double(x: int) -> int:\n    return 2 * x\n"
_KNOWN = 'def known() -> None:\n    double("a")\n'
_KNOWN_ENTRY = (
    "mimirheim/a.py :: known :: arg-type :: "
    'Argument 1 to "double" has incompatible type "str"; expected "int" :: double("a")'
)


@pytest.fixture(scope="module")
def shared_repo(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Return a repository that keeps its mypy cache between tests."""
    root = tmp_path_factory.mktemp("repo")
    (root / "scripts").mkdir()
    shutil.copy(_SCRIPTS / "type_check.py", root / "scripts")
    shutil.copy(_SCRIPTS.parent / "pyproject.toml", root)
    for package in ("mimirheim", "mimirheim_shared/mimirheim_shared"):
        (root / package).mkdir(parents=True)
        (root / package / "__init__.py").touch()
    return root


@pytest.fixture
def repo(shared_repo: Path) -> Path:
    """Return the repository with one known error that is in the baseline."""
    _write(shared_repo, _CLEAN + _KNOWN)
    _baseline(shared_repo).write_text(f"# A comment.\n{_KNOWN_ENTRY}\n")
    return shared_repo


def _write(repo: Path, source: str) -> None:
    (repo / "mimirheim" / "a.py").write_text(source)


def _baseline(repo: Path) -> Path:
    return repo / "scripts" / "type_baseline.txt"


class _Result(NamedTuple):
    returncode: object
    stdout: str


def _run(repo: Path, *args: str) -> _Result:
    script = str(repo / "scripts" / "type_check.py")
    output = io.StringIO()
    with pytest.MonkeyPatch.context() as patch, contextlib.redirect_stdout(output):
        patch.setattr(sys, "argv", [script, *args])
        with pytest.raises(SystemExit) as stopped:
            runpy.run_path(script, run_name="__main__")
    return _Result(stopped.value.code, output.getvalue())


def test_a_known_error_passes_wherever_it_moves_in_its_function(repo: Path) -> None:
    result = _run(repo)
    assert result.returncode == 0, result.stdout
    assert result.stdout == ""

    _write(repo, "import os\n\nHOME = os.sep\n" + _CLEAN + _KNOWN.replace("\n    ", "\n    print()\n    "))
    result = _run(repo)
    assert result.returncode == 0, result.stdout


def test_a_line_number_inside_a_message_does_not_matter(repo: Path) -> None:
    source = "def twice() -> None:\n    x: int = 1\n    x: int = 2\n    print(x)\n"
    _baseline(repo).write_text(
        'mimirheim/a.py :: twice :: no-redef :: Name "x" already defined on line N :: x: int = 2\n'
    )
    for blank_lines in ("", "\n\n"):
        _write(repo, blank_lines + source)
        result = _run(repo)
        assert result.returncode == 0, result.stdout


def test_a_new_error_fails_and_is_the_only_one_reported(repo: Path) -> None:
    _write(repo, _CLEAN + _KNOWN + "def new() -> int:\n    return None\n")
    result = _run(repo)
    assert result.returncode == 1
    assert "mimirheim/a.py:6: " in result.stdout
    assert "[return-value]" in result.stdout
    assert "arg-type" not in result.stdout


def test_a_second_copy_of_a_known_error_fails(repo: Path) -> None:
    _write(repo, _CLEAN + _KNOWN + '    double("a")\n')
    result = _run(repo)
    assert result.returncode == 1
    assert "mimirheim/a.py:" in result.stdout


def test_a_known_error_does_not_make_room_in_another_function(repo: Path) -> None:
    _write(repo, _CLEAN + _KNOWN.replace("known", "other"))
    result = _run(repo)
    assert result.returncode == 1
    assert "mimirheim/a.py:4: " in result.stdout


def test_an_unannotated_function_fails(repo: Path) -> None:
    nothing = "def f():\n    pass\n"
    parameter = "def g(x) -> None:\n    pass\n"
    result_type = "def h(x: int):\n    pass\n"
    _write(repo, _CLEAN + _KNOWN + nothing + parameter + result_type)
    result = _run(repo)
    assert result.returncode == 1
    reported = [line.split(": ")[0] for line in result.stdout.splitlines()]
    assert reported == ["mimirheim/a.py:5", "mimirheim/a.py:7", "mimirheim/a.py:9"]
    assert result.stdout.count("[no-untyped-def]") == 3


def test_a_fixed_error_must_be_pruned(repo: Path) -> None:
    _write(repo, _CLEAN)
    result = _run(repo)
    assert result.returncode == 1
    assert _KNOWN_ENTRY in result.stdout
    assert "--prune" in result.stdout

    assert _run(repo, "--prune").returncode == 0
    assert _baseline(repo).read_text() == "# A comment.\n"
    assert _run(repo).returncode == 0


def test_pruning_never_adds_an_error(repo: Path) -> None:
    _write(repo, _CLEAN + "def new() -> int:\n    return None\n")
    result = _run(repo, "--prune")
    assert result.returncode == 1
    assert "[return-value]" in result.stdout
    assert _baseline(repo).read_text() == "# A comment.\n"


def test_a_file_that_mypy_cannot_parse_fails_and_keeps_the_baseline(repo: Path) -> None:
    before = _baseline(repo).read_text()
    _write(repo, "def broken(:\n")
    result = _run(repo, "--prune")
    assert result.returncode != 0
    assert "mimirheim/a.py" in result.stdout
    assert _baseline(repo).read_text() == before
