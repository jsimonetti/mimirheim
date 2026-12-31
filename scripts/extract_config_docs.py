"""Generate the reference pages of the wiki from the code.

There is one page per configuration schema, for mimirheim and for each helper,
and one page with the MQTT topics of mimirheim. The configuration pages come
from the class docstrings and ``Field(...)`` definitions in the schema files. The
topic page comes from ``scripts/contract_snapshot.py``.

Usage::

    uv run python scripts/extract_config_docs.py

The pages are written to ``wiki/Reference/``, or below another directory with
``--output``. To generate a single page pass its logical name::

    uv run python scripts/extract_config_docs.py --only mimirheim
    uv run python scripts/extract_config_docs.py --only topics

``--list`` shows the names. ``.github/workflows/publish-wiki.yaml`` runs this
script after every push to ``main`` and publishes the pages, so a page never has
to be committed by hand.

What this script does not do:
- It does not import the schema modules. It reads them with ``ast``.
  ``scripts/tests/test_extract_config_docs.py`` compares the result with the
  schema that pydantic uses.
- It does not touch the handwritten pages of the wiki.
"""

from __future__ import annotations

import ast
import argparse
import re
import sys
import textwrap
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from contract_snapshot import Topic

# ---------------------------------------------------------------------------
# Data model
# ---------------------------------------------------------------------------


@dataclass
class FieldDoc:
    """Documentation for a single Pydantic model field."""

    name: str
    type_str: str
    default: str | None  # None means "required" (no default)
    description: str
    bounds: str = ""  # Such as "> 0, <= 1.0"
    refers_to: dict[str, str] = field(default_factory=dict)  # Name to path suffix


@dataclass
class ClassDoc:
    """Documentation for a single Pydantic model class."""

    name: str
    docstring: str
    inherits: str | None = None  # Another model whose fields it also has
    fields: list[FieldDoc] = field(default_factory=list)


# ---------------------------------------------------------------------------
# AST helpers
# ---------------------------------------------------------------------------


def _unparse(node: ast.expr) -> str:
    """Return source text for an AST expression node."""
    return ast.unparse(node)


def _extract_string(node: ast.expr | None) -> str | None:
    """Return the string value of a Constant node, or None."""
    if node is None:
        return None
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    return None


def _extract_description(call: ast.Call) -> str | None:
    """Return the ``description`` keyword argument from a ``Field(...)`` call."""
    for kw in call.keywords:
        if kw.arg == "description":
            return _extract_string(kw.value)
    return None


def _extract_default(call: ast.Call, constants: dict[str, ast.Constant]) -> str | None:
    """Return the default indicator from a ``Field(...)`` call.

    Checks the first positional arg, the ``default`` keyword, and the
    ``default_factory`` keyword. Returns a human-readable string or None
    to indicate "required" (no default of any kind, or ``...``).

    Args:
        call: The ``Field(...)`` call.
        constants: Values of the module-level names that a default can refer to.
    """

    def _value(node: ast.expr) -> str | None:
        if isinstance(node, ast.Name):
            node = constants.get(node.id, node)
        text = _unparse(node)
        return None if text == "..." else text

    # First positional arg is the default
    if call.args:
        return _value(call.args[0])
    for kw in call.keywords:
        if kw.arg == "default":
            return _value(kw.value)
        if kw.arg == "default_factory":
            factory = _unparse(kw.value)
            # Any other factory is a model, of which the fields have defaults.
            return {"list": "[]", "dict": "{}"}.get(factory, f"see {factory}")
    return None


_BOUNDS = {
    "gt": ">",
    "ge": ">=",
    "lt": "<",
    "le": "<=",
    "min_length": "min length",
    "max_length": "max length",
    "pattern": "pattern",
}


def _extract_bounds(call: ast.Call) -> str:
    """Return the bounds in a ``Field(...)`` call, such as ``> 0, <= 1.0``."""
    given = {kw.arg: _unparse(kw.value) for kw in call.keywords}
    return ", ".join(f"{sign} {given[name]}" for name, sign in _BOUNDS.items() if name in given)


def _referenced_names(annotation: ast.expr, suffix: str = "") -> dict[str, str]:
    """Return the names in a type annotation with the path that leads to them.

    ``dict[str, BatteryConfig]`` gives ``{"BatteryConfig": ".{name}"}``.
    """
    if isinstance(annotation, ast.Name):
        return {annotation.id: suffix}
    if isinstance(annotation, ast.Constant) and isinstance(annotation.value, str):
        return _referenced_names(ast.parse(annotation.value, mode="eval").body, suffix)
    if isinstance(annotation, ast.BinOp):
        return _referenced_names(annotation.left, suffix) | _referenced_names(
            annotation.right, suffix
        )
    if isinstance(annotation, ast.Subscript) and isinstance(annotation.value, ast.Name):
        if annotation.value.id == "dict" and isinstance(annotation.slice, ast.Tuple):
            return _referenced_names(annotation.slice.elts[1], f"{suffix}.{{name}}")
        if annotation.value.id == "list":
            return _referenced_names(annotation.slice, f"{suffix}[]")
    return {}


def _type_annotation(annotation: ast.expr | None) -> str:
    """Return a human-readable type annotation string."""
    if annotation is None:
        return "any"
    return _unparse(annotation)


# ---------------------------------------------------------------------------
# One-pass class extractor
# ---------------------------------------------------------------------------


def extract_classes(source: str) -> list[ClassDoc]:
    """Parse Python source and return one ClassDoc per Pydantic model class.

    A class counts as a model if it is defined in the file and its base is
    ``BaseModel`` or a class with a name that ends in ``Config``. Fields that it
    inherits from the latter are not repeated.

    Args:
        source: Full Python source code as a string.

    Returns:
        A list of ClassDoc instances in source order.
    """
    try:
        tree = ast.parse(source)
    except SyntaxError as exc:
        raise ValueError(f"Failed to parse Python source: {exc}") from exc

    imported = {
        alias.asname or alias.name: alias.name
        for node in tree.body
        if isinstance(node, ast.ImportFrom)
        for alias in node.names
    }
    # Defaults such as _DEFAULT_FORMULA, to show the value and not the name.
    constants = {
        node.targets[0].id: node.value
        for node in tree.body
        if isinstance(node, ast.Assign)
        and isinstance(node.targets[0], ast.Name)
        and isinstance(node.value, ast.Constant)
    }
    classes: list[ClassDoc] = []

    for node in ast.walk(tree):
        if not isinstance(node, ast.ClassDef):
            continue

        bases = [imported.get(name, name) for name in map(_unparse, node.bases)]
        parents = [name for name in bases if name.endswith("Config")]
        if "BaseModel" not in bases and not parents:
            continue

        cls_doc = ClassDoc(
            name=node.name,
            docstring=ast.get_docstring(node) or "",
            inherits=parents[0] if parents else None,
        )

        # Fields: look for annotated assignments in the class body
        for stmt in node.body:
            if not isinstance(stmt, ast.AnnAssign):
                continue
            if not isinstance(stmt.target, ast.Name):
                continue

            fname = stmt.target.id
            if fname.startswith("_"):
                # Skip private fields and model_config
                continue
            if fname == "model_config":
                continue

            ftype = _type_annotation(stmt.annotation)
            fdesc = ""
            fdefault = None
            fbounds = ""

            if stmt.value is not None:
                val = stmt.value
                if isinstance(val, ast.Call) and _unparse(val.func).split(".")[-1] == "Field":
                    fdesc = _extract_description(val) or ""
                    fdefault = _extract_default(val, constants)
                    fbounds = _extract_bounds(val)
                else:
                    # Plain assignment default
                    fdefault = _unparse(val)

            cls_doc.fields.append(FieldDoc(
                name=fname,
                type_str=ftype,
                default=fdefault,
                description=fdesc,
                bounds=fbounds,
                refers_to=_referenced_names(stmt.annotation),
            ))

        classes.append(cls_doc)

    return classes


# ---------------------------------------------------------------------------
# Markdown rendering
# ---------------------------------------------------------------------------


def _render_docstring_body(docstring: str) -> str:
    """Convert a Google-style docstring body to Markdown.

    Strips the ``Args:`` / ``Attributes:`` sections (those are rendered as
    a field table) and returns the remaining prose paragraphs.
    """
    if not docstring:
        return ""

    lines = textwrap.dedent(docstring).splitlines()
    output_lines: list[str] = []
    in_args_section = False

    for line in lines:
        stripped = line.strip()
        # Detect the start of Args, Attributes, Returns, Raises sections
        if stripped in ("Args:", "Attributes:", "Returns:", "Raises:", "Note:", "Notes:"):
            in_args_section = True
            continue
        # Empty line resets args section (dedent back to level 0)
        if not stripped:
            in_args_section = False
            output_lines.append("")
            continue
        if in_args_section:
            continue
        output_lines.append(line)

    # Strip trailing blank lines
    while output_lines and not output_lines[-1].strip():
        output_lines.pop()

    return "\n".join(output_lines)


def _config_paths(classes: list[ClassDoc], root_class: str) -> dict[str, list[str]]:
    """Return where in the configuration file each class is used.

    Args:
        classes: The classes of one schema file.
        root_class: Name of the class that describes the whole file.

    Returns:
        Class name mapped to paths such as ``batteries.{name}.inputs``. The path
        of the root class is empty.
    """
    by_name = {cls_doc.name: cls_doc for cls_doc in classes}
    paths: dict[str, list[str]] = {}

    def _visit(name: str, path: str) -> None:
        paths.setdefault(name, []).append(path)
        for field_doc in by_name[name].fields:
            for child, suffix in field_doc.refers_to.items():
                if child in by_name:
                    _visit(child, f"{path}.{field_doc.name}{suffix}".lstrip("."))

    _visit(root_class, "")
    return paths


def _cell(text: str) -> str:
    """Escape text for a table cell. A pipe ends a cell, also inside backticks."""
    return text.replace("|", "\\|").replace("\n", " ")


def _render_class(
    cls_doc: ClassDoc, heading_level: int = 3, paths: list[str] | None = None
) -> str:
    """Render a ClassDoc as a Markdown section.

    Args:
        cls_doc: The class to render.
        heading_level: Level of the heading of the section.
        paths: Where in the configuration file the class is used, if known.
    """
    hashes = "#" * heading_level
    lines: list[str] = []

    lines.append(f"{hashes} `{cls_doc.name}`")
    lines.append("")

    if paths == [""]:
        lines += ["Location: the top level of the configuration file.", ""]
    elif paths:
        lines += [f"Location: {', '.join(f'`{path}`' for path in paths)}", ""]

    prose = _render_docstring_body(cls_doc.docstring)
    if prose:
        lines.append(prose)
        lines.append("")

    if cls_doc.inherits:
        lines += [f"It also has the fields of `{cls_doc.inherits}`.", ""]

    if cls_doc.fields:
        lines.append("| Field | Type | Default | Description |")
        lines.append("|-------|------|---------|-------------|")
        for f in cls_doc.fields:
            default_cell = f"`{_cell(f.default)}`" if f.default is not None else "*(required)*"
            type_cell = f"`{_cell(f.type_str)}`" + (f" ({_cell(f.bounds)})" if f.bounds else "")
            lines.append(
                f"| `{f.name}` | {type_cell} | {default_cell} | {_cell(f.description)} |"
            )
        lines.append("")

    return "\n".join(lines)


def render_page(
    title: str, intro: str, classes: list[ClassDoc], root_class: str | None = None
) -> str:
    """Render a complete Markdown page for a schema module.

    Args:
        title: Page H1 heading.
        intro: Introductory paragraph inserted below the heading.
        classes: Ordered list of ClassDoc instances to render.
        root_class: Name of the class that describes the whole configuration
            file. If given, each section says where its class is used.

    Returns:
        Complete Markdown page as a string.
    """
    lines: list[str] = []
    lines.append(f"# {title}")
    lines.append("")
    if intro:
        lines.append(intro)
        lines.append("")

    paths = _config_paths(classes, root_class) if root_class else {}
    for cls_doc in classes:
        lines.append(_render_class(cls_doc, heading_level=2, paths=paths.get(cls_doc.name)))

    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Topic page
# ---------------------------------------------------------------------------

_TOPICS_INTRO = """\
This page is generated by `scripts/extract_config_docs.py` from the code. Do not edit it: change the code instead.

It lists every topic that mimirheim uses. `{prefix}` is `mqtt.topic_prefix` in the configuration, with default `mimir`. `{name}` is the name of a device in the configuration. `{MQTT_PREFIX}` is the environment variable of that name, also with default `mimir`; when it is set, it replaces `mqtt.topic_prefix` as well. `{client_id}` is `homeassistant.device_id`, or `mqtt.client_id` when that is not set.

A topic with a config field can be set to another name in that field. "In use: always" means that mimirheim uses the topic when the configuration sets required fields only. The others depend on a capability or an option.

The payloads are described in the [README](https://github.com/jsimonetti/mimirheim#6-input-schema). For the fields, see [Config-Mimirheim](Config-Mimirheim)."""

# Topics without a function that names them.
_TOPIC_DESCRIPTIONS = {
    "{prefix}/device/{name}/setpoint": (
        "Setpoint of one device for the current step. For a combined heat pump, `mode` says what "
        "it should do: `dhw` (heat the water), `sh` (heat the house) or `off`."
    ),
    "homeassistant/device/{client_id}/config": (
        "MQTT discovery for Home Assistant. The first part is `homeassistant.discovery_prefix`."
    ),
    "homeassistant/status": (
        "Status of Home Assistant. mimirheim publishes the discovery message again when it starts."
    ),
}


def _topic_descriptions() -> dict[str, str]:
    """Return what each topic is for, from the docstring of the function that names it."""
    import helper_common.topics as topic_names
    from mimirheim_shared import config_service

    descriptions = dict(_TOPIC_DESCRIPTIONS)
    for module, arguments in (
        (topic_names, ("{prefix}", "{name}")),
        (config_service, ("mimirheim-core",)),
    ):
        for name, function in vars(module).items():
            count = function.__code__.co_argcount if name.endswith("_topic") else 0
            if not 0 < count <= len(arguments):
                continue
            topic = function(*arguments[:count])
            if module is config_service:
                topic = "{MQTT_PREFIX}/" + topic.split("/", 1)[1]
            summary = " ".join(function.__doc__.split("\n\n")[0].split())
            summary = re.sub(r"^Return the (.*?)\.?$", r"The \1.", summary)
            descriptions[topic] = summary.replace("``", "`")
    return descriptions


def render_topics_page(topics: list[Topic]) -> str:
    """Render the page that lists the MQTT topics of mimirheim.

    Args:
        topics: The topics of ``contract_snapshot.read_contract``.

    Returns:
        Complete Markdown page as a string.
    """
    descriptions = _topic_descriptions()
    sections: dict[str, list[str]] = {"subscribes": [], "publishes": [], "unused": []}
    for topic in topics:
        fields = ", ".join(f"`{name}`" for name in sorted(topic.fields)) or "-"
        # The one topic without a default name; see _FULL in contract_snapshot.
        fixed = not topic.name.startswith("CONFIGURED/")
        name = f"`{topic.name}`" if fixed else "*(no default)*"
        description = descriptions[topic.name] if fixed else "Zero-exchange mode of a hybrid inverter."
        cells = [name, fields]
        if topic.direction != "unused":
            cells.append("always" if topic.always else "optional")
        if topic.direction == "publishes":
            cells.append("yes" if topic.retain else "no")
        sections[topic.direction].append(f"| {' | '.join([*cells, _cell(description)])} |")

    lines = ["# mimirheim - MQTT Topic Reference", "", _TOPICS_INTRO, ""]
    for title, direction, columns in (
        ("Topics that mimirheim subscribes to", "subscribes", ["In use"]),
        ("Topics that mimirheim publishes", "publishes", ["In use", "Retained"]),
        ("Topics that are named but not used", "unused", []),
    ):
        header = ["Topic", "Config field", *columns, "Description"]
        lines += [f"## {title}", "", f"| {' | '.join(header)} |", "|---" * len(header) + "|"]
        lines += [*sections[direction], ""]
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Target definitions
# ---------------------------------------------------------------------------


TOPICS_KEY = "topics"


@dataclass
class Target:
    """One schema file to extract documentation from."""

    key: str
    source_path: Path
    output_path: Path
    title: str
    intro: str
    root_class: str | None = None


def _build_targets(root: Path, output: Path) -> list[Target]:
    """Return the list of all known extraction targets.

    Args:
        root: Root of the repository.
        output: Directory of the wiki. The pages go into ``Reference/`` in it.
    """
    ref = output / "Reference"
    helpers = root / "mimirheim_helpers"

    return [
        Target(
            key="mimirheim",
            source_path=root / "mimirheim" / "config" / "schema.py",
            output_path=ref / "Config-Mimirheim.md",
            title="Mimirheim - Full Configuration Reference",
            root_class="MimirheimConfig",
            intro=(
                "This page is auto-generated from `mimirheim/config/schema.py` by "
                "`scripts/extract_config_docs.py`. **Do not edit it manually**: "
                "edit the source schema and run the script to regenerate.\n\n"
                "Each section corresponds to a Pydantic model. Fields marked "
                "*(required)* have no default and must be set explicitly. "
                "`Location` says where the fields of a section go in the YAML file, "
                "where `{name}` is a name of your choice and `[]` an entry of a list. "
                "A topic field that is left out is derived from `mqtt.topic_prefix`; "
                "see [Topics-Mimirheim](Topics-Mimirheim) for the resulting names. "
                "Start with [Configuration](Configuration) for the narrative guide "
                "and [Devices](Devices) for conceptual explanations of each device type."
            ),
        ),
        Target(
            key="common",
            source_path=helpers / "common" / "helper_common" / "config.py",
            output_path=ref / "Config-Common.md",
            title="Shared Helper Configuration - Reference",
            intro=(
                "Auto-generated from `helper_common/config.py`. "
                "These models are shared by all mimirheim helper tools.\n\n"
                "See [Common](Common) for the narrative guide."
            ),
        ),
        Target(
            key="baseload-static",
            source_path=helpers / "baseload" / "static" / "baseload_static" / "config.py",
            output_path=ref / "Config-Baseload-Static.md",
            title="baseload_static - Configuration Reference",
            intro=(
                "Auto-generated from `baseload_static/config.py`. "
                "See [Baseload-Static](Baseload-Static) for the guide."
            ),
        ),
        Target(
            key="baseload-ha",
            source_path=helpers / "baseload" / "homeassistant" / "baseload_ha" / "config.py",
            output_path=ref / "Config-Baseload-HA.md",
            title="baseload_ha - Configuration Reference",
            intro=(
                "Auto-generated from `baseload_ha/config.py`. "
                "See [Baseload-HA](Baseload-HA) for the guide."
            ),
        ),
        Target(
            key="baseload-ha-db",
            source_path=helpers / "baseload" / "homeassistant_db" / "baseload_ha_db" / "config.py",
            output_path=ref / "Config-Baseload-HA-DB.md",
            title="baseload_ha_db - Configuration Reference",
            intro=(
                "Auto-generated from `baseload_ha_db/config.py`. "
                "See [Baseload-HA-DB](Baseload-HA-DB) for the guide."
            ),
        ),
        Target(
            key="nordpool",
            source_path=helpers / "prices" / "nordpool" / "nordpool" / "config.py",
            output_path=ref / "Config-Nordpool.md",
            title="nordpool - Configuration Reference",
            intro=(
                "Auto-generated from `nordpool/config.py`. "
                "See [Nordpool](Nordpool) for the guide."
            ),
        ),
        Target(
            key="zonneplan",
            source_path=helpers / "prices" / "zonneplan" / "zonneplan_prices" / "config.py",
            output_path=ref / "Config-Zonneplan.md",
            title="zonneplan_prices - Configuration Reference",
            intro=(
                "Auto-generated from `zonneplan_prices/config.py`. "
                "See [Zonneplan](Zonneplan) for the guide."
            ),
        ),
        Target(
            key="epexpredictor",
            source_path=helpers / "prices" / "epexpredictor" / "epexpredictor_prices" / "config.py",
            output_path=ref / "Config-EpexPredictor.md",
            title="epexpredictor_prices - Configuration Reference",
            intro=(
                "Auto-generated from `epexpredictor_prices/config.py`. "
                "See [EpexPredictor](EpexPredictor) for the guide."
            ),
        ),
        Target(
            key="pv-fetcher",
            source_path=helpers / "pv" / "forecast.solar" / "pv_fetcher" / "config.py",
            output_path=ref / "Config-PV-Fetcher.md",
            title="pv_fetcher (forecast.solar) - Configuration Reference",
            intro=(
                "Auto-generated from `pv_fetcher/config.py`. "
                "See [PV-Fetcher](PV-Fetcher) for the guide."
            ),
        ),
        Target(
            key="pv-openmeteo",
            source_path=helpers / "pv" / "open-meteo" / "pv_openmeteo" / "config.py",
            output_path=ref / "Config-PV-Open-Meteo.md",
            title="pv_openmeteo (Open-Meteo) - Configuration Reference",
            intro=(
                "Auto-generated from `pv_openmeteo/config.py`. "
                "See [PV-Open-Meteo](PV-Open-Meteo) for the guide."
            ),
        ),
        Target(
            key="pv-ml-learner",
            source_path=helpers / "pv" / "pv_ml_learner" / "pv_ml_learner" / "config.py",
            output_path=ref / "Config-PV-ML-Learner.md",
            title="pv_ml_learner - Configuration Reference",
            intro=(
                "Auto-generated from `pv_ml_learner/config.py`. "
                "See [PV-ML-Learner](PV-ML-Learner) for the guide."
            ),
        ),
        Target(
            key="reporter",
            source_path=helpers / "reporter" / "reporter" / "config.py",
            output_path=ref / "Config-Reporter.md",
            title="reporter - Configuration Reference",
            intro=(
                "Auto-generated from `reporter/config.py`. "
                "See [Reporter](Reporter) for the guide."
            ),
        ),
        Target(
            key="scheduler",
            source_path=helpers / "scheduler" / "scheduler" / "config.py",
            output_path=ref / "Config-Scheduler.md",
            title="scheduler - Configuration Reference",
            intro=(
                "Auto-generated from `scheduler/config.py`. "
                "See [Scheduler](Scheduler) for the guide."
            ),
        ),
    ]


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------


def main(argv: list[str] | None = None) -> int:
    """Run the documentation extraction.

    Args:
        argv: Command-line argument list. Defaults to ``sys.argv[1:]``.

    Returns:
        Exit code. 0 for success, 1 for any error.
    """
    parser = argparse.ArgumentParser(
        description="Generate the reference pages of the wiki.",
    )
    parser.add_argument(
        "--only",
        metavar="KEY",
        help="Extract only the named target (e.g. mimirheim, nordpool, reporter).",
    )
    parser.add_argument(
        "--list",
        action="store_true",
        help="List all known targets and exit.",
    )
    root = Path(__file__).resolve().parent.parent
    parser.add_argument(
        "--output",
        metavar="DIR",
        type=Path,
        default=root / "wiki",
        help="Directory of the wiki (default: wiki/ in the repository).",
    )
    args = parser.parse_args(argv)

    targets = _build_targets(root, args.output)
    topics_path = args.output / "Reference" / "Topics-Mimirheim.md"

    if args.list:
        for t in targets:
            print(f"  {t.key:<20} {t.source_path.relative_to(root)} -> {t.output_path}")
        print(f"  {TOPICS_KEY:<20} (the running program) -> {topics_path}")
        return 0

    if args.only:
        targets = [t for t in targets if t.key == args.only]
        if not targets and args.only != TOPICS_KEY:
            print(f"ERROR: No target named {args.only!r}. Use --list to see available targets.", file=sys.stderr)
            return 1

    errors = 0
    for target in targets:
        if not target.source_path.exists():
            print(f"SKIP {target.key}: source not found at {target.source_path}", file=sys.stderr)
            errors += 1
            continue

        source = target.source_path.read_text(encoding="utf-8")
        try:
            classes = extract_classes(source)
        except ValueError as exc:
            print(f"ERROR {target.key}: {exc}", file=sys.stderr)
            errors += 1
            continue

        page = render_page(target.title, target.intro, classes, target.root_class)

        target.output_path.parent.mkdir(parents=True, exist_ok=True)
        target.output_path.write_text(page, encoding="utf-8")
        print(f"  wrote {target.output_path}")

    if args.only in (None, TOPICS_KEY):
        topics_path.parent.mkdir(parents=True, exist_ok=True)
        # Imported here, because the other pages do not need mimirheim itself.
        from contract_snapshot import read_contract

        topics_path.write_text(render_topics_page(read_contract().topics), encoding="utf-8")
        print(f"  wrote {topics_path}")

    if errors:
        print(f"\n{errors} error(s) occurred.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
