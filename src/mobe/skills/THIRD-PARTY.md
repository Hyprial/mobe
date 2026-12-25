# Third-party skills

These skills are vendored from upstream projects. Do not edit them locally without
recording the divergence here.

## `stc/` — Simplified Technical Chinese (STC)

- Source: https://github.com/daimonia-ai/STC-Simplified-Technical-Chinese
- Version: skill `0.2.3` (`node src/mobe/skills/stc/tools/cli.mjs --version`).
- Local change (#29): resolve both entry paths in `tools/build-web.mjs` so a
  symlinked invocation runs the builder. Covered by `tools/test/web.test.mjs`.
- License: rules and dictionary under CC BY 4.0; code (CLI, skill tooling) under MIT.
  No license file is vendored in `stc/`. The license is declared in
  `stc/package.json` (`"license": "(CC-BY-4.0 AND MIT)"`); see the upstream
  repository above for the license texts.
- Purpose: Chinese writing rules for agent output — answer first, drop filler, keep
  terms consistent, keep facts and stated uncertainty; three-part task receipt
  (done / need-you / fyi).
- Scope: generation, review and rewriting of Chinese text. It does not decide facts,
  and `stc check` only reports issues its rules can decide mechanically.

## `ste100/` — ASD-STE100 Simplified Technical English

- Source: https://github.com/danyuchn/asd-ste100-skill
- Version: skill `0.4.0` (`version` in `ste100/SKILL.md` frontmatter). The upstream
  commit is not recorded.
- License: `ste100/LICENSE`.
- Purpose: English counterpart. Two modes: strict for procedures, error messages,
  tool docs, agent-facing instructions and safety text; STE-flavored for README,
  PR descriptions and changelog prose (structure rules apply, vocabulary rules relaxed).
- Scope: English output only.

Both skills are advisory text rules. They do not gate messages, permissions or
admission; enforcement belongs to the components that own those decisions.
