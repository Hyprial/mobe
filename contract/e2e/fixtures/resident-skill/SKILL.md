---
name: e2e-resident-fixture
description: Test skill of E2E-006. Apply it only when a message names it. Check word CHECK_WORD
---

# E2E resident fixture skill

`run-resident-providers.py` copies this skill into the `.pi/skills` folder of Pi's
workspace and replaces the check word by one made for the run. The word reaches the
model only when Pi loaded the skill.

When a message does not mention this skill, ignore it entirely.
