# Repository conventions

- The supported public API is what `sonosify/__init__.py` exports. Import a name there
  and list it in `__all__`, never with a same-name alias. Do not export endpoint URLs,
  environment-variable names, cache-path helpers, or similar unless callers need them.
- Prefix names used only in their own module with `_`, except `logger`. Shared names,
  modules, and packages have no prefix.
- Import neighbours with one dot and everything else absolutely, never with `..`.
- Do not write comments. Only protocols, abstract classes, and Pydantic models have
  docstrings. Put player and protocol quirks into `docs/design-notes.md`.
- Before finishing a change, run every command under "Matching CI" in
  `CONTRIBUTING.md`. The skill in `.agents/skills/smelt/` explains the rules. Fix
  findings instead of weakening `smelt.yml`; a deliberate exception goes at the
  affected statement as `# smelt: ignore[family/rule] -- reason`. Never edit the skill
  or `.smelt/style.yml`.
- Document user-visible changes in `CHANGELOG.md` under `Unreleased`.
