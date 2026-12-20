"""Behaviour and parse-skip pins for statement-shape import prefiltering."""

from __future__ import annotations

import unittest
from unittest import mock

import libcst as cst
import pytest

from scripts.refactor.transforms import imports
from scripts.refactor.transforms.common import Rule
from scripts.refactor.transforms.parsing import TransformContext
from tests.tooling.refactor.support._helpers import RepoFixture, standard_repo


def _make_rule(**kwargs) -> Rule:
    base = {
        "rule_id": "t.prefilter.shape",
        "kind": "import_symbol",
        "stage": "S1",
        "status": "approved",
        "expected_matches": 1,
        "reason": "statement-shape prefilter test",
    }
    base.update(kwargs)
    return Rule(base)


class StatementShapeBehaviourTests(RepoFixture):
    """Every legal Python import grammar shape must still be rewritten or counted."""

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

    def test_backslash_continuations_in_from_and_import_rewritten(self) -> None:
        self.write(
            "src/mobe/agents/bs_from.py",
            "from \\\n    mobe . \\\n    core . \\\n    app . \\\n    core \\\n    import \\\n    Pump\n\nx = Pump()\n",
        )
        self.write(
            "src/mobe/agents/bs_imp.py",
            "import \\\n    mobe . \\\n    core . \\\n    app . \\\n    core as c\n\ny = c.Pump()\n",
        )
        outcome, _, _ = self._run(
            old_module="mobe.core.app.core",
            old_symbol="Pump",
            new_module="mobe.kernel.contracts",
            new_symbol="Pump",
            expected_matches=2,
        )
        self.assertEqual(outcome.status, "applied", outcome.diagnostics)
        self.assertIn("from mobe.kernel.contracts import Pump", self.assertRead("src/mobe/agents/bs_from.py"))
        self.assertIn("y = mobe.kernel.contracts.Pump()", self.assertRead("src/mobe/agents/bs_imp.py"))

    def test_backslash_continuations_relative_and_star_and_new_count(self) -> None:
        self.write(
            "src/mobe/daemon/sub/bs_rel.py",
            "from \\\n    . \\\n    . \\\n    core \\\n    import \\\n    (\n        Pump,\n    )\n\nx = Pump()\n",
        )
        self.write(
            "src/mobe/agents/bs_new.py",
            "from mobe.kernel.contracts import \\\n    (\n        Pump,\n    )\n",
        )
        outcome, _, _ = self._run(
            old_module="mobe.daemon.core",
            old_symbol="Pump",
            new_module="mobe.kernel.contracts",
            new_symbol="Pump",
        )
        self.assertEqual(outcome.status, "applied", outcome.diagnostics)
        self.assertEqual(outcome.new_form_count, 1)
        self.assertIn("from ...kernel.contracts import Pump", self.assertRead("src/mobe/daemon/sub/bs_rel.py"))

    def test_backslash_star_import_still_refused(self) -> None:
        self.write(
            "src/mobe/agents/bs_star.py",
            "from mobe.core.app.core import \\\n    *\n",
        )
        outcome, _, _ = self._run(
            old_module="mobe.core.app.core",
            old_symbol="Pump",
            new_module="mobe.kernel.contracts",
            new_symbol="Pump",
        )
        self.assertRefused(outcome, "STAR-IMPORT-SYMBOL")

    def test_whitespace_comments_and_compact_syntax_handled(self) -> None:
        self.write(
            "src/mobe/agents/ws_dots.py",
            "from\tmobe . core . app . core\timport(Pump)\n\nx = Pump()\n",
        )
        self.write(
            "src/mobe/daemon/sub/compact_rel.py",
            "from..core import(Pump)\n\nx = Pump()\n",
        )
        self.write(
            "src/mobe/agents/paren_comment_rpar.py",
            "from mobe.core.app.core import ( # see issue (123)\n    Other,\n    # trailing backslash \\\n    Pump,  # keep\n)\n\nx = (Other, Pump())\n",
        )
        self.write(
            "src/mobe/agents/imp_comment.py",
            "import mobe.kernel.contracts#trailing\n",
        )
        outcome, _, _ = self._run(
            old_module="mobe.core.app.core",
            old_symbol="Pump",
            new_module="mobe.kernel.contracts",
            new_symbol="Pump",
            expected_matches=2,
        )
        self.assertEqual(outcome.status, "applied", outcome.diagnostics)
        self.assertEqual(outcome.new_form_count, 1)

        rel_outcome, _, _ = self._run(
            old_module="mobe.daemon.core",
            old_symbol="Pump",
            new_module="mobe.kernel.contracts",
            new_symbol="Pump",
            expected_matches=1,
        )
        self.assertEqual(rel_outcome.status, "applied", rel_outcome.diagnostics)

    def test_import_list_with_aliases_rewritten_and_counted(self) -> None:
        self.write(
            "src/mobe/agents/list_old.py",
            "import os as _os, \\\n    mobe.core.app.core as c, \\\n    sys\n\nx = (\n    c\n    # comment before dot attr\n    .Pump\n)()\n",
        )
        self.write(
            "src/mobe/agents/list_new.py",
            "import os, mobe.kernel.contracts as k, sys\n\nx = k\n",
        )
        outcome, _, _ = self._run(
            old_module="mobe.core.app.core",
            old_symbol="Pump",
            new_module="mobe.kernel.contracts",
            new_symbol="Pump",
            expected_matches=1,
        )
        self.assertEqual(outcome.status, "applied", outcome.diagnostics)
        self.assertEqual(outcome.new_form_count, 1)
        self.assertIn("x = mobe.kernel.contracts.Pump()", self.assertRead("src/mobe/agents/list_old.py"))

    def test_import_list_module_mode_rewritten(self) -> None:
        self.write(
            "src/mobe/agents/list_mod.py",
            "import os, mobe.core.app.core.sub as sub, sys\n\nx = sub\n",
        )
        outcome, _, _ = self._run(
            kind="import_module",
            old_module="mobe.core.app.core",
            old_symbol=None,
            new_module="mobe.kernel.contracts",
            new_symbol=None,
            expected_matches=1,
        )
        self.assertEqual(outcome.status, "applied", outcome.diagnostics)
        self.assertIn("mobe.kernel.contracts.sub as sub", self.assertRead("src/mobe/agents/list_mod.py"))

    def test_parenthesised_multiline_from_import_rewritten_and_counted(self) -> None:
        self.write(
            "src/mobe/agents/multi_old.py",
            "from mobe.core.app.core import (\n    Alpha,\n    # comment with )\n    Pump as P,\n    Beta,\n)\n\nx = P()\n",
        )
        self.write(
            "src/mobe/agents/multi_new.py",
            "from mobe.kernel.contracts import (\n    Alpha,\n    # comment with )\n    Pump,\n)\n",
        )
        outcome, _, _ = self._run(
            old_module="mobe.core.app.core",
            old_symbol="Pump",
            new_module="mobe.kernel.contracts",
            new_symbol="Pump",
            expected_matches=1,
        )
        self.assertEqual(outcome.status, "applied", outcome.diagnostics)
        self.assertEqual(outcome.new_form_count, 1)
        self.assertIn("from mobe.kernel.contracts import Pump as P", self.assertRead("src/mobe/agents/multi_old.py"))

    def test_semicolon_separated_statements_rewritten_and_counted(self) -> None:
        self.write(
            "src/mobe/agents/semi_from.py",
            "x = 1; from mobe.core.app.core import Pump; y = Pump()\n",
        )
        self.write(
            "src/mobe/agents/semi_imp.py",
            "x = 1; import mobe.core.app.core as c; y = c.Pump()\n",
        )
        self.write(
            "src/mobe/agents/semi_new.py",
            "x = 1; from mobe.kernel.contracts import Pump\n",
        )
        outcome, _, _ = self._run(
            old_module="mobe.core.app.core",
            old_symbol="Pump",
            new_module="mobe.kernel.contracts",
            new_symbol="Pump",
            expected_matches=2,
        )
        self.assertEqual(outcome.status, "applied", outcome.diagnostics)
        self.assertEqual(outcome.new_form_count, 1)
        self.assertIn("from mobe.kernel.contracts import Pump", self.assertRead("src/mobe/agents/semi_from.py"))
        self.assertIn("y = mobe.kernel.contracts.Pump()", self.assertRead("src/mobe/agents/semi_imp.py"))

    def test_type_checking_function_and_try_blocks_rewritten_and_counted(self) -> None:
        self.write(
            "src/mobe/agents/blocks.py",
            "from typing import TYPE_CHECKING\n\n"
            "if TYPE_CHECKING:\n"
            "    from mobe.core.app.core import Pump\n\n"
            "def f():\n"
            "    try:\n"
            "        from mobe.core.app.core import Pump as P\n"
            "        return P\n"
            "    except ImportError:\n"
            "        return None\n",
        )
        self.write(
            "src/mobe/agents/inline_suites.py",
            "from typing import TYPE_CHECKING\n"
            "if TYPE_CHECKING: from mobe.core.app.core import Pump\n"
            "try: from mobe.kernel.contracts import Pump as KP\n"
            "except ImportError: KP = None\n",
        )
        outcome, _, _ = self._run(
            old_module="mobe.core.app.core",
            old_symbol="Pump",
            new_module="mobe.kernel.contracts",
            new_symbol="Pump",
            expected_matches=3,
        )
        self.assertEqual(outcome.status, "applied", outcome.diagnostics)
        self.assertEqual(outcome.new_form_count, 1)
        self.assertNotIn("mobe.core.app.core", self.assertRead("src/mobe/agents/blocks.py"))
        self.assertNotIn("mobe.core.app.core", self.assertRead("src/mobe/agents/inline_suites.py"))

    def test_utf8_bom_import_handled(self) -> None:
        (self.root / "src/mobe/agents/bom_old.py").write_bytes(
            b"\xef\xbb\xbffrom mobe.core.app.core import Pump\n\nx = Pump()\n"
        )
        (self.root / "src/mobe/agents/bom_new.py").write_bytes(
            b"\xef\xbb\xbfimport mobe.kernel.contracts\n"
        )
        outcome, _, _ = self._run(
            old_module="mobe.core.app.core",
            old_symbol="Pump",
            new_module="mobe.kernel.contracts",
            new_symbol="Pump",
            expected_matches=1,
        )
        self.assertEqual(outcome.status, "applied", outcome.diagnostics)
        self.assertEqual(outcome.new_form_count, 1)

    def test_string_literal_containing_import_text_stays_untouched(self) -> None:
        original = (
            'SAMPLE = """\n'
            "import mobe.core.app.core\n"
            "from mobe.core.app.core import Pump\n"
            '"""\n'
        )
        self.write("src/mobe/agents/doc_string.py", original)
        self.write(
            "src/mobe/agents/real.py",
            "from mobe.core.app.core import Pump\n\nx = Pump()\n",
        )
        outcome, _, _ = self._run(
            old_module="mobe.core.app.core",
            old_symbol="Pump",
            new_module="mobe.kernel.contracts",
            new_symbol="Pump",
            expected_matches=1,
        )
        self.assertEqual(outcome.status, "applied", outcome.diagnostics)
        self.assertEqual(outcome.changed_paths, ["src/mobe/agents/real.py"])
        self.assertEqual(self.assertRead("src/mobe/agents/doc_string.py"), original)

    def test_comment_import_backslash_does_not_eat_next_line_boundary(self) -> None:
        (self.root / "src/mobe/agents/cmt_lf.py").write_bytes(
            b"# usage: import \\\nimport mobe.daemon.core\nmobe.daemon.core.Pump()\n"
        )
        (self.root / "src/mobe/agents/cmt_crlf.py").write_bytes(
            b"# usage: import \\\r\nimport mobe.daemon.core\r\nmobe.daemon.core.Pump()\r\n"
        )
        (self.root / "src/mobe/agents/cmt_semi.py").write_bytes(
            b"x = 1  # ;import \\\nimport mobe.daemon.core\nmobe.daemon.core.Pump()\n"
        )
        outcome, _, _ = self._run(
            old_module="mobe.daemon.core",
            old_symbol="Pump",
            new_module="mobe.kernel.contracts",
            new_symbol="Pump",
            expected_matches=3,
        )
        self.assertEqual(outcome.status, "applied", outcome.diagnostics)
        for rel in (
            "src/mobe/agents/cmt_lf.py",
            "src/mobe/agents/cmt_crlf.py",
            "src/mobe/agents/cmt_semi.py",
        ):
            self.assertIn("mobe.kernel.contracts.Pump()", self.assertRead(rel))

    def test_non_utf8_coding_cookies_shift_jis_and_utf7_still_rewritten(self) -> None:
        (self.root / "src/mobe/agents/sjis_mid.py").write_bytes(
            "# -*- coding: shift_jis -*-\n"
            "import mobe.daemon.core as \u30bd, os\n"
            "\u30bd.Pump()\n".encode("shift_jis")
        )
        (self.root / "src/mobe/agents/sjis_not_eof.py").write_bytes(
            "# -*- coding: shift_jis -*-\n"
            "import mobe.daemon.core as \u30bd\n"
            "\u30bd.Pump()\n"
            "x = 1\n".encode("shift_jis")
        )
        (self.root / "src/mobe/agents/utf7_semi.py").write_bytes(
            b"# coding: utf-7\n"
            b"x = 1+ADs- from mobe.daemon.core import Pump\n"
            b"y = Pump()\n"
        )
        outcome, _, _ = self._run(
            old_module="mobe.daemon.core",
            old_symbol="Pump",
            new_module="mobe.kernel.contracts",
            new_symbol="Pump",
            expected_matches=3,
        )
        self.assertEqual(outcome.status, "applied", outcome.diagnostics)
        self.assertEqual(
            sorted(outcome.changed_paths),
            [
                "src/mobe/agents/sjis_mid.py",
                "src/mobe/agents/sjis_not_eof.py",
                "src/mobe/agents/utf7_semi.py",
            ],
        )
        sjis_text = (self.root / "src/mobe/agents/sjis_mid.py").read_bytes().decode("shift_jis")
        self.assertIn("mobe.kernel.contracts.Pump()", sjis_text)
        utf7_text = (self.root / "src/mobe/agents/utf7_semi.py").read_bytes().decode("utf-7")
        self.assertIn("from mobe.kernel.contracts import Pump", utf7_text)


    def test_coding_cookie_found_by_tokenize_across_cr_lines_still_rewritten(self) -> None:
        (self.root / "src/mobe/agents/utf7_cr_lines.py").write_bytes(
            b"#\r#\r# coding: utf-7\r# +AAo-from mobe.daemon.core import Pump\r"
        )
        (self.root / "src/mobe/agents/utf7_mixed_lines.py").write_bytes(
            b"#\n#\r# coding: utf-7\n# +AAo-from mobe.daemon.core import Pump\n"
        )
        outcome, _, _ = self._run(
            old_module="mobe.daemon.core",
            old_symbol="Pump",
            new_module="mobe.kernel.contracts",
            new_symbol="Pump",
            expected_matches=2,
        )
        self.assertEqual(outcome.status, "applied", outcome.diagnostics)
        self.assertEqual(
            sorted(outcome.changed_paths),
            ["src/mobe/agents/utf7_cr_lines.py", "src/mobe/agents/utf7_mixed_lines.py"],
        )
    def test_pin_kp475_compact_relative_from_import_raises_cst_validation_error(self) -> None:
        self.write("src/mobe/daemon/core/__init__.py", "")
        self.write("src/mobe/daemon/core/compact_rel.py", "from .import contracts\n")
        rule = _make_rule(
            kind="import_module",
            old_module="mobe.daemon",
            old_symbol=None,
            new_module="mobe.kernel",
            new_symbol=None,
            expected_matches=1,
        )
        _, ctx = self.build_workspace()
        with pytest.raises(
            cst.CSTValidationError,
            match="Must have at least one space before import",
        ):
            imports.apply_rule(rule, ctx)


class StatementShapeParseSkipPinTests(RepoFixture):
    """Call-count pins verifying ctx.parse is skipped on provably non-matching files."""

    def setUp(self) -> None:
        super().setUp()
        standard_repo(self.root)

    def test_parse_skipped_for_string_logger_and_unrelated_imports(self) -> None:
        self.write(
            "src/mobe/agents/logger_only.py",
            "import logging\n\n"
            "LOGGER = logging.getLogger('mobe.daemon.onboarding')\n"
            "PLIST = 'com.example.mobe.daemon'\n"
            "name = 'demo'\n",
        )
        self.write(
            "src/mobe/agents/other_sym.py",
            "from mobe.daemon import SomethingElse\n\n"
            "def show(name: str) -> str:\n"
            "    return f'{SomethingElse}:{name}'\n",
        )
        self.write(
            "src/mobe/agents/other_rel.py",
            "from .helper import tool\n\n"
            "daemon = tool\n"
            "name = 'x'\n",
        )
        self.write(
            "src/mobe/agents/import_no_attr.py",
            "import mobe.daemon as md\n\n"
            "name = 'local_only'\n"
            "y = md.OtherSymbol\n",
        )
        self.write(
            "src/mobe/agents/real_old.py",
            "from mobe.daemon import name\n\nX = name\n",
        )
        rule = _make_rule(
            old_module="mobe.daemon",
            old_symbol="name",
            new_module="mobe.core.domain.pac.contracts.workflow",
            new_symbol="name",
            expected_matches=1,
        )
        ws, ctx = self.build_workspace()
        parsed_paths: list[str] = []
        orig_parse = TransformContext.parse

        def spy_parse(ctx_self, rel: str):
            parsed_paths.append(rel)
            return orig_parse(ctx_self, rel)

        with mock.patch.object(TransformContext, "parse", spy_parse):
            outcome = imports.apply_rule(rule, ctx)

        self.assertEqual(outcome.status, "applied", outcome.diagnostics)
        self.assertNotIn("src/mobe/agents/logger_only.py", parsed_paths)
        self.assertNotIn("src/mobe/agents/other_sym.py", parsed_paths)
        self.assertNotIn("src/mobe/agents/other_rel.py", parsed_paths)
        self.assertNotIn("src/mobe/agents/import_no_attr.py", parsed_paths)
        self.assertEqual(parsed_paths, ["src/mobe/agents/real_old.py"])

    def test_parse_skipped_for_new_module_when_count_is_provably_zero(self) -> None:
        self.write(
            "src/mobe/agents/from_new_other.py",
            "from mobe.kernel import OtherSymbol\n\nx = OtherSymbol\n",
        )
        self.write(
            "src/mobe/agents/from_new_subpkg.py",
            "from mobe.kernel.contracts import DECLARED_HARNESSES\n\nx = DECLARED_HARNESSES\n",
        )
        self.write(
            "src/mobe/agents/import_new_subpkg.py",
            "import mobe.kernel.contracts\n\nx = mobe.kernel.contracts\n",
        )
        self.write(
            "src/mobe/agents/from_new_star.py",
            "from mobe.kernel import *\n",
        )
        self.write(
            "src/mobe/agents/real_old.py",
            "from mobe.daemon import DECLARED_HARNESSES\n\nx = DECLARED_HARNESSES\n",
        )
        self.write(
            "src/mobe/agents/real_new_import.py",
            "import mobe.kernel\n\nx = mobe.kernel\n",
        )
        self.write(
            "src/mobe/agents/real_new_from.py",
            "from mobe.kernel import DECLARED_HARNESSES\n\nx = DECLARED_HARNESSES\n",
        )
        rule = _make_rule(
            old_module="mobe.daemon",
            old_symbol="DECLARED_HARNESSES",
            new_module="mobe.kernel",
            new_symbol="DECLARED_HARNESSES",
            expected_matches=1,
        )
        ws, ctx = self.build_workspace()
        parsed_paths: list[str] = []
        orig_parse = TransformContext.parse

        def spy_parse(ctx_self, rel: str):
            parsed_paths.append(rel)
            return orig_parse(ctx_self, rel)

        with mock.patch.object(TransformContext, "parse", spy_parse):
            outcome = imports.apply_rule(rule, ctx)

        self.assertEqual(outcome.status, "applied", outcome.diagnostics)
        self.assertEqual(outcome.new_form_count, 2)
        self.assertNotIn("src/mobe/agents/from_new_other.py", parsed_paths)
        self.assertNotIn("src/mobe/agents/from_new_subpkg.py", parsed_paths)
        self.assertNotIn("src/mobe/agents/import_new_subpkg.py", parsed_paths)
        self.assertNotIn("src/mobe/agents/from_new_star.py", parsed_paths)
        self.assertEqual(
            sorted(parsed_paths),
            [
                "src/mobe/agents/real_new_from.py",
                "src/mobe/agents/real_new_import.py",
                "src/mobe/agents/real_old.py",
            ],
        )


if __name__ == "__main__":
    unittest.main()
