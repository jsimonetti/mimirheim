# ADR-0006: One user for the whole container

Status: accepted
Date: 2027-01-01

## Context

The image runs mimirheim and all helpers under s6-overlay (ADR-0002). By default they run as root in the container. Some users do not want that. There are two ways to avoid it: run the whole container as another user, or give each process its own user.

## Decision

- **All services in a container run as the same user.** The run scripts do not change user.
- **The operator chooses that user**, with `--user` or with a rootless container runtime. s6-overlay supports both, so the image has no setting of its own for it.
- **The default stays root.** Existing installations keep working, and the Home Assistant add-on needs no change.

`container/README.md` describes how to use it.

## Rejected options

- **A user per process.** All services share `/config`, and a save replaces a file through a temporary file in the same directory (ADR-0015 of `mimirheim_shared`). So every program that saves needs write access to the directory, and with that access it can also replace the files of the others. Separate users would therefore protect little, unless each service also gets its own directory. That would change the layout of every installation. s6-overlay recommends separate users for images with more than a few services. We deviate from that for this reason. A user who wants separation can run each service in its own container, with its own user and mounts.

## Known limitations

- With `--user`, s6-overlay uses a setuid program at the start to give `/run` to the chosen user. The option `no-new-privileges` blocks this, and the container then stops at the start, unless `/run` already belongs to that user.
- The operator must give the chosen user access to the mounted directories. The image does not change their owner.
- s6-overlay calls its support for other users than root limited. The parts that it names (`fix-attrs`, `logutil-service` and the syslogd emulation) are not used in this image.
- No automated test starts the image as another user.
