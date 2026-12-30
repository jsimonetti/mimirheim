#!/usr/bin/env bash
#
# One-time setup for a newly created mimirheim development container.
#
# Run by devcontainer.json as postCreateCommand, from the workspace root.
# Every step is idempotent, so rerunning it on an existing container is safe.
#
# Claude Code plugins are installed at user scope, which lives in the
# mimirheim-claude-config volume. They are therefore available only inside
# the container and do not affect host sessions or the committed
# .claude/settings.json.

set -euo pipefail

PLUGINS=(
    mattpocock-skills@claude-plugins-official
)

uv sync --all-extras

scripts/install_hooks.sh

for plugin in "${PLUGINS[@]}"; do
    claude plugin install "${plugin}" --scope user
done
