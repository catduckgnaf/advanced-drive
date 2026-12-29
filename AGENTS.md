# Working on Advanced Drive (for coding agents)

Advanced Drive is a Hermes Agent plugin with a Python backend on the gateway and one page in Hermes Desktop. It registers no tools, hooks or commands.

## Where things are recorded

- Features, settings, installation and disclosure: [README.md](README.md)
- Version history: [CHANGELOG.md](CHANGELOG.md)
- Bugs and planned work: GitHub issues
- Exact CI steps and Hermes versions: [.github/workflows](.github/workflows)
- Version numbering: [VERSIONING.md](https://github.com/catduckgnaf/.github/blob/main/VERSIONING.md)

Keep task lists, status updates and roadmaps out of this file.

## Where code goes

- `dashboard/plugin_api.py`: HTTP routes only
- `core.py`: settings, drives, listings and previews
- `fsops.py`: changes to files on a drive
- `configdrive.py`: Hermes config drive, secret masking and save checks
- `vault.py`: Obsidian notes
- `desktop/plugin.src.js`, `desktop/*.mjs`: the page and its helpers
- `desktop/plugin.js`: generated; never edit by hand
- `scripts/`: the bundle build and its SDK surface patches
- `plugin.yaml`, `dashboard/manifest.json`: metadata and settings schema

## Rules that must hold

- Drives ship read-only. The backend must refuse writes unless the drive's effective mode is `write`. `core._mode` resolves it: a drive's own `mode` always wins, a drive without one takes `default_mode` (ships as `read`), a `hermes-config` drive needs its own `mode: write`, and `hermes-soul` is always read-only. Under `shared_settings`, `default_mode` comes from the root profile, never from the profile that shares it. A check in the page is not enough.
- Turning write on, for one drive or as the default, asks for confirmation in the page. Switching a drive to read-only stores `mode: read`.
- Keep paths inside their drive. File requests name a drive by key. Route writes through `fsops.py`, never through a symlink. Only a conflict-checked text save may replace an existing file.
- Never list credential files on the config drive. Mask secret values before they reach the page.
- Save settings through Hermes' config functions, never `save_config()`.
- Keep route handlers as plain `def` so a slow mount cannot block the event loop.
- Treat file content as untrusted. It must not run code, load remote resources or style the rest of the app.

When changing any of these behaviors, include a regression test that fails without the change.

## Compatibility

- `requires_hermes` in `plugin.yaml` sets the minimum version. The Tests workflow runs the releases in its matrix; Catalog validate runs Hermes `main`. Keep a fallback for the minimum version when using a newer API, as `core.py` does for `user_config_edit`.
- Never patch Hermes core. Keep the README's “Core modules used” section in sync with Hermes imports.
- The page imports only `@hermes/plugin-sdk`, `react` and `react/jsx-runtime` at runtime. No dynamic code evaluation, dynamic import or script injection. If a patch in `scripts/sdk-surface.mjs` stops matching, fix the patch rather than loosening the check.
- Writes require a POSIX gateway. Elsewhere, and in folders that would refuse a write, the page says why and offers no write buttons.
- Give new settings defaults and keep them optional.

## Checks

Page (Node 22): run `npm ci`, `npm run build` and `node --test tests/*.test.mjs`. The committed `desktop/plugin.js` must match the build. Newer npm needs `npm ci --allow-remote=all`. Add new page test files to `.github/workflows/tests.yml`, which names each one.

Backend, with a sibling hermes-agent checkout set up as in the Tests workflow: `PYTHONPATH=../hermes-agent ../hermes-agent/.venv/bin/python -m pytest -q`

Catalog rules, from that checkout with `HERMES_HOME` set to an empty folder: `.venv/bin/python -m hermes_cli.main plugins validate /path/to/advanced-drive`

Report only the checks you ran and say whether you tried the page in Hermes Desktop.

## Pull requests and releases

- Keep each pull request into `main` to one topic. Require green checks, an approving review on the current commit and all conversations resolved.
- Update the README's Disclosure section when routes, files read or written, network use or Hermes imports change.
- Do not bump the version or run Version bump unless the task is a release: it tags and publishes. A release PR sets the same version in `plugin.yaml`, `dashboard/manifest.json`, `package.json` and `package-lock.json` and adds the CHANGELOG section. The workflow itself updates only `package.json`.
- The Hermes plugin catalog pins one commit. Change that pin through a separate PR to NousResearch/hermes-agent.

## Related repositories

- NousResearch/hermes-agent: host, plugin SDK and catalog rules
- catduckgnaf/hermes-advanced-plugins: other Advanced plugins, released separately
- catduckgnaf/hermes-advanced-vault: archived; its reader lives on in `vault.py`
- catduckgnaf/.github: version rule and reusable Version bump workflow
