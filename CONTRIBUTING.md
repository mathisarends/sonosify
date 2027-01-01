# Contributing to sonosify

Thanks for taking the time to contribute. This document covers everything you
need to set up a development environment, run the checks CI enforces, and get
a pull request merged.

## Requirements

- Python 3.13 or 3.14
- [uv](https://docs.astral.sh/uv/) for dependency management and running commands
- A Sonos speaker (or a few) on the same local network for manual/integration testing

## Getting set up

Clone the repository and install the `dev` dependency group (pytest, ruff,
mypy, smelt, pre-commit):

```powershell
uv sync --dev
```

Install the pre-commit hooks so formatting, linting, and architecture issues are
caught before they reach CI:

```powershell
uv run pre-commit install
```

## Running the test suite

```powershell
uv run pytest
```

Tests live under `tests/` and mirror the package layout in `sonosify/`. Prefer
unit tests that don't require real hardware; if a change needs verification
against an actual Sonos speaker, note that in the pull request description.

Write asynchronous tests as `async def test_...`; `pytest-asyncio` runs them.
Test through the public API and observable behavior. `smelt` rejects access to
`_` names; a test may import the internal modules it mirrors, such as
`sonosify.clip.server`.

## Linting and formatting

The project uses [ruff](https://docs.astral.sh/ruff/) for both linting and
formatting. `pyproject.toml` extends the settings in `.smelt/ruff.toml`:

```powershell
uv run ruff check .
uv run ruff format .
```

CI checks both without modifying files. Ruff also formats the Python blocks in
Markdown files.

## Type checking

The package ships `py.typed`, so its annotations are part of the public API.
[mypy](https://mypy-lang.org/) checks them in strict mode:

```powershell
uv run mypy
```

## Architecture and conventions

[smelt](https://github.com/mathisarends/smelt) checks what ruff cannot see:
layers and their allowed dependencies, third-party imports per layer, naming and
visibility conventions, and test quality. The policy is `smelt.yml`. It extends the
shared settings in `.smelt/style.yml` and adds the layers of this library.

```powershell
uv run smelt style sync --check --active    # whether the House Style is current and in use
uv run smelt check                          # the whole project, as CI does
uv run smelt check --staged                 # only what you are about to commit
uv run smelt explain layout/definition-order  # why a rule exists and how to fix a finding
uv run smelt context sonosify/clip --guide  # the rules for what you are editing
uv run smelt config show --sources          # every rule and where it is set
```

There is no debt baseline: every finding is fixed. An exception needs a reason that
states a fact about the code, either on the line
(`# smelt: ignore[layout/definition-order] -- reason`) or, for a whole module, under
`ignore` in `smelt.yml`. Add new modules to a layer in `smelt.yml`; a module without
one fails the check.

The policy forbids comments, and docstrings except on protocols, abstract classes,
and Pydantic models, whose docstrings end up in their JSON schema. Say it with a name,
a type, or a test. What a speaker does that no name can tell belongs in
[`docs/design-notes.md`](docs/design-notes.md).

`.smelt/style.yml` and the agent skill under `.agents/skills/smelt/` are generated. Do
not edit them. To upgrade, raise the `smelt-cli` pin in `pyproject.toml`, then run:

```powershell
uv lock
uv run smelt style sync
uv run smelt skill install --force
```

## Matching CI

CI (`.github/workflows/ci.yml`) runs the Smelt and Ruff checks once, and `mypy` and
`pytest` on Python 3.13 and 3.14. On Windows and macOS it runs the
tests only, because socket behavior differs there.
Running the same commands locally before pushing will catch almost everything CI
would flag:

```powershell
uv run smelt style sync --check --active
uv run ruff check --no-fix --no-fix-only
uv run ruff format --check
uv run smelt check
uv run mypy
uv run pytest
```

## Publishing a release

On [PyPI's Publishing page for sonosify](https://pypi.org/manage/project/sonosify/settings/publishing/),
register a GitHub Actions Trusted Publisher with these values.

| Field | Value |
| --- | --- |
| Owner | `mathisarends` |
| Repository name | `sonosify` |
| Workflow name | `release.yml` |
| Environment name | `pypi` |

In GitHub, configure the `pypi` environment to allow only deployment tags
matching `v*`.

Update `project.version` in `pyproject.toml` to a version that is new to PyPI,
run `uv lock`, and merge those files and the changelog update into `main`.
Publish a GitHub Release with the matching `v<version>` tag on the release
commit. The Release workflow runs CI, builds and verifies both distributions,
and publishes them to PyPI with attestations via OpenID Connect.

To run the checks and build without uploading to PyPI, dispatch the Release
workflow from `main` in GitHub Actions.

## Project layout

- `sonosify/client.py` — speaker commands and client lifecycle
- `sonosify/controller.py` — managed clients of one household
- `sonosify/discovery.py` — finding players; `ssdp.py` searches the network and
  `zone_groups.py` parses the household's topology
- `sonosify/topology.py` — snapshot of speakers and groups
- `sonosify/models.py` — shared data models and playback enums
- `sonosify/soap.py`, `sonosify/didl.py` — UPnP transport and metadata
- `sonosify/protocol.py` — internal UPnP routes, Control API namespaces and payloads
- `sonosify/parsing.py` — shared internal XML, header, and scalar parsing helpers
- `sonosify/network.py` — choosing the local address that reaches a player
- `sonosify/playback.py` — internal shuffle/repeat mapping
- `sonosify/clip/` — audio clips: models and options, `player.py` for playback,
  `media.py` for hosted and streamed audio, `server.py` and `websocket.py` for I/O
- `sonosify/events/` — event models, services, parsing, and subscriptions
- `examples/` — small runnable scripts demonstrating the core API
- `docs/audio-clips.md`, `docs/events.md` — guides to clips and live events
- `docs/design-notes.md` — why the code works around players the way it does
- `tests/` — the test suite

Names used only in their own module start with `_`. The supported public API is what
`sonosify/__init__.py` exports; other names without `_` are shared between modules and
may change. Keep transport
response models with the other shared models instead of adding them to the
client. Add protocol routes to the service catalog so paths and URNs stay
paired.

## Making changes

- Keep pull requests focused; unrelated refactors make review harder.
- Add or update tests for any behavior change.
- Update `README.md` or the guide in `docs/` if you add, rename, or remove a
  public API symbol, and keep the exports of `sonosify/__init__.py` complete. A
  name is exported by importing it (`from .client import SpeakerClient`) and
  listing it in `__all__`.
- Record user-visible changes in `CHANGELOG.md` under `Unreleased`, with a
  migration note if they break callers.
- Conventional, descriptive commit messages (e.g. `fix(client): ...`,
  `feat(events): ...`) are appreciated but not required.

## Reporting issues

Open an issue with as much detail as you can: Sonos model(s) involved, the
code path involved, and expected vs. actual behavior.
