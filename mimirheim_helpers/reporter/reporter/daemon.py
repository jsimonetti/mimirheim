"""ReporterDaemon — event-driven HTML report generation for mimirheim.

Subscribes to the mimirheim dump-available notification topic and renders an HTML
report for each new solve dump pair. Maintains ``inventory.js`` for use by
``index.html`` and garbage-collects old reports.

The daemon is event-driven rather than trigger-driven. It does not poll the
filesystem for new dumps; instead it reacts to MQTT notifications that mimirheim
publishes after each solve that returns a result, also one without a schedule.
Missed notifications are recovered via a filesystem catch-up scan on startup.

Architecture:
    ReporterDaemon subclasses MqttDaemon, which provides MQTT connection
    management and signal handling. The daemon only subscribes to the
    dump-available notify_topic.

    The core logic lives in ``_on_notification``, registered as the on_message
    handler for the notify_topic subscription.

What this module does not do:
- It does not write dump JSON files. mimirheim writes those.
- It does not serve files over HTTP. A separate static file server is required.
- It does not subscribe to ``homeassistant/status`` beyond what the base class
  handles automatically.

``ReporterDaemon`` also opts into the Config Service protocol via
``helper_common.config_owner.ConfigOwnerSupport``, so its configuration is
discoverable, renderable, and editable in the same running Config Editor as
mimirheim core's (config-editor-v3 ticket 06). This is additive: it changes
nothing about the notification/render/GC behavior above.
"""
from __future__ import annotations

import json
import logging
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import paho.mqtt.client as mqtt

from helper_common.config_owner import ConfigOwnerSupport
from helper_common.daemon import MqttDaemon

from reporter import gc, inventory
from reporter.config import ReporterConfig
from reporter.formspec import REPORTER_CONFIG_FORM_SPEC
from reporter.household import build_household_html
from reporter.render import build_report_html

logger = logging.getLogger(__name__)

# Stable regardless of user configuration; the Config Editor needs a fixed
# identity for this tool across restarts and reconfiguration.
CONFIG_OWNER_ID = "reporter"
CONFIG_OWNER_DISPLAY_NAME = "Reporter"

# Names of static files copied into output_dir on first startup.
_INDEX_FILENAME = "index.html"
_INDEX_CSS_FILENAME = "index.css"
_PLOTLY_JS_FILENAME = "plotly.min.js"

# The household (layperson) view is a single stable "latest" page, overwritten by
# each solve that has a schedule, so it has a bookmarkable URL and can be framed in
# Home Assistant.
_HOUSEHOLD_FILENAME = "household.html"

# How far before local midnight the household view's earlier dump pairs reach.
# Long enough for a session plugged in last evening; each pair is a few
# hundred kB, so not a whole extra day per render.
_HISTORY_BEFORE_MIDNIGHT = timedelta(hours=12)

# Characters an ISO 8601 timestamp is built from. Deliberately a whitelist:
# it excludes both path separators and NUL, so a value that matches cannot
# escape the directory it is joined onto.
_SAFE_TS_RE = re.compile(r"[0-9A-Za-z:+.\-]+")


class ReporterDaemon(MqttDaemon):
    """Event-driven HTML report generator for mimirheim solve dumps.

    Subclasses ``MqttDaemon`` for MQTT lifecycle management. Subscribes
    exclusively to the dump-available notification topic.

    On every dump-available notification:
    1. Parse the JSON payload; validate ``ts``, ``input_path``,
       ``output_path`` keys.
    2. Verify both source files exist.
    3. Skip silently if the corresponding report HTML already exists.
    4. Render the HTML report via ``render.build_report_html``.
    5. Write the HTML file.
    7. Run garbage collection via ``gc.collect()``.

    On startup:
    1. Copy ``index.html`` into output_dir if it does not already exist.
    2. Catch-up scan: process all dump pairs that have no corresponding report.
    3. ``inventory.rebuild_from_disk()`` to ensure ``inventory.js`` is complete.
    4. ``gc.collect()`` once to enforce the retention limit.

    """

    def __init__(self, config: ReporterConfig, config_path: Path) -> None:
        """Initialise the reporter daemon.

        Args:
            config: Validated reporter configuration.
            config_path: Path to the YAML file this daemon was started with;
                the target of a successful validate_and_write request.
        """
        super().__init__(config)
        self._reporter_config = config.reporting
        self._config_owner = ConfigOwnerSupport(
            owner_id=CONFIG_OWNER_ID,
            display_name=CONFIG_OWNER_DISPLAY_NAME,
            model=ReporterConfig,
            form_spec=REPORTER_CONFIG_FORM_SPEC,
            config_path=config_path,
        )
        # Must be registered before self._client.connect() (called by run()).
        self._config_owner.register_last_will(self._client)

    # ------------------------------------------------------------------
    # Public entry point (extends HelperDaemon.run)
    # ------------------------------------------------------------------

    def run(self) -> None:
        """Run startup tasks then delegate to the base class run loop.

        Startup tasks (called before entering the MQTT loop):
        - Ensure output_dir exists.
        - Copy index.html from package static/ into output_dir if absent.
        - Catch-up: render any dump pairs that have no report yet.
        - Rebuild inventory.js from disk.
        - Run GC once.
        """
        cfg = self._reporter_config
        cfg.output_dir.mkdir(parents=True, exist_ok=True)
        self._install_index_html()
        self._catch_up()
        inventory.rebuild_from_disk(cfg.output_dir, cfg.dump_dir)
        gc.collect(cfg.output_dir, cfg.max_reports)
        self._refresh_household_latest()
        super().run()

    # ------------------------------------------------------------------
    # MqttDaemon overrides
    # ------------------------------------------------------------------

    def _on_connect(
        self,
        client: mqtt.Client,
        userdata: Any,
        flags: Any,
        reason_code: Any,
        properties: Any,
    ) -> None:
        """Subscribe to the dump-available notify_topic on connect."""
        super()._on_connect(client, userdata, flags, reason_code, properties)
        if reason_code.is_failure:
            return
        self._config_owner.on_connect(client)
        notify_topic = self._reporter_config.notify_topic
        client.subscribe(notify_topic, qos=0)
        logger.info("Subscribed to dump-available notifications on %r.", notify_topic)

    def _on_message(
        self,
        client: mqtt.Client,
        userdata: Any,
        message: Any,
    ) -> None:
        """Route dump-available notifications."""
        if self._config_owner.handle_message(client, message):
            return
        if message.topic == self._reporter_config.notify_topic:
            self._on_notification(message)

    def _on_shutdown(self) -> None:
        self._config_owner.clear_descriptor(self._client)

    # ------------------------------------------------------------------
    # Notification handler
    # ------------------------------------------------------------------

    def _on_notification(self, message: Any) -> None:
        """Handle one dump-available notification.

        Parses the JSON payload, validates it, checks the report does not
        already exist, renders the HTML, updates the inventory, and runs GC.

        On any error (bad payload, missing files, render failure), logs a
        warning and returns without raising. Crashing the paho callback thread
        on a bad payload would stop the daemon entirely.

        Args:
            message: Received MQTT message with JSON payload.
        """
        cfg = self._reporter_config

        # Parse and validate the payload.
        try:
            payload = json.loads(message.payload.decode("utf-8"))
        except (json.JSONDecodeError, UnicodeDecodeError) as exc:
            logger.warning("Could not parse notification payload: %s", exc)
            return

        ts = payload.get("ts")
        input_path_str = payload.get("input_path")
        output_path_str = payload.get("output_path")

        if not ts or not input_path_str or not output_path_str:
            logger.warning(
                "Notification payload is missing required keys "
                "(ts, input_path, output_path): %r",
                payload,
            )
            return

        input_path = Path(input_path_str)
        output_dump_path = Path(output_path_str)

        # Determine the safe_ts (hyphens in time part, no colons) for the HTML
        # filename. The payload is not trusted: ts is validated rather than
        # merely transformed, because the result is joined onto output_dir.
        try:
            safe_ts = _iso_to_safe_ts(ts)
        except ValueError as exc:
            logger.warning("Rejecting notification: %s", exc)
            return
        report_filename = f"{safe_ts}_report.html"
        report_path = cfg.output_dir / report_filename

        # mimirheim publishes both dump paths as absolute paths inside
        # reporting.dump_dir. A payload naming a file anywhere else is either
        # malformed or hostile: reading it would let whoever can publish to the
        # broker have the reporter embed an arbitrary file in a report, which
        # the config editor then serves over HTTP.
        for label, candidate in (("input", input_path), ("output", output_dump_path)):
            if not _is_within(cfg.dump_dir, candidate):
                logger.warning(
                    "Rejecting notification: %s dump path %s is outside the "
                    "configured dump directory %s.",
                    label,
                    candidate,
                    cfg.dump_dir,
                )
                return

        if not input_path.exists():
            logger.warning("Input dump file does not exist: %s", input_path)
            return
        if not output_dump_path.exists():
            logger.warning("Output dump file does not exist: %s", output_dump_path)
            return

        # Read the dump files here so that both the HTML render and the chart
        # publish step can use the same parsed data without reading twice.
        try:
            inp = json.loads(input_path.read_text())
            out = json.loads(output_dump_path.read_text())
        except (OSError, json.JSONDecodeError) as exc:
            logger.warning("Could not read dump pair for %s: %s", ts, exc)
            return

        if report_path.exists():
            # Report already rendered (e.g. from a previous run or catch-up).
            # Still update the inventory in case inventory.js was incomplete —
            # for example when the daemon restarted after dump files were deleted
            # and stub entries were written by rebuild_from_disk.
            inventory.update(cfg.output_dir, ts, report_filename, out)
        else:
            self._render_and_save(ts, report_filename, report_path, inp, out)

        # A live notification is the newest solve, so refresh the stable
        # household page to it regardless of whether the technical report was
        # just rendered or already existed. A solve without a schedule leaves
        # the page as it is.
        self._write_household(inp, out)

    def _render_and_save(
        self,
        ts: str,
        report_filename: str,
        report_path: Path,
        inp: dict[str, Any],
        out: dict[str, Any],
    ) -> None:
        """Render a dump pair and write the HTML report.

        Separated from ``_on_notification`` so that catch-up can call it with
        the same error-handling contract: log and continue on failure, never raise.

        The dump dicts are accepted pre-parsed so the caller can also use them
        for the chart publish step without reading the files twice.

        Args:
            ts: ISO 8601 timestamp string for the inventory entry.
            report_filename: Filename of the output HTML report.
            report_path: Full path to the output HTML report.
            inp: Parsed SolveBundle JSON.
            out: Parsed SolveResult JSON.
        """
        cfg = self._reporter_config

        try:
            html_content = build_report_html(inp, out)
            report_path.write_text(html_content, encoding="utf-8")
        except Exception:
            logger.exception("Failed to render report for %s.", ts)
            return

        inventory.update(cfg.output_dir, ts, report_filename, out)
        gc.collect(cfg.output_dir, cfg.max_reports)
        self._install_index_html()
        logger.info("Rendered report: %s", report_path)

    # ------------------------------------------------------------------
    # Household (layperson) view
    # ------------------------------------------------------------------

    def _write_household(self, inp: dict[str, Any], out: dict[str, Any]) -> None:
        """Render the household view and overwrite the stable household page.

        A result without a schedule leaves the page as it is: the last good plan
        is still the one that mimirheim carries out.

        Fault-isolated: a failure here is logged and swallowed so it can never
        break the technical report write or the daemon, consistent with the
        daemon's existing tolerance of render failures.

        Args:
            inp: Parsed SolveBundle JSON.
            out: Parsed SolveResult JSON.
        """
        cfg = self._reporter_config
        if not cfg.household_enabled:
            return
        if not out.get("schedule"):
            logger.info("The solve has no schedule; the household view is left unchanged.")
            return
        dest = cfg.output_dir / _HOUSEHOLD_FILENAME
        try:
            html = build_household_html(inp, out, earlier=self._earlier_pairs(out))
            dest.write_text(html, encoding="utf-8")
        except Exception:
            logger.exception("Failed to render household view.")
            return
        logger.info("Refreshed household view: %s", dest)

    def _earlier_pairs(self, out: dict[str, Any]) -> list[tuple[dict[str, Any], dict[str, Any]]]:
        """Dump pairs from noon yesterday to the end of ``out``'s first quarter.

        The household view reads the first step of each to cover the hours of
        today that this plan no longer includes. "Today" is the reporter's
        local date, the same time zone the view splits days in, and the view
        counts only steps on today's date. The window opens twelve hours
        before local midnight so the naive car of a session plugged in last
        evening carries into today (see
        ``baseline.naive_overrides``); a session that began before that starts
        at the first pair. Pairs triggered within this plan's own quarter
        are included, this plan's among them: an older one may be the only
        one that saw an EV unplugged, and the view keeps only those triggered
        before this plan (``household._earlier``). Unreadable pairs are
        skipped.
        """
        sched = out.get("schedule") or []
        if not sched:
            return []
        first = datetime.fromisoformat(sched[0]["t"].replace("Z", "+00:00"))
        first = first.astimezone(timezone.utc)
        # A naive datetime converts as local time at its own date, so the
        # cutoff keeps its wall-clock time across a clock change; today's
        # fixed offset would move it by an hour.
        midnight = datetime.combine(first.astimezone().date(), datetime.min.time())
        start = (midnight - _HISTORY_BEFORE_MIDNIGHT).astimezone(timezone.utc)
        lo = start.strftime("%Y-%m-%dT%H-%M-%S")
        # Dump names carry the trigger time, which within a quarter can be
        # later than its first step: the window runs to the quarter's end.
        end = first + timedelta(minutes=15)
        hi = end.strftime("%Y-%m-%dT%H-%M-%S")
        dump_dir = self._reporter_config.dump_dir
        # Dump names start with their UTC date, so only the dates the window
        # touches are listed: the cost follows the day, not the retention.
        dates = [
            (start + timedelta(days=d)).date().isoformat()
            for d in range((end.date() - start.date()).days + 1)
        ]
        pairs = []
        inputs = sorted(path for d in dates for path in dump_dir.glob(f"{d}T*_input.json"))
        for input_path in inputs:
            ts_file = input_path.name[: -len("_input.json")]
            if not lo <= ts_file < hi:
                continue
            try:
                pairs.append((
                    json.loads(input_path.read_text()),
                    json.loads((dump_dir / f"{ts_file}_output.json").read_text()),
                ))
            except (OSError, json.JSONDecodeError):
                continue
        return pairs

    def _refresh_household_latest(self) -> None:
        """Write the household page from the newest dump pair with a schedule.

        Called at startup so that after a restart or a run of missed
        notifications the stable household page reflects the most recent plan.
        Newer solves that failed are passed over.
        """
        cfg = self._reporter_config
        for input_path in sorted(cfg.dump_dir.glob("*_input.json"), reverse=True):
            ts_file = input_path.name[: -len("_input.json")]
            output_dump_path = cfg.dump_dir / f"{ts_file}_output.json"
            if not output_dump_path.exists():
                continue
            try:
                inp = json.loads(input_path.read_text())
                out = json.loads(output_dump_path.read_text())
            except (OSError, json.JSONDecodeError) as exc:
                logger.warning(
                    "Could not read dump pair for household refresh (%s): %s",
                    ts_file,
                    exc,
                )
                continue
            if not out.get("schedule"):
                continue
            self._write_household(inp, out)
            return  # newest-first: the first pair with a schedule is the latest

    # ------------------------------------------------------------------
    # Startup helpers
    # ------------------------------------------------------------------

    def _install_index_html(self) -> None:
        """Copy static web assets into output_dir if they are not already present.

        Installs three files:
        - ``index.html``: the report index page (from the package static/ directory).
        - ``index.css``: the stylesheet used by index.html (from static/).
        - ``plotly.min.js``: the Plotly JS library used by every report HTML file
          (sourced from the plotly Python package's own package_data).

        None of the files are overwritten if they already exist, so operators can
        customise index.html without it being reset on restart.
        """
        cfg = self._reporter_config
        static_dir = Path(__file__).parent / "static"

        for filename in (_INDEX_FILENAME, _INDEX_CSS_FILENAME):
            dest = cfg.output_dir / filename
            if dest.exists():
                continue
            src = static_dir / filename
            if not src.exists():
                logger.warning("Package static/%s not found; skipping install.", filename)
                continue
            dest.write_bytes(src.read_bytes())
            logger.info("Installed %s into %s.", filename, cfg.output_dir)

        plotly_dest = cfg.output_dir / _PLOTLY_JS_FILENAME
        if not plotly_dest.exists():
            self._install_plotly_js(plotly_dest)

    def _install_plotly_js(self, dest: Path) -> None:
        """Copy plotly.min.js from the plotly package data into output_dir.

        The plotly Python package ships its own minified JS bundle inside
        ``plotly/package_data/plotly.min.js``.  We copy that file rather than
        downloading it from the network, so the reporter has no external
        dependencies at runtime.

        Args:
            dest: Destination path to write plotly.min.js to.
        """
        try:
            # Imported here rather than at module scope: plotly is only needed
            # to locate its bundled JS, and the daemon should still start if
            # the optional reporter extra is not installed.
            import plotly as _plotly
        except ImportError:
            logger.warning(
                "plotly package is not installed; cannot install plotly.min.js."
            )
            return

        src = Path(_plotly.__file__).parent / "package_data" / _PLOTLY_JS_FILENAME
        if not src.exists():
            logger.warning(
                "plotly package_data/plotly.min.js not found at %s; skipping.", src
            )
            return

        dest.write_bytes(src.read_bytes())
        logger.info("Installed plotly.min.js into %s.", dest.parent)

    def _catch_up(self) -> None:
        """Render any dump pairs in dump_dir that have no corresponding report.

        Scans dump_dir for all ``*_input.json`` / ``*_output.json`` pairs,
        sorted newest-first. For each pair without a matching
        ``output_dir/{safe_ts}_report.html``, calls ``_render_and_save``.

        Newest-first ordering means the most recent solves are processed first,
        which is useful if the daemon starts with a large backlog and the operator
        prefers recent reports to appear quickly.
        """
        cfg = self._reporter_config
        input_files = sorted(
            cfg.dump_dir.glob("*_input.json"),
            reverse=True,  # newest-first
        )
        caught_up = 0
        for input_path in input_files:
            ts_file = input_path.name[: -len("_input.json")]
            output_dump_path = cfg.dump_dir / f"{ts_file}_output.json"
            if not output_dump_path.exists():
                continue
            report_path = cfg.output_dir / f"{ts_file}_report.html"
            if report_path.exists():
                continue
            if "T" in ts_file:
                date_part, time_part = ts_file.split("T", 1)
                ts = date_part + "T" + time_part.replace("-", ":", 2)
            else:
                ts = ts_file
            try:
                inp = json.loads(input_path.read_text())
                out = json.loads(output_dump_path.read_text())
            except (OSError, json.JSONDecodeError) as exc:
                logger.warning("Could not read dump pair for %s: %s", ts, exc)
                continue
            report_filename = f"{ts_file}_report.html"
            self._render_and_save(ts, report_filename, report_path, inp, out)
            caught_up += 1

        if caught_up:
            logger.info("Catch-up complete: rendered %d new report(s).", caught_up)
        else:
            logger.info("Catch-up: no new dump pairs to process.")


def _iso_to_safe_ts(ts: str) -> str:
    """Convert an ISO 8601 timestamp to a filesystem-safe string.

    Replaces colons in the time portion with hyphens so the string can be
    used as a filename component on systems that disallow colons.

    For example: ``"2026-04-02T14:00:00Z"`` becomes ``"2026-04-02T14-00-00Z"``.

    The result is used as a filename component, and ``ts`` arrives in an MQTT
    payload, so it is validated rather than trusted. Substituting colons was
    all this function used to do, which left every path separator and every
    ``..`` segment intact: a notification carrying
    ``ts = "../escaped/PWNED"`` produced ``../escaped/PWNED_report.html`` and
    the caller wrote it, outside the configured output directory.

    Args:
        ts: ISO 8601 timestamp string, as published by mimirheim.

    Returns:
        A filesystem-safe version of the timestamp.

    Raises:
        ValueError: If ``ts`` contains anything other than the characters an
            ISO 8601 timestamp is made of, or contains a ``..`` segment. Path
            separators and NUL are rejected by the character class.
    """
    if not ts or not _SAFE_TS_RE.fullmatch(ts) or ".." in ts:
        raise ValueError(
            f"Notification timestamp is not a bare ISO 8601 timestamp: {ts!r}. "
            "It is used to build a filename and must not contain path separators."
        )
    if "T" in ts:
        date_part, time_part = ts.split("T", 1)
        return date_part + "T" + time_part.replace(":", "-")
    return ts.replace(":", "-")


def _is_within(base: Path, candidate: Path) -> bool:
    """Return True if ``candidate`` resolves to a location inside ``base``.

    Both sides are fully resolved first, so symlinks and ``..`` segments cannot
    be used to step outside ``base``.

    Args:
        base: The directory the candidate must stay inside.
        candidate: A path taken from a notification payload.

    Returns:
        True if the resolved candidate is inside the resolved base.
    """
    try:
        return candidate.resolve().is_relative_to(base.resolve())
    except OSError:
        return False
