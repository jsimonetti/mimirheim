"""Tests for scripts/check_preservation_ledger.py.

The tests run the command against a small document tree in a temporary
directory, and look at its exit code and printed output, because those are what
callers rely on. They call it in this process, which is much faster than starting
a new one. One test does start it as a script, against this repository, so that a
malformed ledger row fails the suite.

These tests do not judge whether an outcome in the ledger is correct.
"""

import contextlib
import importlib.util
import io
import subprocess
import sys
from pathlib import Path
from types import ModuleType
from unittest.mock import patch

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPT = REPO_ROOT / "scripts" / "check_preservation_ledger.py"

PLAN = """# Step 01

Intro.

## Goal

### Detail

```bash
# a shell comment, not a heading
```

## Risks

### Detail
"""

LEDGER = """# Ledger

## core

### plans/done/01_example.md

| Section | Outcome | Where or why |
|---|---|---|
| Step 01 | obsolete | Title only |
| Goal | in-code | `src/thing.py::def thing` |
| Goal > Detail | open | |
| Risks | adr | `docs/adr/0001-x.md` |
| Risks > Detail | ticket | 28 |

## details

### details/01_config.md

| Section | Outcome | Where or why |
|---|---|---|
| 1. Config | open | |
"""


def _tree(root: Path, plan: str = PLAN, ledger: str = LEDGER) -> Path:
    files = {
        "plans/done/01_example.md": plan,
        "details/01_config.md": "# 1. Config\n",
        "docs/preservation-ledger.md": ledger,
        "docs/adr/0001-x.md": "# ADR\n",
        "src/thing.py": "def thing():\n    pass\n",
    }
    for name, text in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    return root


def _load_script() -> ModuleType:
    spec = importlib.util.spec_from_file_location("check_preservation_ledger", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    # Dataclasses look up their own module here.
    with patch.dict(sys.modules, {spec.name: module}):
        spec.loader.exec_module(module)
    return module


_SCRIPT_MODULE = _load_script()


def _run(root: Path, *args: str) -> subprocess.CompletedProcess[str]:
    """Run the command as the command line does, and return what it gives."""
    command = [str(SCRIPT), "--root", str(root), *args]
    out, err = io.StringIO(), io.StringIO()
    with (
        patch.object(sys, "argv", command),
        contextlib.redirect_stdout(out),
        contextlib.redirect_stderr(err),
    ):
        try:
            code = _SCRIPT_MODULE.main()
        except SystemExit as stop:  # argparse ends the program for a wrong argument
            code = stop.code
    return subprocess.CompletedProcess(command, code, out.getvalue(), err.getvalue())


def test_ledger_with_a_row_for_every_section_passes_and_counts_open_rows(tmp_path: Path) -> None:
    result = _run(_tree(tmp_path))
    assert result.returncode == 0, result.stdout + result.stderr
    assert "core: 1 of 5 sections open" in result.stdout
    assert "details: 1 of 1 sections open" in result.stdout


def test_added_section_without_a_row_fails_and_is_named(tmp_path: Path) -> None:
    result = _run(_tree(tmp_path, plan=PLAN + "\n## New part\n"))
    assert result.returncode == 1
    assert "plans/done/01_example.md: no row for section 'New part'" in result.stdout


def test_renamed_section_fails_for_both_the_new_and_the_old_name(tmp_path: Path) -> None:
    result = _run(_tree(tmp_path, plan=PLAN.replace("## Risks", "## Dangers")))
    assert result.returncode == 1
    assert "no row for section 'Dangers > Detail'" in result.stdout
    assert "row for unknown section 'Risks > Detail'" in result.stdout


def test_document_without_any_row_fails(tmp_path: Path) -> None:
    root = _tree(tmp_path)
    (root / "plans" / "02_new.md").write_text("# New plan\n")
    result = _run(root)
    assert result.returncode == 1
    assert "plans/02_new.md: no row for section 'New plan'" in result.stdout


def test_added_section_of_a_recorded_document_outside_plans_fails(tmp_path: Path) -> None:
    root = _tree(tmp_path)
    (root / "details" / "01_config.md").write_text("# 1. Config\n\n## New part\n")
    result = _run(root)
    assert result.returncode == 1
    assert "details/01_config.md: no row for section 'New part'" in result.stdout


def test_rows_of_a_removed_document_stay_as_history(tmp_path: Path) -> None:
    closed = LEDGER.replace("| Goal > Detail | open | |", "| Goal > Detail | obsolete | Done |")
    root = _tree(tmp_path, ledger=closed)
    (root / "plans" / "done" / "01_example.md").unlink()
    result = _run(root)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "core: 0 of 5 sections open" in result.stdout


def test_document_removed_while_a_section_is_open_fails(tmp_path: Path) -> None:
    root = _tree(tmp_path)
    (root / "plans" / "done" / "01_example.md").unlink()
    result = _run(root)
    assert result.returncode == 1
    assert "plans/done/01_example.md: removed while section 'Goal > Detail' is open" in result.stdout
    assert "unknown section" not in result.stdout


def test_section_with_two_rows_fails(tmp_path: Path) -> None:
    row = "| Risks > Detail | ticket | 28 |\n"
    result = _run(_tree(tmp_path, ledger=LEDGER.replace(row, row * 2)))
    assert result.returncode == 1
    assert "2 rows for section 'Risks > Detail'" in result.stdout


def test_unknown_outcome_fails(tmp_path: Path) -> None:
    result = _run(_tree(tmp_path, ledger=LEDGER.replace("| obsolete |", "| done |")))
    assert result.returncode == 1
    assert "unknown outcome 'done'" in result.stdout


def test_outcome_without_location_or_reason_fails(tmp_path: Path) -> None:
    result = _run(_tree(tmp_path, ledger=LEDGER.replace("| Title only |", "| |")))
    assert result.returncode == 1
    assert "outcome 'obsolete' of 'Step 01' has no location or reason" in result.stdout


def test_group_option_lists_open_sections_of_that_group_only(tmp_path: Path) -> None:
    result = _run(_tree(tmp_path), "--group", "core")
    assert result.returncode == 0
    assert "open: plans/done/01_example.md: Goal > Detail" in result.stdout
    assert "details" not in result.stdout


def test_complete_option_fails_while_the_group_has_open_sections(tmp_path: Path) -> None:
    root = _tree(tmp_path)
    assert _run(root, "--group", "core", "--complete").returncode == 1
    closed = LEDGER.replace("| Goal > Detail | open | |", "| Goal > Detail | obsolete | Done |")
    (root / "docs" / "preservation-ledger.md").write_text(closed)
    assert _run(root, "--group", "core", "--complete").returncode == 0
    assert _run(root, "--complete").returncode == 1


def test_unknown_group_is_rejected(tmp_path: Path) -> None:
    result = _run(_tree(tmp_path), "--group", "cores", "--complete")
    assert result.returncode == 2
    assert "cores" in result.stderr


def test_locations_option_fails_when_a_named_location_is_gone(tmp_path: Path) -> None:
    root = _tree(tmp_path)
    assert _run(root, "--locations").returncode == 0
    (root / "src" / "thing.py").write_text("def other():\n    pass\n")
    (root / "docs" / "adr" / "0001-x.md").unlink()
    result = _run(root, "--locations")
    assert result.returncode == 1
    assert "'def thing' not found in src/thing.py" in result.stdout
    assert "no such file: docs/adr/0001-x.md" in result.stdout


def test_this_repository_has_a_row_for_every_section() -> None:
    result = subprocess.run(
        [sys.executable, str(SCRIPT), "--root", str(REPO_ROOT)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
