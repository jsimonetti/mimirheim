# Development container

This directory defines an isolated development environment for mimirheim. Its main purpose is running Claude Code with reduced permission prompts without giving it access to the rest of the host or to the open network. It also provides a standard Debian toolchain, which avoids the problems prebuilt native libraries (such as the CBC solver bundled with python-mip) have on NixOS.

The image uses the same Python base image and uv version as `container/Dockerfile`. Update both files together. It also contains the native Claude Code binary, which updates itself, and a pinned graft (`GRAFT_VERSION`) for the MCP server in `.mcp.json` and the hooks in `.claude/settings.json`.

Rebuilds take a few minutes even when every layer is cached. Most of that time is podman making a uid-shifted copy of the image for `--userns=keep-id`, once per new image. Starting an existing container is immediate. keep-id is required: without it, files written in the repository are owned by a subordinate uid on the host, and the alternative of running as container root would let the agent remove the firewall.

## Isolation properties

- Only the repository is bind-mounted, at the same absolute path as on the host. The host home directory, SSH keys, SSH agent, and GitHub credentials are not available, so the container cannot push. Review and push from the host.
- Outbound network traffic is limited to an allowlist (Anthropic and Claude Code downloads, PyPI, npm, GitHub) by `init-firewall.sh`, which runs on every container start. The rules apply only to the container's network namespace.
- Claude Code configuration and login live in the `mimirheim-claude-config` volume, separate from the host `~/.claude`. Plugins listed in `post-create.sh` (currently `mattpocock-skills` from `claude-plugins-official`) are installed there at user scope, so they exist only inside the container. Add a plugin to that list to have it reinstalled automatically after `reset`.
- Each checkout and worktree gets its own Python environment in `.venv-container/` (`UV_PROJECT_ENVIRONMENT` is a relative path), separate from any host-side `.venv`. It is gitignored.
- Commit signing is disabled inside the container through `GIT_CONFIG_*` environment variables, because the signing key is not available. Re-sign commits on the host before pushing, for example with `git rebase --exec 'git commit --amend --no-edit -S' origin/main`.

## Usage

`scripts/dev.sh` wraps the devcontainer CLI for daily use. It uses rootless podman by default; set `DEVCONTAINER_RUNTIME=docker` to use docker.

```bash
scripts/dev.sh agent              # Claude Code with --dangerously-skip-permissions
scripts/dev.sh claude             # Claude Code with normal permission prompts
scripts/dev.sh shell              # bash in the container
scripts/dev.sh test -k battery    # uv run pytest, extra args passed through
scripts/dev.sh lint               # uv run ruff check .
scripts/dev.sh check              # scripts/check.py; add "core" for the core tier
scripts/dev.sh agent -w fix-x     # Claude Code in worktree .claude/worktrees/fix-x
scripts/dev.sh test -w fix-x      # tests in that worktree
scripts/dev.sh worktrees          # git worktree list
scripts/dev.sh rebuild            # after changing the Dockerfile
scripts/dev.sh down | status | reset
```

Commands that run something in the container start it first if needed. Run `/login` the first time Claude Code starts; the login persists across rebuilds. `reset` removes the container and its volumes, including the login.

## Parallel sessions with worktrees

All sessions share one container. Give each concurrent session its own worktree with `-w NAME`: `dev.sh` creates `.claude/worktrees/NAME` on branch `worktree-NAME` if it does not exist, runs `uv sync --all-extras` in it, and starts the command there. Because the repository is mounted at its host path, the worktree works with git on the host as well. Remove it from the host with `git worktree remove .claude/worktrees/NAME` once the branch is merged.

Claude Code's own `claude --worktree` also works inside the container, but its first `uv run` installs the environment without the helper extras. Run `uv sync --all-extras` in that worktree before running the full test suite.

The underlying commands, if the script is not available:

```bash
devcontainer up   --docker-path podman --workspace-folder .
devcontainer exec --docker-path podman --workspace-folder . claude
```

## Known limitations

- graft needs its graph cache (`/graft/`, gitignored). If building it calls an external API, that host must be added to `init-firewall.sh` or the cache built on the host.
- Allowed host names are resolved when the container starts. If a service changes addresses during a long session, restart the container.
- IPv6 egress is blocked entirely.
