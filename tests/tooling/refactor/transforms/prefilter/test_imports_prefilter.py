"""Behaviour and performance-pin tests for import transform prefiltering."""

from __future__ import annotations

import unittest
from unittest import mock

from scripts.refactor.transforms import imports
from scripts.refactor.transforms.common import Rule
from scripts.refactor.transforms.parsing import ParsedPython
from tests.tooling.refactor.support._helpers import RepoFixture, standard_repo


def _make_rule(**kwargs) -> Rule:
    base = {
        "rule_id": "t.prefilter",
        "kind": "import_symbol",
        "stage": "S1",
        "status": "approved",
        "expected_matches": 1,
        "reason": "prefilter test",
    }
    base.update(kwargs)
    return Rule(base)


class ImportsPrefilterBehaviourTests(RepoFixture):
    """Behaviour pins that must pass before and after the prefilter change."""

    def setUp(self) -> None:
        super().setUp()
        standard_repo(self.root)

    def _run(self, **kwargs):
        rule = _make_rule(**kwargs)
        ws, ctx = self.build_workspace()
        outcome = imports.apply_rule(rule, ctx)
        if outcome.status != "refused":
            ws.materialize()
        return outcome, ws, ctx

    def test_relative_import_of_old_module_still_rewritten(self) -> None:
        self.write(
            "src/mobe/daemon/sub/user.py",
            "from ..core import Pump\n\nx = Pump()\n",
        )
        outcome, _, _ = self._run(
            old_module="mobe.daemon.core",
            old_symbol="Pump",
            new_module="mobe.kernel.contracts",
            new_symbol="Pump",
        )
        self.assertEqual(outcome.status, "applied", outcome.diagnostics)
        self.assertEqual(
            self.assertRead("src/mobe/daemon/sub/user.py"),
            "from ...kernel.contracts import Pump\n\nx = Pump()\n",
        )

    def test_relative_import_module_mode_still_rewritten(self) -> None:
        self.write(
            "src/mobe/daemon/sub/user.py",
            "from ..core import Pump\n\nx = Pump()\n",
        )
        outcome, _, _ = self._run(
            kind="import_module",
            old_module="mobe.daemon.core",
            old_symbol=None,
            new_module="mobe.kernel.contracts",
            new_symbol=None,
        )
        self.assertEqual(outcome.status, "applied", outcome.diagnostics)
        self.assertEqual(
            self.assertRead("src/mobe/daemon/sub/user.py"),
            "from ...kernel.contracts import Pump\n\nx = Pump()\n",
        )

    def test_import_pkg_old_as_alias_symbol_rewritten(self) -> None:
        self.write(
            "src/mobe/agents/aliased.py",
            "import mobe.core.app.core as core_alias\n\nx = core_alias.Pump()\n",
        )
        outcome, _, _ = self._run(
            old_module="mobe.core.app.core",
            old_symbol="Pump",
            new_module="mobe.kernel.contracts",
            new_symbol="Pump",
        )
        self.assertEqual(outcome.status, "applied", outcome.diagnostics)
        rewritten = self.assertRead("src/mobe/agents/aliased.py")
        self.assertIn("import mobe.kernel.contracts\n", rewritten)
        self.assertIn("x = mobe.kernel.contracts.Pump()\n", rewritten)

    def test_star_import_still_refused_without_symbol_token(self) -> None:
        self.write(
            "src/mobe/agents/star.py",
            "from mobe.core.app.core import *\n\nx = 1\n",
        )
        outcome, _, _ = self._run(
            old_module="mobe.core.app.core",
            old_symbol="Pump",
            new_module="mobe.kernel.contracts",
            new_symbol="Pump",
        )
        self.assertRefused(outcome, "STAR-IMPORT-SYMBOL")

    def test_star_import_without_space_still_refused(self) -> None:
        self.write(
            "src/mobe/agents/star_compact.py",
            "from mobe.core.app.core import*\n\nx = 1\n",
        )
        outcome, _, _ = self._run(
            old_module="mobe.core.app.core",
            old_symbol="Pump",
            new_module="mobe.kernel.contracts",
            new_symbol="Pump",
        )
        self.assertRefused(outcome, "STAR-IMPORT-SYMBOL")

    def test_relative_star_import_still_refused(self) -> None:
        self.write(
            "src/mobe/daemon/sub/star_rel.py",
            "from ..core import *\n\nx = 1\n",
        )
        outcome, _, _ = self._run(
            old_module="mobe.daemon.core",
            old_symbol="Pump",
            new_module="mobe.kernel.contracts",
            new_symbol="Pump",
        )
        self.assertRefused(outcome, "STAR-IMPORT-SYMBOL")

    def test_new_form_count_includes_from_and_plain_module_import(self) -> None:
        self.write(
            "src/mobe/agents/from_new.py",
            "from mobe.kernel.contracts import Pump\n\nx = Pump\n",
        )
        self.write(
            "src/mobe/agents/import_new.py",
            "import mobe.kernel.contracts\n\nx = 1\n",
        )
        outcome, _, _ = self._run(
            old_module="mobe.core.app.core",
            old_symbol="Pump",
            new_module="mobe.kernel.contracts",
            new_symbol="Pump",
        )
        self.assertEqual(outcome.status, "already_done", outcome.diagnostics)
        self.assertEqual(outcome.new_form_count, 2)

    def test_unrelated_file_with_only_last_segment_untouched(self) -> None:
        original = "core = 'unrelated'\n\n\ndef keep(*args, **kwargs):\n    return core, args, kwargs\n"
        self.write("src/mobe/agents/noise.py", original)
        self.write(
            "src/mobe/agents/real.py",
            "from mobe.core.app.core import Pump\n\nx = Pump()\n",
        )
        outcome, _, _ = self._run(
            old_module="mobe.core.app.core",
            old_symbol="Pump",
            new_module="mobe.kernel.contracts",
            new_symbol="Pump",
        )
        self.assertEqual(outcome.status, "applied", outcome.diagnostics)
        self.assertEqual(outcome.changed_paths, ["src/mobe/agents/real.py"])
        self.assertEqual(self.assertRead("src/mobe/agents/noise.py"), original)


class ImportsPrefilterPerformancePinTests(RepoFixture):
    """Call-count pins verifying skipped parse, lazy parent map, and skipped new-form count."""

    def setUp(self) -> None:
        super().setUp()
        standard_repo(self.root)

    def test_planner_not_called_for_files_lacking_necessary_tokens(self) -> None:
        self.write(
            "src/mobe/agents/noise_last_seg.py",
            "from os import path\n\ncore = 1\n\n\ndef f(*args):\n    return core, args, path\n",
        )
        self.write(
            "src/mobe/agents/noise_old_mod_only.py",
            "import mobe.core.app.core\n\nx = mobe.core.app.core.Other\n",
        )
        self.write(
            "src/mobe/agents/real.py",
            "from mobe.core.app.core import Pump\n\nx = Pump()\n",
        )
        rule = _make_rule(
            old_module="mobe.core.app.core",
            old_symbol="Pump",
            new_module="mobe.kernel.contracts",
            new_symbol="Pump",
        )
        ws, ctx = self.build_workspace()
        planned_paths: list[str] = []
        orig_plan = imports._FilePlanner.plan

        def spy_plan(planner_self) -> None:
            planned_paths.append(planner_self.parsed.path)
            return orig_plan(planner_self)

        with mock.patch.object(imports._FilePlanner, "plan", spy_plan):
            outcome = imports.apply_rule(rule, ctx)

        self.assertEqual(outcome.status, "applied", outcome.diagnostics)
        self.assertNotIn("src/mobe/agents/noise_last_seg.py", planned_paths)
        self.assertNotIn("src/mobe/agents/noise_old_mod_only.py", planned_paths)
        self.assertEqual(planned_paths, ["src/mobe/agents/real.py"])

    def test_parent_map_not_built_when_file_has_no_matching_targets(self) -> None:
        self.write(
            "src/mobe/agents/comment_only.py",
            "import os\n\nNOTE = 'mobe.core.app.core Pump'\n",
        )
        self.write(
            "src/mobe/agents/real.py",
            "from mobe.core.app.core import Pump\n\nx = Pump()\n",
        )
        rule = _make_rule(
            old_module="mobe.core.app.core",
            old_symbol="Pump",
            new_module="mobe.kernel.contracts",
            new_symbol="Pump",
        )
        ws, ctx = self.build_workspace()
        parent_map_paths: list[str] = []
        orig_build = ParsedPython.build_parent_map

        def spy_build(parsed_self):
            parent_map_paths.append(parsed_self.path)
            return orig_build(parsed_self)

        with mock.patch.object(ParsedPython, "build_parent_map", spy_build):
            outcome = imports.apply_rule(rule, ctx)

        self.assertEqual(outcome.status, "applied", outcome.diagnostics)
        self.assertNotIn("src/mobe/agents/comment_only.py", parent_map_paths)
        self.assertIn("src/mobe/agents/real.py", parent_map_paths)

    def test_count_new_form_skipped_when_new_tokens_absent(self) -> None:
        self.write(
            "src/mobe/agents/real.py",
            "from mobe.core.app.core import Pump\n\nx = Pump()\n",
        )
        rule = _make_rule(
            old_module="mobe.core.app.core",
            old_symbol="Pump",
            new_module="mobe.kernel.contracts",
            new_symbol="Pump",
        )
        ws, ctx = self.build_workspace()
        counted_paths: list[str] = []
        orig_count = imports._count_new_form

        def spy_count(parsed, new_module, new_symbol, transform_ctx):
            counted_paths.append(parsed.path)
            return orig_count(parsed, new_module, new_symbol, transform_ctx)

        with mock.patch.object(imports, "_count_new_form", spy_count):
            outcome = imports.apply_rule(rule, ctx)

        self.assertEqual(outcome.status, "applied", outcome.diagnostics)
        self.assertEqual(counted_paths, [])


if __name__ == "__main__":
    unittest.main()
