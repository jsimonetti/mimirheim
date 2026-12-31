# ADR-0002: One image for Docker and Home Assistant

Status: accepted
Date: 2026-12-30 (recorded; the decision was taken earlier, in plan 52)

## Context

mimirheim runs as a normal Docker container and as an add-on of Home Assistant. The add-on needs its own description files, gets its settings and MQTT login from Home Assistant, and is installed from a separate repository.

## Decision

- **One image for both.** It is built from `container/Dockerfile`, on the standard Python image. The add-on uses the image that is already published.
- **All helpers are in that image.** The user switches on the ones they need.
- **The add-on files are kept here**, in `hassio-repository/`, next to the code they describe. A workflow copies them to `jsimonetti/hassio-apps`, the repository that users add. Home Assistant wants its description file in the root of a repository, and this is a Python project.
- **One start script does everything that is specific to Home Assistant** (`hassio-env.sh`). It writes environment variables before the services start. Outside Home Assistant it does nothing. The services themselves do not know where they run.
- **MQTT settings from the environment replace those in the YAML file.** Add-on users do not need to enter their broker. The client ID is not supplied, so each program has its own.
- **Files are placed by who needs them.** Trained models go to `/data`, which is private to the add-on. Reports go to `/share`, which users can browse. The configuration directory of Home Assistant is mounted read-only.
- **There is a stable and an edge version.** Each has its own entry. Every edge build has its own version number, so that Home Assistant offers it as an update.
- **The edge version is only in `jsimonetti/hassio-apps`.** Here it is the placeholder `edge`, and the workflow that copies the files fills in the version. Until 2026-12-31 every build committed its version to `main`, so every branch and clone was behind a few minutes after each merge. The stable version is still committed here, once per release.
- **The files of an add-on are published after its image**, by the same build and from the same commit: the edge add-on after each build of `main`, the stable one with a release. Otherwise a new option could be offered with an image that does not know it. A correction in the texts of the stable add-on therefore also waits for the next release.

## Rejected options

- **A separate image for the add-on, based on the Alpine image of Home Assistant.** This was the plan. The reason for leaving it was not recorded. The result is one Dockerfile and one set of system packages.
- **One add-on per helper.** The plan chose one add-on on purpose: users switch on what they need.
- **Building the image in the add-on repository.** This was the plan. The image is now built next to its source, and the add-on repository only holds the description files.
- **A fixed version `edge`.** This was the plan. The version would never change, so no update would be offered.

Which services run is decided in ADR-0013 of `mimirheim_shared`.
