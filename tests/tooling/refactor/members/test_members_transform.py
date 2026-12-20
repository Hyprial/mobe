"""Tests for the ``member_rename`` LibCST transform."""

from __future__ import annotations

import textwrap
import unittest

from tests.tooling.refactor.support._helpers import RepoFixture, standard_repo

from scripts.refactor.transforms import members
from scripts.refactor.transforms.common import Rule


def rename_rule(**kwargs) -> Rule:
    base = {
        "rule_id": "t.member_rename",
        "kind": "member_rename",
        "stage": "S1",
        "status": "approved",
        "expected_matches": 1,
        "reason": "test member rename",
    }
    base.update(kwargs)
    return Rule(base)


class MemberRenameTransformTests(RepoFixture):
    def setUp(self):
        super().setUp()
        standard_repo(self.root)

    def run_rename(self, **kwargs):
        ws, ctx = self.build_workspace()
        outcome = members.apply_rule(rename_rule(**kwargs), ctx)
        if outcome.status == "applied":
            ws.materialize()
        return outcome, ws, ctx

    def test_rewrites_def_async_def_attribute_and_exact_string(self):
        owner_src = textwrap.dedent(
            """\
            class App:
                def _old(self):
                    return self._old_helper()

                def caller(self):
                    return self._old()
            """
        )
        consumer_src = textwrap.dedent(
            """\
            def use(app, monkeypatch):
                res = app._old()
                fn = getattr(app, "_old")
                monkeypatch.setattr(app, '_old', fn)
                msg = f"{app._old()}"
                return res, fn, msg

            class FakeApp:
                async def _old(self):
                    return 1

            def test_nested_fake():
                class LocalFake:
                    @staticmethod
                    def _old():
                        return 2
                return LocalFake._old()
            """
        )
        self.write("src/mobe/daemon/app.py", owner_src)
        self.write("tests/test_app.py", consumer_src)

        outcome, _, _ = self.run_rename(
            class_path="src/mobe/daemon/app.py",
            class_name="App",
            old_name="_old",
            new_name="public_op",
            paths=["src/mobe/daemon/app.py", "tests/test_app.py"],
            expected_matches=9,
        )
        self.assertEqual(outcome.status, "applied", outcome.diagnostics)
        self.assertEqual(outcome.matches, 9)
        self.assertEqual(
            outcome.changed_paths,
            ["src/mobe/daemon/app.py", "tests/test_app.py"],
        )
        self.assertEqual(
            outcome.detail["per_file"],
            {"src/mobe/daemon/app.py": 2, "tests/test_app.py": 7},
        )
        self.assertEqual(
            outcome.detail["by_category"],
            {"def": 3, "attribute": 4, "string": 2},
        )

        new_owner = self.assertRead("src/mobe/daemon/app.py")
        self.assertIn("def public_op(self):", new_owner)
        self.assertIn("self._old_helper()", new_owner)
        self.assertIn("self.public_op()", new_owner)

        new_consumer = self.assertRead("tests/test_app.py")
        self.assertIn("res = app.public_op()", new_consumer)
        self.assertIn('getattr(app, "public_op")', new_consumer)
        self.assertIn("monkeypatch.setattr(app, 'public_op', fn)", new_consumer)
        self.assertIn('msg = f"{app.public_op()}"', new_consumer)
        self.assertIn("async def public_op(self):", new_consumer)
        self.assertIn("def public_op():", new_consumer)
        self.assertIn("LocalFake.public_op()", new_consumer)

    def test_leaves_docstrings_comments_fstrings_kwargs_names_and_substrings_untouched(self):
        src = textwrap.dedent(
            '''\
            """_old"""

            def _old(_old=1):
                """_old"""
                return _old

            class App:
                """_old"""

                def _old(self):
                    """Calls _old."""
                    # _old in comment
                    def _old():
                        return 0
                    a = f"_old"
                    b = f"calling _old"
                    c = "_old" ""
                    d = "_" "old"
                    e = "self._old"
                    g = b"_old"
                    h = helper(_old=1)
                    return a, b, c, d, e, g, h

            def helper(_old=0):
                return _old
            '''
        )
        self.write("src/mobe/daemon/app.py", src)

        outcome, _, _ = self.run_rename(
            class_path="src/mobe/daemon/app.py",
            class_name="App",
            old_name="_old",
            new_name="public_op",
            paths=["src/mobe/daemon/app.py"],
            expected_matches=1,
        )
        self.assertEqual(outcome.status, "applied", outcome.diagnostics)
        self.assertEqual(
            outcome.detail["by_category"],
            {"def": 1, "attribute": 0, "string": 0},
        )
        after = self.assertRead("src/mobe/daemon/app.py")
        expected = src.replace("    def _old(self):", "    def public_op(self):", 1)
        self.assertEqual(after, expected)

    def test_preserves_quote_style_and_prefix(self):
        src = textwrap.dedent(
            '''\
            class App:
                def _old(self):
                    return (
                        "_old",
                        '_old',
                        r"_old",
                        r'_old',
                        u"_old",
                        """_old""",
                        \'\'\'_old\'\'\',
                    )
            '''
        )
        self.write("src/mobe/daemon/app.py", src)

        outcome, _, _ = self.run_rename(
            class_path="src/mobe/daemon/app.py",
            class_name="App",
            old_name="_old",
            new_name="public_op",
            paths=["src/mobe/daemon/app.py"],
            expected_matches=8,
        )
        self.assertEqual(outcome.status, "applied", outcome.diagnostics)
        self.assertEqual(
            outcome.detail["by_category"],
            {"def": 1, "attribute": 0, "string": 7},
        )
        after = self.assertRead("src/mobe/daemon/app.py")
        for expected_literal in (
            '"public_op"',
            "'public_op'",
            'r"public_op"',
            "r'public_op'",
            'u"public_op"',
            '"""public_op"""',
            "'''public_op'''",
        ):
            self.assertIn(expected_literal, after)

    def test_includes_class_path_even_when_omitted_from_paths(self):
        self.write(
            "src/mobe/daemon/app.py",
            "class App:\n    def _old(self):\n        return 1\n",
        )
        self.write(
            "tests/test_app.py",
            "def f(a):\n    return a._old()\n",
        )
        outcome, _, _ = self.run_rename(
            class_path="src/mobe/daemon/app.py",
            class_name="App",
            old_name="_old",
            new_name="public_op",
            paths=["tests/test_app.py"],
            expected_matches=2,
        )
        self.assertEqual(outcome.status, "applied", outcome.diagnostics)
        self.assertIn("def public_op(self):", self.assertRead("src/mobe/daemon/app.py"))
        self.assertIn("return a.public_op()", self.assertRead("tests/test_app.py"))

    def test_accepts_assigned_and_annotated_owner_members(self):
        self.write(
            "src/mobe/daemon/app.py",
            "class App:\n    _assigned = None\n    _annotated: int\n",
        )
        self.write(
            "tests/test_app.py",
            "def f(a):\n    return a._assigned, a._annotated\n",
        )
        first, _, _ = self.run_rename(
            class_path="src/mobe/daemon/app.py",
            class_name="App",
            old_name="_assigned",
            new_name="assigned",
            paths=["tests/test_app.py"],
            expected_matches=1,
        )
        self.assertEqual(first.status, "applied", first.diagnostics)
        second, _, _ = self.run_rename(
            class_path="src/mobe/daemon/app.py",
            class_name="App",
            old_name="_annotated",
            new_name="annotated",
            paths=["tests/test_app.py"],
            expected_matches=1,
        )
        self.assertEqual(second.status, "applied", second.diagnostics)
        self.assertIn("return a.assigned, a.annotated", self.assertRead("tests/test_app.py"))

    def test_refuses_missing_class_with_no_partial_write(self):
        self.write("src/mobe/daemon/app.py", "class Other:\n    def _old(self):\n        pass\n")
        self.write("tests/test_app.py", "def f(a):\n    return a._old()\n")
        outcome, ws, _ = self.run_rename(
            class_path="src/mobe/daemon/app.py",
            class_name="App",
            old_name="_old",
            new_name="public_op",
            paths=["tests/test_app.py"],
            expected_matches=2,
        )
        self.assertRefused(outcome)
        self.assertFalse(ws.is_dirty("src/mobe/daemon/app.py"))
        self.assertFalse(ws.is_dirty("tests/test_app.py"))

    def test_refuses_missing_member_in_owner_class(self):
        self.write("src/mobe/daemon/app.py", "class App:\n    def other(self):\n        pass\n")
        self.write("tests/test_app.py", "def f(a):\n    return a._old()\n")
        outcome, ws, _ = self.run_rename(
            class_path="src/mobe/daemon/app.py",
            class_name="App",
            old_name="_old",
            new_name="public_op",
            paths=["tests/test_app.py"],
            expected_matches=1,
        )
        self.assertRefused(outcome)
        self.assertFalse(ws.is_dirty("tests/test_app.py"))

    def test_refuses_collision_on_def_attribute_string_and_class_member(self):
        cases = [
            ("def", "class Fake:\n    def public_op(self):\n        pass\n"),
            ("attribute", "def f(a):\n    return a.public_op, a._old()\n"),
            ("string", 'def f(a):\n    return getattr(a, "public_op"), a._old()\n'),
        ]
        for label, consumer in cases:
            with self.subTest(collision=label):
                self.write(
                    "src/mobe/daemon/app.py",
                    "class App:\n    def _old(self):\n        return 1\n",
                )
                self.write("tests/test_app.py", consumer)
                outcome, ws, _ = self.run_rename(
                    class_path="src/mobe/daemon/app.py",
                    class_name="App",
                    old_name="_old",
                    new_name="public_op",
                    paths=["src/mobe/daemon/app.py", "tests/test_app.py"],
                    expected_matches=2,
                )
                self.assertRefused(outcome)
                self.assertFalse(ws.is_dirty("src/mobe/daemon/app.py"))
                self.assertFalse(ws.is_dirty("tests/test_app.py"))

        self.write(
            "src/mobe/daemon/app.py",
            "class App:\n    public_op: int = 1\n    def _old(self):\n        return 1\n",
        )
        outcome, ws, _ = self.run_rename(
            class_path="src/mobe/daemon/app.py",
            class_name="App",
            old_name="_old",
            new_name="public_op",
            paths=["src/mobe/daemon/app.py"],
            expected_matches=1,
        )
        self.assertRefused(outcome)
        self.assertFalse(ws.is_dirty("src/mobe/daemon/app.py"))

    def test_refuses_count_mismatch_with_no_partial_write(self):
        self.write("src/mobe/daemon/app.py", "class App:\n    def _old(self):\n        return 1\n")
        self.write("tests/test_app.py", "def f(a):\n    return a._old()\n")
        outcome, ws, _ = self.run_rename(
            class_path="src/mobe/daemon/app.py",
            class_name="App",
            old_name="_old",
            new_name="public_op",
            paths=["src/mobe/daemon/app.py", "tests/test_app.py"],
            expected_matches=99,
        )
        self.assertRefused(outcome, "MATCH-DRIFT")
        self.assertFalse(ws.is_dirty("src/mobe/daemon/app.py"))
        self.assertFalse(ws.is_dirty("tests/test_app.py"))

    def test_refuses_missing_or_non_python_path(self):
        self.write("src/mobe/daemon/app.py", "class App:\n    def _old(self):\n        return 1\n")
        self.write("tests/notes.txt", "a._old()\n")

        missing, ws_missing, _ = self.run_rename(
            class_path="src/mobe/daemon/app.py",
            class_name="App",
            old_name="_old",
            new_name="public_op",
            paths=["src/mobe/daemon/app.py", "tests/missing.py"],
            expected_matches=1,
        )
        self.assertRefused(missing)
        self.assertFalse(ws_missing.is_dirty("src/mobe/daemon/app.py"))

        non_py, ws_non_py, _ = self.run_rename(
            class_path="src/mobe/daemon/app.py",
            class_name="App",
            old_name="_old",
            new_name="public_op",
            paths=["src/mobe/daemon/app.py", "tests/notes.txt"],
            expected_matches=1,
        )
        self.assertRefused(non_py)
        self.assertFalse(ws_non_py.is_dirty("src/mobe/daemon/app.py"))

    def test_non_colliding_new_name_contexts_and_imports_are_untouched(self):
        self.write(
            "src/mobe/daemon/app.py",
            textwrap.dedent(
                '''\
                """Mentions public_op in docstring."""
                import pkg._old
                from pkg.public_op import helper

                def public_op(public_op=1):
                    return public_op

                class App:
                    def _old(self):
                        # public_op in comment
                        label = f"public_op"
                        sub = "prefix_public_op"
                        return helper(public_op=1), label, sub
                '''
            ),
        )
        outcome, _, _ = self.run_rename(
            class_path="src/mobe/daemon/app.py",
            class_name="App",
            old_name="_old",
            new_name="public_op",
            paths=["src/mobe/daemon/app.py"],
            expected_matches=1,
        )
        self.assertEqual(outcome.status, "applied", outcome.diagnostics)
        after = self.assertRead("src/mobe/daemon/app.py")
        self.assertIn("import pkg._old", after)
        self.assertIn("from pkg.public_op import helper", after)
        self.assertIn("    def public_op(self):", after)


if __name__ == "__main__":
    unittest.main()
