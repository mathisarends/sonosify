# Repository conventions

- Prefix module-level constants, helpers, and other symbols with `_` when they
  are not part of the supported public API. Do not define `__all__`; distinguish
  public and private APIs through naming alone. Do not re-export endpoint URLs,
  environment-variable names, cache-path helpers, or similar implementation
  details unless callers genuinely need them as part of the supported API.
- Name modules and packages without a leading underscore; the symbols inside
  carry the privacy.
- The module logger is always named `logger`, without the prefix.
- Do not add comments or docstrings that merely repeat a class name, function
  name, parameter list, return type, or immediately visible control flow in
  prose. Document rationale, constraints, security implications, protocol
  details, and other non-obvious behavior only.
- Export a name from a package by importing it under its own alias
  (`from .client import SonosClient as SonosClient`).
- `smelt.yml` is the architecture and convention policy. Run
  `uv run smelt check --fail-on warning` before finishing a change, next to ruff,
  mypy and pytest, and use the skill in `.agents/skills/smelt/` for rule details.
  Fix findings instead of weakening a rule; a deliberate exception goes on the
  affected line as `# smelt: ignore[CODE] -- reason`. Never edit the generated
  skill files.
- Document user-visible changes in `CHANGELOG.md` under `Unreleased`.
