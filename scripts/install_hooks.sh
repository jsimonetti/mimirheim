#!/usr/bin/env bash
#
# Copy the hooks in .githooks/ into the local git hooks directory.
#
# Copies are used instead of core.hooksPath so that the hooks also run on
# branches that do not contain .githooks/. Rerun this after changing a hook.
# An existing hook that differs is left alone and reported.

set -euo pipefail

cd "$(git rev-parse --show-toplevel)"
target="$(git rev-parse --git-path hooks)"
mkdir -p "${target}"

for hook in .githooks/*; do
    dest="${target}/$(basename "${hook}")"
    if [[ -e "${dest}" ]] && ! cmp -s "${hook}" "${dest}"; then
        echo "Not replaced, differs from ${hook}: ${dest}" >&2
        exit 1
    fi
    install -m 755 "${hook}" "${dest}"
    echo "Installed ${dest}"
done
