# uv with a committed lockfile

Status: accepted
Date: 2026-12-30 (recorded; taken over from IMPLEMENTATION_DETAILS)

## Decision

`uv` manages the environment and the dependencies. `pyproject.toml` declares them, and `uv.lock` is committed, so that every machine and CI install the same versions. One command, `uv sync`, creates the environment.

- **Each helper has its own extra**, and `helpers` combines them. Installing only mimirheim never pulls in the dependencies of a helper.
- **`mimirheim_shared` is a member of the uv workspace** and a normal dependency of mimirheim.
- **`constraint-dependencies` limits packages that are not imported directly**, for example to avoid a vulnerable release.

## Rejected options

- **`requirements.txt`**, which does not resolve dependencies and is a poor lockfile.
- **`pip-tools`**, which improves on that but adds a tool on top of the same base.
