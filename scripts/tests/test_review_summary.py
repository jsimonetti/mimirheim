"""Tests for scripts/review_summary.py, on a small git repository."""

import subprocess
from pathlib import Path

import contract_snapshot
import pytest
import review_summary


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Return a repository with a base commit, of which the contract is up to date."""
    monkeypatch.setattr(review_summary, "ROOT", tmp_path)
    contract = contract_snapshot.Contract([], {})
    monkeypatch.setattr(contract_snapshot, "read_contract", lambda: contract)
    monkeypatch.setattr(contract_snapshot, "compare", lambda files: "")
    _git(tmp_path, "init", "--quiet", "--initial-branch=main")
    for path in (
        "docs/contract/topics.txt",
        "tests/scenarios/flat/golden.json",
        "tests/validator/rules/grid.py",
        "mimirheim/devices/specs/heating.md",
        "mimirheim/core/objective.py",
        "scripts/import_boundaries.py",
        "scripts/type_baseline.txt",
    ):
        _write(tmp_path, path, "old line\n")
    _commit(tmp_path)
    _git(tmp_path, "tag", "base")
    _git(tmp_path, "switch", "--quiet", "--create", "change")
    return tmp_path


def _git(repo: Path, *arguments: str) -> None:
    identity = ["-c", "user.name=test", "-c", "user.email=test@example.invalid"]
    subprocess.run(["git", *identity, *arguments], cwd=repo, check=True)


def _write(repo: Path, path: str, text: str) -> None:
    file = repo / path
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_text(text)


def _commit(repo: Path) -> None:
    _git(repo, "add", "--all")
    _git(repo, "commit", "--quiet", "--no-verify", "--message=test")


def test_each_kind_of_change_is_listed(repo: Path) -> None:
    _write(repo, "docs/contract/topics.txt", "new line\n")
    _write(repo, "tests/scenarios/added/golden.json", "{}\n")
    _write(repo, "mimirheim/devices/specs/heating.md", "new rule\n")
    (repo / "tests/validator/rules/grid.py").unlink()
    _write(repo, "mimirheim/core/objective.py", "new line\n")
    _commit(repo)

    summary = review_summary.build_summary("main", "change")
    assert "### Public contract" in summary
    assert "\n-old line\n+new line" in summary
    assert "<code>tests/scenarios/added/golden.json</code> added" in summary
    assert "<code>tests/validator/rules/grid.py</code> deleted" in summary
    assert "<code>mimirheim/devices/specs/heating.md</code> changed" in summary
    assert "objective" not in summary


def test_a_change_without_any_of_these_says_so(repo: Path) -> None:
    _write(repo, "mimirheim/core/objective.py", "new line\n")
    _commit(repo)
    assert "None: no spec" in review_summary.build_summary("main", "change")


def test_a_relaxed_check_is_listed_with_its_diff(repo: Path) -> None:
    _write(repo, "scripts/type_baseline.txt", "old line\naccepted error\n")
    _write(repo, "scripts/import_boundaries.py", "old line\nnew exception\n")
    _commit(repo)
    summary = review_summary.build_summary("main", "change")
    assert "### Relaxed checks" in summary
    assert "<code>scripts/type_baseline.txt</code> changed" in summary
    assert "\n+accepted error" in summary
    assert "\n+new exception" in summary


def test_a_fixed_type_error_is_not_listed(repo: Path) -> None:
    _write(repo, "scripts/type_baseline.txt", "")
    _commit(repo)
    assert "None: no spec" in review_summary.build_summary("main", "change")


def test_commits_that_reached_the_target_branch_later_are_not_listed(repo: Path) -> None:
    _write(repo, "mimirheim/core/objective.py", "new line\n")
    _commit(repo)
    _git(repo, "switch", "--quiet", "main")
    _write(repo, "tests/scenarios/flat/golden.json", "changed on main\n")
    _commit(repo)
    assert "None: no spec" in review_summary.build_summary("main", "change")


def test_a_contract_change_without_a_new_snapshot_is_reported(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(contract_snapshot, "compare", lambda files: "-old topic\n+new topic")
    summary = review_summary.build_summary("base", "change")
    assert "was not updated" in summary
    assert "-old topic\n+new topic" in summary


def test_a_program_that_does_not_start_is_reported(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def _fail() -> None:
        raise ImportError("broken")

    monkeypatch.setattr(contract_snapshot, "read_contract", _fail)
    assert "could not be read" in review_summary.build_summary("base", "change")


def test_names_and_contents_cannot_add_markup(repo: Path) -> None:
    name = "tests/scenarios/$(touch x)`[a](http:b)\n# <img src=x>/golden.json"
    _write(repo, name.replace("http:b", "b"), "{}\n")
    _write(repo, "docs/contract/topics.txt", "</pre>\n\n# heading <b>\n")
    _commit(repo)
    summary = review_summary.build_summary("base", "change")
    assert "<img" not in summary
    assert "`[a]" not in summary
    assert "\n# " not in summary
    assert summary.count("</pre>") == 1
    assert "&lt;/pre&gt;" in summary


def test_a_long_summary_is_shortened_for_a_comment(repo: Path) -> None:
    _write(repo, "docs/contract/topics.txt", "a topic with a long name\n" * 300)
    _commit(repo)
    full = review_summary.build_summary("base", "change")
    limit = len(full) - 1
    short = review_summary.build_comment("base", "change", limit)
    assert len(short) <= limit
    assert "<code>docs/contract/topics.txt</code> changed" in short
    assert "more lines" in short
    assert review_summary.build_comment("base", "change", len(full)) == full


def test_a_comment_that_cannot_hold_the_list_refers_to_the_job(repo: Path) -> None:
    for number in range(50):
        _write(repo, f"tests/scenarios/case_{number}/golden.json", "{}\n")
    _commit(repo)
    comment = review_summary.build_comment("base", "change", 500)
    assert len(comment) <= 500
    assert comment.startswith(review_summary.TITLE)
    assert "too long for a comment" in comment


def test_an_option_is_not_accepted_as_a_commit(repo: Path) -> None:
    with pytest.raises(subprocess.CalledProcessError):
        review_summary.build_summary("--output=x", "change")
    assert not (repo / "x").exists()
