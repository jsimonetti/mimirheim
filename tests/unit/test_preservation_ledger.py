"""Tests for scripts/check_preservation_ledger.py.

The tests run the script as a subprocess against a small document tree in a
temporary directory, because its exit code and printed output are what callers
rely on. One test runs it against this repository, so that a section added to a
retired plan or to IMPLEMENTATION_DETAILS without a ledger row fails the suite.

These tests do not judge whether an outcome in the ledger is correct.
"""

import subprocess
import sys
from pathlib import Path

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

## implementation-details

### IMPLEMENTATION_DETAILS/01_config.md

| Section | Outcome | Where or why |
|---|---|---|
| 1. Config | open | |
"""


def _tree(root: Path, plan: str = PLAN, ledger: str = LEDGER) -> Path:
    files = {
        "plans/done/01_example.md": plan,
        "IMPLEMENTATION_DETAILS/01_config.md": "# 1. Config\n",
        "docs/preservation-ledger.md": ledger,
        "docs/adr/0001-x.md": "# ADR\n",
        "src/thing.py": "def thing():\n    pass\n",
    }
    for name, text in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    return root


def _run(root: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(SCRIPT), "--root", str(root), *args],
        capture_output=True,
        text=True,
        check=False,
    )


def test_ledger_with_a_row_for_every_section_passes_and_counts_open_rows(tmp_path: Path) -> None:
    result = _run(_tree(tmp_path))
    assert result.returncode == 0, result.stdout + result.stderr
    assert "core: 1 of 5 sections open" in result.stdout
    assert "implementation-details: 1 of 1 sections open" in result.stdout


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
    assert "IMPLEMENTATION_DETAILS" not in result.stdout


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
    result = _run(REPO_ROOT)
    assert result.returncode == 0, result.stdout + result.stderr
