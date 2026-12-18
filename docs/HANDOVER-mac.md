# Handover from the Mac

What is true about this project's Mac setup and is not in the README, the specs under
`docs/superpowers/`, or the notes kept for the Unraid deployment.

**Limit of this document:** it was written from a fresh session. That session had no memory of
earlier conversations beyond the two notes about Unraid deployment, so it records only what could
be checked on the Mac and in the repo. Reasons behind past decisions, and anything tried and
dropped, are not here. If you remember any, add them.

## State of the repo when it left the Mac

- Branch `main`, in sync with `origin` (https://github.com/okets/flashforge-obico.git), 43 commits.
- Latest release: version 0.2.10 (commit `b6b7339`).
- Nothing uncommitted except a stray `.DS_Store`, which is not ignored by `.gitignore`. Add
  `.DS_Store` there on the server, or just don't copy it.

## What lived only on the Mac (not in git)

- `.venv/`: Python 3.12.11, used for running the tests. Recreate it on the server instead of
  copying it: `python3.12 -m venv .venv && .venv/bin/pip install -e .[dev]` (check the extras name
  in `pyproject.toml`).
- `.pytest_cache/`, `__pycache__/` and `src/flashforge_obico.egg-info/`: generated, safe to drop.
- `.env` is git-ignored. None was found in the project folder, so the agent's settings
  (`FF_HOST` and the rest) live in the compose file on Unraid, not on the Mac.

## Mac tooling around it

- `/usr/local/bin/docker` exists on the Mac, but the Unraid note says Docker does not run here.
  Builds happen on Unraid. Don't rely on the Mac's Docker.
- Tailscale is installed as an app (`Tailscale.app`), with no `tailscale` command on the PATH.
  Start it with `open -a Tailscale` before reaching Unraid.
- OrcaSlicer's MCP helper (`OrcaMCP.app`) is installed on the Mac. It was not part of this
  project's code. It is useful only for slicing test files to send to the printer.

## Moving it

1. Clone from GitHub on the server; nothing needed from the Mac is missing from git.
2. Keep the Unraid rule from the deployment note: a locally built image exists only on Unraid, and
   Docker Hub still has the older `latest`, so `docker compose pull` rolls the agent back.
   Push the new image to Docker Hub before the Mac stops being the place you build from.
3. The Unraid clean-up rule still applies after each build: prune orphans, the replaced image and
   build cache, never with `-a`.
