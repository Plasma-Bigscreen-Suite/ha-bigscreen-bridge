# Bigscreen Bridge — Home Assistant integration (HACS repository)

This repository is the home of the `bigscreen_bridge` custom integration and
distributes it through HACS. The TV-side bridge service it talks to lives in the
separate `bigscreen-bridge` repository
(https://github.com/Plasma-Bigscreen-Suite/bigscreen-bridge), checked out next to this one as
`../bigscreen-bridge`.

## How to change the integration

1. Edit `custom_components/bigscreen_bridge` here.
2. Run this repository's tests on Python 3.14 with `requirements-test.txt` installed:
   `pytest tests/unit tests/component`. `tests/unit` calls functions with plain objects;
   `tests/component` runs the integration in a real Home Assistant against the stand-in
   bridge in `tests/fake_bridge.py`. The tests against the real bridge are the bridge
   repository's `tests/integration`: `cd ../bigscreen-bridge && pytest tests/integration`
   (`BIGSCREEN_INTEGRATION` points them at another checkout of this repository).
   The lock is compiled with
   `uv pip compile --python-version 3.14.2 --python-platform x86_64-manylinux_2_28
   --generate-hashes --strip-extras -o requirements-test.txt requirements-test.in`.
3. If the bridge protocol changes, update `docs/protocol.md` in the bridge
   repository and keep the integration working against bridges without the change.
4. Do not bump `version` in `manifest.json` (it stays `0.0.0`) and do not tag: every
   push to `main` that passes CI is released, with the version stamped into the zip.

## Rules for this repository

- `manifest.json` keeps `domain` and `name` first and the other keys sorted;
  hassfest fails otherwise. `documentation` and `issue_tracker` point here.
- `hacs.json` states the minimum Home Assistant version. Raise it when the
  integration starts using a newer API.
- Every user-visible string lives in both `strings.json` and
  `translations/en.json`.
- The README describes only what works today. Do not list a feature until it has
  run against a real bridge.
- Never commit a pairing token, a TV address, or any other detail of one person's
  setup. Examples use `tv.local`.
- The entities are native `MediaPlayerEntity` objects. Do not add MQTT Discovery,
  and do not add a second music player: Music Assistant owns music playback.
- Expose a media player feature only when the bridge reports the matching
  capability. One exception: a player in the state `paused` whose bridge
  capabilities include `play` also exposes pause, so that a pause asked for
  while the bridge has paused the player for a voice request is kept.

## Checks

CI comes from https://github.com/shreyasajj/ci (`.github/workflows/ci.yml`): one call of the
shared `python.yml` with ruff, hassfest, HACS validation and three test levels: `unit` and
`component` from this repository, and `integration`, the bridge repository's
`tests/integration`. `scripts/ci-install.sh` installs per job: `requirements-test.txt` for
unit and component; for integration, a shallow checkout of the bridge (a same-named branch
when there is one, else `main`) with the bridge's lock. Put a new test in the level it belongs
to rather than adding a job. The required check is `report / CI passed`; it requires 100%
combined line coverage of `custom_components/bigscreen_bridge` over the three levels.

## Shared CI rules

- Use conventional commit messages (`feat:`, `fix:`, `docs:` ...); they drive releases.
- Never mention Claude, Claude Code or Anthropic in commits, pull requests, code or docs. Do not add
  `Co-Authored-By` lines or "Generated with" lines.
- Third-party actions are pinned to a full commit SHA and run on node24.
- Every dependency CI installs is pinned, indirect ones included: lock files (`package-lock.json`,
  pip-compile output with hashes, Gradle versions), never a bare `pip install <name>` or a `>=`
  range at install time. New releases arrive only through Dependabot, after its 7-day cooldown.
- Reporting stays read-only: report jobs read and comment, they never change the repository.
