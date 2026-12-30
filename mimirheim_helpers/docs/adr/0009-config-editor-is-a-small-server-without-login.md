# The config editor is a small server without a login

Status: accepted
Date: 2026-12-30 (recorded; the decision was taken earlier, in plans 39, 40 (config editor) and 52)

## Context

The config editor lets users change settings in a browser. The first version was a page in JavaScript that read a JSON schema. It was replaced by pages that the server renders, and by saving through MQTT (ADRs 0001 to 0003 in `mimirheim_shared/docs/adr/`). Some choices of the first version still hold.

## Decision

- **The web server of the Python standard library is enough.** The editor serves a few pages to one user at a time.
- **No build step for the browser part.** Styles and scripts are files in the package. Nothing is loaded from the internet, so the editor also works without a connection.
- **The editor has no login.** It must only be reachable from a trusted network.
- **In the Home Assistant add-on, Home Assistant does the login.** Requests come through its proxy, and the editor accepts only the address of that proxy (`CONFIG_EDITOR_ALLOWED_IP`). The setting `allowed_ip` does the same outside the add-on.
- **Only known file types are served, and never a path outside the served directory.**

## Rejected options

- **FastAPI with uvicorn.** About 50 MB of extra packages without a benefit at this size. Reconsider this if the editor needs asynchronous work.
- **A login of its own.** The add-on already has one.
