"""List the changes in a pull request that need the maintainer's attention.

ADR-0001, "Maintainer approval", names four kinds: behaviour specs, golden
scenarios, the rules that validate schedules, and the public contract. The list
also shows checks that may have been relaxed: every change to the import rules,
and type errors added to the baseline. CI runs this script for every pull
request, adds its output to the job summary, and puts it in a comment on the
pull request::

    uv run python scripts/review_summary.py BASE HEAD [--comment FILE]

BASE is a commit on the target branch and HEAD the last commit of the pull
request. Changes are counted from their merge base, so commits that reached the
target branch in the meantime are not listed.

The list informs and does not block: the exit code is 0 whatever it contains.

What this script does not do:
- It does not decide whether a change is acceptable. ``scripts/check.py`` and
  the maintainer do.
- It does not list a new ``# type: ignore`` or ``# noqa``.
- It does not trust the pull request. File names and contents are escaped before
  they go into the summary, and are never part of a shell command.
"""

from __future__ import annotations

import argparse
import html
import os
import re
import subprocess
import sys
import traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

# A pattern matches from the start of the path, relative to the repository root.
# The workflow finds its earlier comment by this first line.
TITLE = "## Changes that need the maintainer's attention"
CONTRACT = "Public contract"
RELAXED = "Relaxed checks"
TYPE_BASELINE = "scripts/type_baseline.txt"
KINDS = {
    "Behaviour specs": r"(.*/)?specs/|(.*/)?spec\.md$",
    "Golden scenarios": r"tests/scenarios/",
    "Validator rules": r"tests/validator/",
    CONTRACT: r"docs/contract/",
    RELAXED: r"scripts/(import_boundaries\.py|type_baseline\.txt)$",
}

_STATUS = {"A": "added", "D": "deleted", "M": "changed", "T": "changed"}

# GitHub refuses a summary of more than 1 MiB.
MAX_DIFF_LINES = 400
# GitHub refuses a comment of more than 65,536 characters.
MAX_COMMENT_LENGTH = 60_000
MAX_LINE_LENGTH = 500


def _git(*arguments: str) -> str:
    """Run git in the repository and return its output."""
    return subprocess.run(
        ["git", *arguments],
        cwd=ROOT,
        check=True,
        stdout=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
    ).stdout


def _code(text: str) -> str:
    """Return untrusted text as inline code that cannot contain markup."""
    printable = "".join(char if char.isprintable() else "?" for char in text)
    # Outside a <pre> block, Markdown would still act on characters such as * and [.
    return f"<code>{re.sub(r'([^\w\s./-])', lambda m: f'&#{ord(m[1])};', printable)}</code>"


def _diff_block(diff: str, max_lines: int) -> str:
    """Return an untrusted diff as a preformatted block of limited size."""
    lines = [line[:MAX_LINE_LENGTH] for line in diff.splitlines()]
    if len(lines) > max_lines:
        lines = [*lines[:max_lines], f"... {len(lines) - max_lines} more lines"]
    # A blank line would end the HTML block, and Markdown would read the rest.
    escaped = [html.escape(line) if line.strip() else "&nbsp;" for line in lines]
    return "<pre>" + "\n".join(escaped) + "</pre>"


def _changed_files(base: str, head: str) -> list[tuple[str, str]]:
    """Return the status and path of every file that differs between two commits."""
    # Without --no-renames, a file moved out of a directory would be listed
    # under its new name only.
    fields = _git("diff", "--name-status", "--no-renames", "-z", base, head).split("\0")
    return [(_STATUS.get(fields[i][:1], "changed"), fields[i + 1]) for i in range(0, len(fields) - 1, 2)]


def _adds_lines(base: str, head: str, path: str) -> bool:
    """Return whether a file has new or edited lines, not only removed ones."""
    return not _git("diff", "--numstat", "--no-renames", base, head, "--", path).startswith("0\t")


def _stale_contract(max_lines: int) -> str:
    """Return a section on a contract change that the snapshot does not show."""
    try:
        # Imported here, because the pull request may have broken the program.
        import contract_snapshot

        difference = contract_snapshot.compare(contract_snapshot.read_contract().files)
    except Exception:
        return (
            "**The contract could not be read from the code**, so it is unknown whether the"
            " snapshot is up to date.\n\n" + _diff_block(traceback.format_exc(), max_lines)
        )
    if not difference:
        return ""
    return (
        "**The contract changed, but its snapshot in `docs/contract/` was not updated.**"
        f" Run `{contract_snapshot.COMMAND}` and commit the result. Not yet recorded:\n\n"
        + _diff_block(difference, max_lines)
    )


def build_summary(base: str, head: str, max_lines: int = MAX_DIFF_LINES) -> str:
    """Return the Markdown summary of the changes from the merge base to ``head``.

    Args:
        base: Commit on the target branch.
        head: Last commit of the pull request.
        max_lines: Number of lines after which a diff is cut off.
    """
    # Resolved first, so that git cannot read either value as an option or a path.
    commits = [_git("rev-parse", "--verify", "--end-of-options", f"{ref}^{{commit}}").strip() for ref in (base, head)]
    merge_base = _git("merge-base", *commits).strip()
    files = _changed_files(merge_base, commits[1])

    parts = [TITLE]
    for kind, pattern in KINDS.items():
        matching = [(status, path) for status, path in files if re.match(pattern, path)]
        if kind == RELAXED:
            # Removing a line from the baseline means that a type error was fixed.
            matching = [
                (status, path)
                for status, path in matching
                if path != TYPE_BASELINE or _adds_lines(merge_base, commits[1], path)
            ]
        stale = _stale_contract(max_lines) if kind == CONTRACT else ""
        if not matching and not stale:
            continue
        parts.append(f"### {kind}")
        if matching:
            parts.append("\n".join(f"- {_code(path)} {status}" for status, path in matching))
        if matching and kind in (CONTRACT, RELAXED):
            paths = [path for _, path in matching]
            diff = _git("diff", "--unified=0", merge_base, commits[1], "--", *paths)
            parts.append(_diff_block(diff, max_lines))
        if stale:
            parts.append(stale)
    if len(parts) == 1:
        parts.append("None: no spec, golden scenario, validator rule, contract change or relaxed check.")
    else:
        parts.append("This list informs and does not block. See ADR-0001, Maintainer approval.")
    return "\n\n".join(parts) + "\n"


def build_comment(base: str, head: str, max_length: int = MAX_COMMENT_LENGTH) -> str:
    """Return the summary with diffs short enough to fit in ``max_length`` characters."""
    for max_lines in (MAX_DIFF_LINES, 100, 20):
        comment = build_summary(base, head, max_lines)
        if len(comment) <= max_length:
            return comment
    return f"{TITLE}\n\nThe list is too long for a comment. Read it in the summary of the CI job.\n"


def main() -> int:
    """Write the summary and return the process exit code."""
    parser = argparse.ArgumentParser(description="List changes that need the maintainer.")
    parser.add_argument("base", help="commit on the target branch")
    parser.add_argument("head", help="last commit of the pull request")
    parser.add_argument("--comment", type=Path, help="file for the text of the comment")
    options = parser.parse_args()
    summary = build_summary(options.base, options.head)
    print(summary)
    if target := os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(target, "a", encoding="utf-8") as file:
            file.write(summary)
    if options.comment:
        options.comment.write_text(build_comment(options.base, options.head), encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
