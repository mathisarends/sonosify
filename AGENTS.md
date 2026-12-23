# Repository conventions

- The supported public API is what `sonosify/__init__.py` exports. Export a name by
  importing it under its own alias (`from .client import SpeakerClient as SpeakerClient`)
  and do not define `__all__`. Do not export endpoint URLs, environment-variable
  names, cache-path helpers, or similar details unless callers need them.
- Prefix names used only in their own module with `_`. Names shared between modules
  have no prefix, and neither do modules and packages.
- Import neighbours with one dot and everything else absolutely, never with `..`.
- The module logger is always named `logger`, without the prefix.
- Do not write comments. Only protocols, abstract classes, and Pydantic models have
  docstrings. Express rationale through names, types, and tests; player and protocol
  quirks that these cannot tell go into `docs/design-notes.md`.
- `smelt.yml` is the architecture and convention policy. Run
  `uv run smelt check --fail-on warning` before finishing a change,
  next to ruff, mypy and pytest, and use the skill in `.agents/skills/smelt/` for rule
  details. Fix findings instead of weakening a rule; a deliberate exception goes on the
  affected line as `# smelt: ignore[family/rule] -- reason`. Never edit generated
  files: the skill, `smelt.base.yml`, `ruff.base.toml`.
- Document user-visible changes in `CHANGELOG.md` under `Unreleased`.
