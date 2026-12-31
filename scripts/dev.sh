#!/usr/bin/env bash
#
# Host-side wrapper for the mimirheim development container.
#
# Wraps the devcontainer CLI so that day-to-day commands are short. The
# container definition lives in .devcontainer/; see .devcontainer/README.md
# for its isolation properties. This script only starts, stops and runs
# commands in that container; it does not change the container definition.
#
# The container runtime defaults to podman. Set DEVCONTAINER_RUNTIME=docker
# to use docker instead.
#
# Usage: scripts/dev.sh <command> [args...]   (run without arguments for help)

set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
RUNTIME="${DEVCONTAINER_RUNTIME:-podman}"
VOLUMES=(mimirheim-claude-config mimirheim-uv-cache)

# The devcontainer CLI emits a Node deprecation warning on every call.
export NODE_OPTIONS="${NODE_OPTIONS:+${NODE_OPTIONS} }--no-deprecation"

usage() {
    cat <<EOF
Usage: scripts/dev.sh <command> [-w NAME] [args...]

Commands:
  up                Start the container (builds it on first use)
  claude [args]     Run Claude Code with normal permission prompts
  agent [args]      Run Claude Code with --dangerously-skip-permissions
  shell             Open a bash shell in the container
  exec <cmd...>     Run an arbitrary command in the container
  test [args]       Run uv run pytest (extra args are passed to pytest)
  lint              Run uv run ruff check .
  check [core]      Run scripts/check.py: lint, import boundaries, specs, types,
                    the contract snapshot and tests
  worktrees         List git worktrees
  rebuild           Rebuild the image and recreate the container
  down              Stop the container
  status            Show the container state
  reset             Remove the container and all its volumes (asks first)

Commands that run something in the container start it first if needed.

-w NAME (claude, agent, shell, exec, test, lint, check) runs the command in the git
worktree .claude/worktrees/NAME on branch worktree-NAME, creating both if
needed and syncing that worktree's venv first. Several sessions can run at
once, each in its own worktree. Remove a finished worktree from the host with
git worktree remove .claude/worktrees/NAME.

Runtime: ${RUNTIME} (override with DEVCONTAINER_RUNTIME)
EOF
}

devcontainer_cli() {
    # CLI options must precede the command for `exec`; anything after the
    # first positional argument is passed to the command in the container.
    local subcommand="$1"
    shift
    devcontainer "${subcommand}" --docker-path "${RUNTIME}" \
        --workspace-folder "${ROOT}" "$@"
}

container_id() {
    "${RUNTIME}" ps -aq --filter "label=devcontainer.local_folder=${ROOT}"
}

is_running() {
    [[ -n "$("${RUNTIME}" ps -q --filter "label=devcontainer.local_folder=${ROOT}")" ]]
}

up() {
    # devcontainer up prints a JSON result line; keep only failures visible.
    local log
    log="$(mktemp)"
    if ! devcontainer_cli up "$@" >"${log}" 2>&1; then
        cat "${log}" >&2
        rm -f "${log}"
        echo "ERROR: devcontainer up failed" >&2
        exit 1
    fi
    grep -E "Firewall active|ERROR" "${log}" || true
    rm -f "${log}"
}

ensure_up() {
    if ! is_running; then
        echo "Starting development container"
        up
    fi
}

# Runs inside the container: prepare the worktree, then exec the command in it.
# The repository is mounted at the same path as on the host, so the absolute
# paths git records for a worktree are valid on both sides.
# shellcheck disable=SC2016
WORKTREE_SCRIPT='
set -euo pipefail
root="$1"; name="$2"; shift 2
dir="${root}/.claude/worktrees/${name}"
branch="worktree-${name}"
if [[ ! -e "${dir}/.git" ]]; then
    if git -C "${root}" show-ref --verify --quiet "refs/heads/${branch}"; then
        git -C "${root}" worktree add "${dir}" "${branch}"
    else
        git -C "${root}" worktree add -b "${branch}" "${dir}"
    fi
fi
# .scratch is untracked, so git does not carry it into a worktree. Link the main
# checkout copy so that all worktrees share one set of tickets.
if [[ -d "${root}/.scratch" && ! -e "${dir}/.scratch" && ! -L "${dir}/.scratch" ]]; then
    ln -s "${root}/.scratch" "${dir}/.scratch"
fi
cd "${dir}"
# uv run syncs without extras, so the full environment is synced explicitly.
uv sync --all-extras --quiet
exec "$@"
'

# Worktree name selected with -w, or empty for the main checkout.
WORKTREE=""

run() {
    ensure_up
    if [[ -z "${WORKTREE}" ]]; then
        devcontainer_cli exec "$@"
    else
        devcontainer_cli exec bash -c "${WORKTREE_SCRIPT}" worktree \
            "${ROOT}" "${WORKTREE}" "$@"
    fi
}

cmd="${1:-help}"
shift || true

if [[ "${1:-}" == "-w" || "${1:-}" == "--worktree" ]]; then
    WORKTREE="${2:-}"
    if [[ ! "${WORKTREE}" =~ ^[A-Za-z0-9][A-Za-z0-9._-]*$ ]]; then
        echo "ERROR: -w needs a name of letters, digits, '.', '_' or '-'" >&2
        exit 2
    fi
    shift 2
fi

case "${cmd}" in
    up)
        up
        ;;
    claude)
        run claude "$@"
        ;;
    agent)
        run claude --dangerously-skip-permissions "$@"
        ;;
    shell)
        run bash -l
        ;;
    exec)
        if [[ $# -eq 0 ]]; then
            echo "ERROR: exec needs a command" >&2
            exit 2
        fi
        run "$@"
        ;;
    test)
        run uv run pytest "$@"
        ;;
    lint)
        run uv run ruff check .
        ;;
    check)
        run uv run python scripts/check.py "$@"
        ;;
    worktrees)
        git -C "${ROOT}" worktree list
        ;;
    rebuild)
        up --remove-existing-container
        ;;
    down)
        id="$(container_id)"
        if [[ -n "${id}" ]]; then
            "${RUNTIME}" stop "${id}" >/dev/null
            echo "Stopped ${id}"
        else
            echo "No development container found"
        fi
        ;;
    status)
        id="$(container_id)"
        if [[ -n "${id}" ]]; then
            "${RUNTIME}" ps -a --filter "id=${id}" \
                --format "{{.ID}}  {{.Status}}  {{.Image}}"
        else
            echo "No development container found"
        fi
        ;;
    reset)
        read -r -p "Remove the container and volumes ${VOLUMES[*]}? This deletes the Claude login. [y/N] " answer
        if [[ "${answer}" != [yY] ]]; then
            echo "Aborted"
            exit 0
        fi
        id="$(container_id)"
        if [[ -n "${id}" ]]; then
            "${RUNTIME}" rm -f "${id}" >/dev/null
        fi
        "${RUNTIME}" volume rm -f "${VOLUMES[@]}" >/dev/null
        echo "Container and volumes removed"
        ;;
    help | -h | --help)
        usage
        ;;
    *)
        echo "ERROR: unknown command '${cmd}'" >&2
        usage >&2
        exit 2
        ;;
esac
