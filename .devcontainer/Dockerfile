# syntax=docker/dockerfile:1
#
# Mimirheim development container
#
# A Debian-based development environment for running Claude Code (and any
# other tooling) against this repository in isolation. It is not the
# production image; see container/Dockerfile for that.
#
# The Python base image and the uv binary carry the same digests as
# container/Dockerfile, so tests run against the interpreter that ships in
# production. Update both files together.
#
# Usage is documented in .devcontainer/README.md.

FROM ghcr.io/astral-sh/uv:0.13.17@sha256:8378047194bd6f361220fb1a9af9cebb3f348ae967f2c7d5997d47fc3dd64fe9 AS uvbin
FROM node:22-bookworm-slim AS nodebin

FROM python:3.14-slim-bookworm@sha256:b295aff0442bf828c71e01c8e6f4eab2076635fd84acc31099132efda6baffb7

# nftables and dnsutils are used by init-firewall.sh. The firewall uses
# nftables sets rather than iptables plus ipset because a rootless container
# cannot load the ip_set kernel module, while nf_tables is normally loaded.
RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        ca-certificates \
        curl \
        dnsutils \
        git \
        iproute2 \
        jq \
        less \
        nftables \
        procps \
        sudo \
    && rm -rf /var/lib/apt/lists/*

COPY --from=uvbin /uv /uvx /usr/local/bin/

# Node.js is required by graft (the MCP server in .mcp.json) and by the graft
# statusline and hooks configured in .claude/settings.json. Claude Code itself
# is a native binary and does not need it.
COPY --from=nodebin /usr/local/bin/node /usr/local/bin/node
COPY --from=nodebin /usr/local/lib/node_modules /usr/local/lib/node_modules
RUN ln -s ../lib/node_modules/npm/bin/npm-cli.js /usr/local/bin/npm \
    && ln -s ../lib/node_modules/npm/bin/npx-cli.js /usr/local/bin/npx

# The dev user has uid 1000 so that, combined with podman --userns=keep-id,
# files written into the bind-mounted workspace are owned by the host user.
# sudo is restricted to the firewall script.
ARG USERNAME=dev
ARG USER_UID=1000
RUN useradd --create-home --uid "${USER_UID}" --shell /bin/bash "${USERNAME}" \
    && echo "${USERNAME} ALL=(root) NOPASSWD: /usr/local/bin/init-firewall.sh" \
        > /etc/sudoers.d/firewall \
    && chmod 0440 /etc/sudoers.d/firewall

COPY init-firewall.sh /usr/local/bin/init-firewall.sh
RUN chmod 0755 /usr/local/bin/init-firewall.sh

# Pre-create the named-volume mount points with the right owner. Podman copies
# the ownership of an image directory into a new, empty named volume.
RUN install -d -o "${USERNAME}" -g "${USERNAME}" \
        /home/${USERNAME}/.claude \
        /home/${USERNAME}/.cache \
        /home/${USERNAME}/.cache/uv \
        /home/${USERNAME}/.npm-global

USER ${USERNAME}

# UV_PROJECT_ENVIRONMENT is relative, so uv resolves it against the root of
# whichever checkout it runs in. Every git worktree gets its own venv, and none
# of them collides with a host-side .venv in the bind-mounted repository.
# UV_PYTHON_DOWNLOADS=never makes uv fail instead of silently downloading an
# interpreter other than the base image's Python.
# CLAUDE_CONFIG_DIR keeps .claude.json inside the persisted volume.
ENV UV_PYTHON=/usr/local/bin/python3.14 \
    UV_PYTHON_DOWNLOADS=never \
    UV_PROJECT_ENVIRONMENT=.venv-container \
    UV_LINK_MODE=copy \
    UV_CACHE_DIR=/home/${USERNAME}/.cache/uv \
    NPM_CONFIG_PREFIX=/home/${USERNAME}/.npm-global \
    CLAUDE_CONFIG_DIR=/home/${USERNAME}/.claude \
    PATH=/home/${USERNAME}/.local/bin:/home/${USERNAME}/.npm-global/bin:${PATH}

# graft is pinned; bump the version deliberately.
ARG GRAFT_VERSION=0.34.1
RUN npm install -g "@nanonets/graft@${GRAFT_VERSION}" \
    && npm cache clean --force

# The native Claude Code build is a single binary, much smaller than the npm
# package. It updates itself from downloads.claude.ai, which init-firewall.sh
# allows. The installer uses a throwaway config directory: podman seeds a new
# named volume with the image's contents, so anything written to ~/.claude
# here would end up in the mimirheim-claude-config volume.
RUN curl -fsSL https://claude.ai/install.sh \
        | CLAUDE_CONFIG_DIR=/tmp/claude-install bash \
    && rm -rf /tmp/claude-install \
    && claude --version
