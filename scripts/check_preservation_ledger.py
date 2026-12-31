"""check_preservation_ledger.py - Compare the preservation ledger with the documents.

``docs/preservation-ledger.md`` records what happened to every section of
documents that were retired. For a document that still exists, this script
compares the ledger with the headings that the document has now. The rows of a
document that has been removed stay in the ledger as history, and none of them
may be open.

It does not judge whether an outcome is correct. That needs a reader.

Usage::

    # Structure of the whole ledger, and the number of open sections per group:
    uv run python scripts/check_preservation_ledger.py

    # List the open sections of one group:
    uv run python scripts/check_preservation_ledger.py --group helpers

    # Fail unless one group has no open sections left:
    uv run python scripts/check_preservation_ledger.py --group core --complete

    # Also check that every location named in the ledger still exists:
    uv run python scripts/check_preservation_ledger.py --locations

The exit code is 0 when the ledger is in order, 1 when it is not, and 2 for a
usage error. Open sections are not an error unless ``--complete`` is given.
"""

import argparse
import re
import sys
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

LEDGER = Path("docs/preservation-ledger.md")
# Files here need rows even when the ledger does not name them.
RETIRED_GLOB = "plans/**/*.md"
OUTCOMES = ("open", "adr", "spec", "generated", "in-code", "ticket", "obsolete")

# A backticked repository path, optionally followed by text that the file must
# contain: `mimirheim/core/objective.py::def build`.
LOCATION = re.compile(r"`([\w.-]+(?:/[\w.-]+)*\.(?:py|md|yaml|yml|toml|json|sh))(?:::([^`]+))?`")


@dataclass(frozen=True)
class Row:
    """One ledger row.

    Attributes:
        group: Level-2 ledger heading above the row, for example ``core``.
        document: Repository-relative path of the document.
        section: Section key, as returned by ``section_keys``.
        outcome: What happened to the section.
        detail: Where the content is now, or why it is obsolete.
    """

    group: str
    document: str
    section: str
    outcome: str
    detail: str


def headings(text: str) -> Iterator[tuple[int, str]]:
    """Yield the level and text of every Markdown heading outside code fences."""
    fence = ""
    for line in text.splitlines():
        marker = re.match(r"\s*(`{3,}|~{3,})", line)
        if marker:
            if not fence:
                fence = marker[1]
            elif line.strip().startswith(fence):
                fence = ""
            continue
        heading = re.match(r"(#{1,6})\s+(.*\S)", line)
        if heading and not fence:
            yield len(heading[1]), heading[2]


def section_keys(text: str) -> list[str]:
    """Return one unique key per section of a document, in document order.

    A key is the heading with its parent headings below the title, joined by
    `` > ``. A repeated key gets a counter, for example ``Tests (2)``.
    """
    keys: list[str] = []
    seen: dict[str, int] = {}
    parents: list[tuple[int, str]] = []
    for level, title in headings(text):
        parents = [p for p in parents if p[0] < level]
        key = " > ".join([p[1] for p in parents] + [title])
        if level > 1:
            parents.append((level, title))
        seen[key] = seen.get(key, 0) + 1
        keys.append(key if seen[key] == 1 else f"{key} ({seen[key]})")
    return keys


def parse_ledger(text: str) -> list[Row]:
    """Return every row of the ledger tables."""
    rows: list[Row] = []
    group = document = ""
    for line in text.splitlines():
        if line.startswith("## "):
            group, document = line[3:].strip(), ""
        elif line.startswith("### "):
            document = line[4:].strip()
        elif document and line.startswith("|"):
            cells = [c.strip().replace(r"\|", "|") for c in re.split(r"(?<!\\)\|", line)[1:-1]]
            if cells[0] == "Section" or set(cells[0]) == {"-"}:
                continue
            section, outcome, detail = cells
            rows.append(Row(group, document, section, outcome, detail))
    return rows


def structure_problems(rows: list[Row], root: Path) -> list[str]:
    """Return a message for every difference between the ledger and the documents.

    Args:
        rows: All ledger rows.
        root: Repository root that holds the documents.

    Returns:
        One message per missing, stale, duplicate or malformed row. Empty when
        the ledger is in order.
    """
    problems: list[str] = []
    recorded: dict[str, list[Row]] = {}
    for row in rows:
        recorded.setdefault(row.document, []).append(row)
        if row.outcome not in OUTCOMES:
            problems.append(f"{row.document}: unknown outcome '{row.outcome}' of '{row.section}'")
        elif row.outcome != "open" and not row.detail:
            problems.append(
                f"{row.document}: outcome '{row.outcome}' of '{row.section}' has no location or reason"
            )

    named = (root / document for document in recorded)
    existing = {path for path in (*root.glob(RETIRED_GLOB), *named) if path.is_file()}
    present = {
        path.relative_to(root).as_posix(): section_keys(path.read_text(encoding="utf-8"))
        for path in sorted(existing)
    }
    for document in dict.fromkeys([*present, *recorded]):
        if document not in present:
            problems += [
                f"{document}: removed while section '{row.section}' is open"
                for row in recorded[document]
                if row.outcome == "open"
            ]
            continue
        in_ledger = [row.section for row in recorded.get(document, [])]
        in_document = present[document]
        for key in in_document:
            count = in_ledger.count(key)
            if count == 0:
                problems.append(f"{document}: no row for section '{key}'")
            elif count > 1:
                problems.append(f"{document}: {count} rows for section '{key}'")
        for key in dict.fromkeys(in_ledger):
            if key not in in_document:
                problems.append(f"{document}: row for unknown section '{key}'")
    return problems


def location_problems(rows: list[Row], root: Path) -> list[str]:
    """Return a message for every location in the ledger that does not exist.

    Args:
        rows: All ledger rows.
        root: Repository root that the locations are relative to.

    Returns:
        One message per missing file, missing text, or ``adr``, ``spec`` or
        ``in-code`` row that names no location at all.
    """
    problems: list[str] = []
    for row in rows:
        locations = LOCATION.findall(row.detail)
        if row.outcome in ("adr", "spec", "in-code") and not locations:
            problems.append(f"{row.document}: '{row.section}' names no location")
        for name, text in locations:
            path = root / name
            if not path.is_file():
                problems.append(f"{row.document}: '{row.section}': no such file: {name}")
            elif text and text not in path.read_text(encoding="utf-8"):
                problems.append(f"{row.document}: '{row.section}': '{text}' not found in {name}")
    return problems


def main() -> int:
    """Run the comparison and return the process exit code."""
    parser = argparse.ArgumentParser(description="Compare the preservation ledger with the documents.")
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--group", help="list the open sections of this ledger group")
    parser.add_argument("--complete", action="store_true", help="fail while sections are open")
    parser.add_argument("--locations", action="store_true", help="check that named locations exist")
    args = parser.parse_args()

    rows = parse_ledger((args.root / LEDGER).read_text(encoding="utf-8"))
    groups = list(dict.fromkeys(row.group for row in rows))
    if args.group and args.group not in groups:
        parser.error(f"unknown group '{args.group}', choose from: {', '.join(groups)}")
    selected = [row for row in rows if args.group in (None, row.group)]

    problems = structure_problems(rows, args.root)
    if args.locations:
        problems += location_problems(selected, args.root)
    for problem in problems:
        print(problem)

    still_open = [row for row in selected if row.outcome == "open"]
    if args.group:
        for row in still_open:
            print(f"open: {row.document}: {row.section}")
    for group in [args.group] if args.group else groups:
        total = sum(row.group == group for row in rows)
        count = sum(row.group == group for row in still_open)
        print(f"{group}: {count} of {total} sections open")
    return 1 if problems or (args.complete and still_open) else 0


if __name__ == "__main__":
    sys.exit(main())
