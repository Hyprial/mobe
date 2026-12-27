"""Synthetic positive/negative controls for the five-domain CI architecture gate.

Decision (core boundary slice 7, 2026-12-20, #1338): shrink ``FACADE_KEPT["daemon"]``
to the two remaining CLI-residue model-provider exports (``ModelProviderError`` and
``validate_model_selection``) after removing the five non-CLI/unused exports from
``src/mobe/daemon/interface.py``.
"""
from __future__ import annotations

import ast
import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import textwrap
import unittest
from unittest import mock

SCRIPT = Path(__file__).resolve().parents[4] / 'scripts/ci/check_module_boundaries.py'
SPEC = importlib.util.spec_from_file_location("module_boundaries", SCRIPT)
GATE = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = GATE
SPEC.loader.exec_module(GATE)

LIMITS_SCRIPT = Path(__file__).resolve().parents[4] / 'scripts/ci/check_structural_limits.py'
LIMITS_SPEC = importlib.util.spec_from_file_location("structural_limits", LIMITS_SCRIPT)
LIMITS = importlib.util.module_from_spec(LIMITS_SPEC)
sys.modules[LIMITS_SPEC.name] = LIMITS
LIMITS_SPEC.loader.exec_module(LIMITS)

OLD = ("biz", "identity", "shell")
PLACEHOLDERS = tuple(f"mobe.{domain}.impl{tail}" for domain in OLD for tail in ("", ".thing", ".use")) + (
    "mobe.daemon.impl.thing", "mobe.daemon.impl.use")


class ModuleBoundaryTests(unittest.TestCase):
    def setUp(self):
        """Build the five-domain tree and declare its test-only modules undecided.

        The gate maps every product module to a logical module of the target
        structure and reports one it cannot place (`unmapped-logical-module`).
        This tree writes an `impl` package, a `thing` module and, through
        `consumer`, a `use` module that the real tree does not have under the
        old domains, so they are `pending` here. No assertion depends on it.
        """

        directory = tempfile.TemporaryDirectory(prefix="mobe-module-boundaries-")
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        owners = mock.patch.object(GATE.rules, "PENDING", GATE.rules.PENDING + tuple(
            GATE.rules.Pending(name, False, "placeholder of a synthetic tree") for name in PLACEHOLDERS))
        owners.start()
        self.addCleanup(owners.stop)
        self.write("src/mobe/__init__.py", '__version__ = "test"\n')
        for domain in GATE.DOMAINS:
            base = f"src/mobe/{domain}"
            self.write(f"{base}/__init__.py", f"from mobe.{domain}.interface import __all__ as __all__\nfrom mobe.{domain}.interface import Thing as Thing\n")
            self.write(f"{base}/interface.py", f"from mobe.{domain}.impl.thing import Thing\n__all__ = ['Thing']\n")
            self.write(f"{base}/impl/__init__.py", "")
            self.write(f"{base}/impl/thing.py", "class Thing:\n    pass\n")

    def write(self, path, source):
        target = self.root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(textwrap.dedent(source))
        return target

    def report(self):
        return GATE.scan(self.root)

    def assert_kind(self, kind, report=None):
        report = report or self.report()
        self.assertEqual(report["status"], "FAIL", report)
        self.assertTrue(any(row["kind"] == kind for row in report["violations"]), report)

    def consumer(self, source, domain="daemon"):
        self.write(f"src/mobe/{domain}/impl/use.py", source)

    def lazy(self, value="'mobe.identity.impl.thing'", symbol="name"):
        self.write("src/mobe/identity/__init__.py", """
            from .interface import __all__ as __all__
            from .interface import __getattr__ as __getattr__
        """)
        self.write("src/mobe/identity/interface.py", f"""
            _FACADE_EXPORTS = {{'Thing': {value}}}
            def __getattr__(name: str):
                try:
                    module_path = _FACADE_EXPORTS[name]
                except KeyError:
                    raise AttributeError(name) from None
                from importlib import import_module
                export = getattr(import_module(module_path), {symbol})
                globals()[name] = export
                return export
            __all__ = ['Thing']
        """)

    def test_static_faces_relative_child_alias_and_downward_edges_pass(self):
        self.consumer("from ...kernel import Thing as Shared\nfrom mobe.identity.interface import Thing\n")
        report = self.report()
        self.assertEqual(report["status"], "PASS", report)
        self.assertGreater(report["importStatementsCovered"], 0)
        self.assertEqual(len(report["publicFaces"]), 10)
        self.assertTrue(all("sha256" in row for row in report["inputs"]))

    def teleport_tree(self):
        self.write("src/mobe/core/runtime/ports/device_move/__init__.py", """
            class DeviceMovePort: pass
            __all__ = ['DeviceMovePort']
        """)
        self.write("src/mobe/core/edge/adapters/teleport/__init__.py", """
            from .devices import DeviceMoves
            __all__ = ['DeviceMoves']
        """)
        self.write("src/mobe/core/edge/adapters/teleport/devices.py", """
            from mobe.core.runtime.ports.device_move import DeviceMovePort
            class DeviceMoves(DeviceMovePort): pass
        """)

    def test_teleport_composition_and_public_device_port_pass(self):
        self.teleport_tree()
        self.write("src/mobe/core/app/composition/wire.py", "from mobe.core.edge.adapters.teleport import DeviceMoves\n")
        report = self.report()
        self.assertEqual(report["status"], "PASS", report)
        self.assertIn("mobe.core.runtime.ports.device_move", report["corePublicFaces"])
        self.assertEqual(GATE.rules.logical_owner("mobe.core.edge.adapters.teleport.devices"), "edge.adapters.teleport")

    def test_teleport_adapter_rejects_external_consumers_outside_composition(self):
        self.teleport_tree()
        for consumer, statement in (
            ("app/application", "from mobe.core.edge.adapters.teleport import DeviceMoves"),
            ("app/composition_extra", "from mobe.core.edge.adapters import teleport"),
            ("engine/teleport", "import mobe.core.edge.adapters.teleport.devices"),
        ):
            with self.subTest(consumer=consumer):
                path = self.write(f"src/mobe/core/{consumer}/use.py", statement + "\n")
                report = self.report()
                self.assert_kind("M4a/teleport-composition-only", report)
                path.unlink()

    def test_teleport_composition_factory_is_allowed_but_forwarded_adapter_is_not(self):
        self.teleport_tree()
        self.write("src/mobe/core/app/composition/wire.py", """
            from mobe.core.edge.adapters.teleport import DeviceMoves as Concrete
            from mobe.core.runtime.ports.device_move import DeviceMovePort
            def build() -> DeviceMovePort:
                return Concrete()
        """)
        consumer = "src/mobe/core/app/application/use.py"
        self.write(consumer, "from mobe.core.app.composition.wire import build\n")
        report = self.report()
        self.assertEqual(report["status"], "PASS", report)
        self.write(consumer, "from mobe.core.app.composition.wire import Concrete as Moves\n")
        report = self.report()
        self.assert_kind("M4a/teleport-composition-only", report)
        violation, = report["violations"]
        self.assertEqual(violation["symbol"], "Concrete")
        self.assertIn(f"{consumer}:1 imports mobe.core.app.composition.wire", GATE.mrules.describe(violation))

    def test_other_adapter_cannot_take_teleport_as_a_sibling(self):
        self.teleport_tree()
        self.write("src/mobe/core/edge/adapters/transport/network/use.py",
                   "from mobe.core.edge.adapters.teleport import DeviceMoves\n")
        report = self.report()
        self.assert_kind("M4a/teleport-composition-only", report)
        self.assertTrue(any(row["rule"] == "M4/adapter-domain-runtime-impl" and
                            row["from"] == "mobe.core.edge.adapters.transport.network.use" and
                            row["forbidden"] == "edge.adapters.teleport" and
                            row["target"] == "mobe.core.edge.adapters.teleport"
                            for row in report["mViolations"]), report)

    def test_teleport_composition_and_adapter_still_reject_private_paths(self):
        self.teleport_tree()
        self.write("src/mobe/core/app/composition/wire.py", "from mobe.core.edge.adapters.teleport.devices import DeviceMoves\n")
        self.write("src/mobe/core/runtime/ports/device_move/private.py", "SECRET = 1\n")
        self.write("src/mobe/core/edge/adapters/teleport/channel.py", "from mobe.core.runtime.ports.device_move.private import SECRET\n")
        report = self.report()
        self.assertEqual({row["target"] for row in report["violations"] if row["kind"] == "public-face-bypass"}, {
            "mobe.core.edge.adapters.teleport.devices", "mobe.core.runtime.ports.device_move.private",
        }, report)
        self.assertTrue(any(row["rule"] == "M4/adapter-domain-runtime-impl" and
                            row["target"] == "mobe.core.runtime.ports.device_move.private"
                            for row in report["mViolations"]), report)

    def test_reverse_edge_in_type_checking_alias_fails(self):
        self.consumer("import typing as t\nif t.TYPE_CHECKING:\n    from mobe.shell import Thing as View\n", "kernel")
        self.assert_kind("reverse-domain")

    def test_function_local_relative_reverse_edge_fails(self):
        self.consumer("def f():\n    from ...daemon import Thing\n", "identity")
        self.assert_kind("reverse-domain")

    def test_cross_domain_impl_import_and_from_package_child_fail(self):
        for source in ["import mobe.kernel.impl.thing as private\n", "from mobe.kernel import impl as private\n", "from ...kernel.impl import thing\n"]:
            with self.subTest(source=source):
                self.consumer(source)
                self.assert_kind("public-face-bypass")

    def shared_error_package(self, codes_source="X = 'x'\n"):
        self.write("src/mobe/error/__init__.py", "")
        self.write("src/mobe/error/codes.py", codes_source)

    def test_shared_error_package_is_importable_from_every_domain(self):
        self.shared_error_package()
        for domain in GATE.DOMAINS:
            with self.subTest(domain=domain):
                self.consumer("from mobe.error import codes\nfrom mobe.error.codes import X\n", domain)
                report = self.report()
                self.assertEqual(report["status"], "PASS", report)

    def test_shared_error_package_imports_nothing_from_the_product(self):
        for source in ["from mobe.kernel import Thing\n", "import mobe\n", "from mobe import __version__\n", "from mobe.shell.interface import Thing\n"]:
            with self.subTest(source=source):
                self.shared_error_package(source)
                self.assert_kind("shared-package-imports-product-code")

    def test_shared_error_package_may_import_itself(self):
        self.shared_error_package("from . import other\nfrom mobe.error import other as again\n")
        self.write("src/mobe/error/other.py", "Y = 'y'\n")
        report = self.report()
        self.assertEqual(report["status"], "PASS", report)

    def test_wildcard_import_fails_even_within_domain(self):
        self.consumer("from mobe.daemon.interface import *\n")
        self.assert_kind("star-import")

    def test_private_or_unlisted_public_symbol_fails(self):
        self.consumer("from mobe.kernel import _private\n")
        self.assert_kind("unlisted-public-symbol")

    def test_unknown_product_package_cannot_hide_under_kernel_prefix(self):
        self.write("src/mobe/old_package/__init__.py", "")
        self.assert_kind("unmapped-product-file")

    def test_only_exact_outer_entry_modules_are_allowed(self):
        self.write("src/mobe/cli.py", "from mobe.shell import Thing\n")
        self.write("src/mobe/gui_build_hook.py", "from mobe.shell import Thing\n")
        self.assertEqual(self.report()["status"], "PASS")
        self.write("src/mobe/gui_runtime.py", "")
        self.assert_kind("unmapped-product-file")

    def test_missing_domain_and_invalid_python_fail_closed(self):
        path = self.root / "src/mobe/biz/interface.py"
        path.unlink()
        self.assert_kind("missing-public-face")
        self.write("src/mobe/kernel/impl/bad.py", "def :\n")
        self.assert_kind("parse-error")

    def test_source_symlinks_fail_closed(self):
        (self.root / "src/mobe/kernel/impl/link.py").symlink_to("thing.py")
        self.assert_kind("source-symlink")

    def test_forwarded_all_must_be_same_domain_and_unmodified(self):
        self.write("src/mobe/daemon/__init__.py", "from mobe.kernel.interface import __all__\n")
        self.assert_kind("invalid-all-forwarding")
        self.write("src/mobe/daemon/__init__.py", "from .interface import __all__\n__all__.append('private')\n")
        self.assert_kind("mutated-export-table")

    def test_forwarding_cycle_is_rejected(self):
        self.write("src/mobe/daemon/interface.py", "from mobe.daemon import __all__\n")
        self.assert_kind("invalid-all-forwarding")

    def test_all_must_be_literal_unique_and_provider_backed(self):
        for source, kind in [
            ("__all__ = compute()\n", "nonliteral-all"),
            ("__all__ = ['Thing', 'Thing']\n", "duplicate-export"),
            ("__all__ = ['Missing']\n", "missing-export-provider"),
        ]:
            with self.subTest(source=source):
                self.write("src/mobe/daemon/interface.py", source)
                self.assert_kind(kind)

    def test_missing_static_provider_module_or_symbol_fails(self):
        for source, kind in [
            ("from .impl.missing import Thing\n__all__=['Thing']\n", "missing-internal-module"),
            ("from .impl.thing import Missing as Thing\n__all__=['Thing']\n", "missing-export-provider"),
        ]:
            with self.subTest(source=source):
                self.write("src/mobe/daemon/interface.py", source)
                self.assert_kind(kind)

    def test_exact_lazy_map_and_forwarding_pass(self):
        self.lazy()
        self.consumer("from mobe.identity import Thing\n")
        report = self.report()
        self.assertEqual(report["status"], "PASS", report)
        self.assertEqual(report["dynamicCallsResolved"], 1)
        self.assertTrue(any(row["kind"] == "lazy-provider" for row in report["edges"]))

    def test_lazy_semantic_symbol_alias_is_supported(self):
        self.lazy("('mobe.identity.impl.thing', 'Thing')", "symbol_name")
        path = self.root / "src/mobe/identity/interface.py"
        path.write_text(path.read_text().replace("module_path = _FACADE_EXPORTS[name]", "module_path, symbol_name = _FACADE_EXPORTS[name]"))
        report = self.report()
        self.assertEqual(report["status"], "PASS", report)
        self.write("src/mobe/identity/impl/thing.py", "class Different:\n    pass\n")
        self.assert_kind("missing-export-provider")

    def test_literal_lazy_import_must_match_provider_map(self):
        self.lazy("('mobe.identity.impl.thing', 'Thing')", "symbol_name")
        path = self.root / "src/mobe/identity/interface.py"
        source = path.read_text().replace("module_path =", "_, symbol_name =")
        source = source.replace("import_module(module_path)", "import_module('mobe.identity.impl.thing')")
        path.write_text(source)
        report = self.report()
        self.assertEqual(report["status"], "PASS", report)
        self.assertEqual(report["dynamicCallsResolved"], 1)
        self.assertTrue(any(row["kind"] == "lazy-provider" for row in report["edges"]))

        path.write_text(source.replace("('mobe.identity.impl.thing', 'Thing')", "('mobe.daemon.impl.thing', 'Thing')"))
        self.assert_kind("missing-export-provider")

    def test_lazy_map_keys_must_match_all(self):
        self.lazy()
        path = self.root / "src/mobe/identity/interface.py"
        path.write_text(path.read_text().replace("__all__ = ['Thing']", "__all__ = ['Other']"))
        self.assert_kind("lazy-map-all-mismatch")

    def test_duplicate_or_computed_lazy_provider_is_not_waived(self):
        self.lazy("compute()")
        self.assert_kind("invalid-lazy-provider-map")
        self.lazy()
        path = self.root / "src/mobe/identity/interface.py"
        path.write_text(path.read_text().replace("{'Thing': 'mobe.identity.impl.thing'}", "{'Thing': 'mobe.identity.impl.thing', 'Thing': 'mobe.identity.impl.thing'}"))
        self.assert_kind("invalid-lazy-provider-map")

    def test_lazy_foreign_impl_or_higher_provider_is_an_ordinary_edge(self):
        self.lazy("'mobe.kernel.impl.thing'")
        self.assert_kind("public-face-bypass")
        self.lazy("'mobe.daemon.impl.thing'")
        self.assert_kind("reverse-domain")

    def test_lazy_missing_provider_fails(self):
        self.lazy("'mobe.identity.impl.missing'")
        self.assert_kind("missing-internal-module")

    def test_changed_lazy_call_shape_stays_blocked(self):
        self.lazy(symbol="'Different'")
        report = self.report()
        self.assertTrue(report["unknownDynamicCalls"], report)
        self.assertNotEqual(report["status"], "PASS")

    def test_additional_dynamic_call_is_not_blanket_exempted(self):
        self.lazy()
        path = self.root / "src/mobe/identity/interface.py"
        path.write_text(path.read_text() + "\ndef extra(target):\n    from importlib import import_module\n    return import_module(target)\n")
        report = self.report()
        self.assertEqual(report["status"], "BLOCKED", report)
        self.assertEqual(report["dynamicCallsResolved"], 1)
        self.assertEqual(len(report["unknownDynamicCalls"]), 1)
        self.assertIn("identity/interface.py", report["unknownDynamicCalls"][0]["site"])

    def test_mutating_lazy_table_is_rejected(self):
        self.lazy()
        path = self.root / "src/mobe/identity/interface.py"
        path.write_text(path.read_text() + "\n_FACADE_EXPORTS['Thing'] = 'mobe.shell.impl.thing'\n")
        self.assert_kind("mutated-export-table")

    def test_lazy_provider_table_without_getattr_cannot_claim_exports(self):
        self.write("src/mobe/identity/interface.py", "_FACADE_EXPORTS={'Thing':'mobe.identity.impl.thing'}\n__all__=['Thing']\n")
        self.assert_kind("missing-lazy-facade")

    def test_forwarding_all_alone_does_not_forward_public_attributes(self):
        self.write("src/mobe/daemon/__init__.py", "from .interface import __all__\n")
        self.assert_kind("missing-export-provider")

    def test_lazy_table_cannot_escape_the_audited_lookup(self):
        self.lazy()
        path = self.root / "src/mobe/identity/interface.py"
        path.write_text(path.read_text() + "\nescaped = _FACADE_EXPORTS\n")
        self.assert_kind("escaped-export-table")

    def test_builtin_dynamic_fromlist_child_is_not_a_face_bypass(self):
        self.consumer("__import__('mobe.kernel', fromlist=['impl'])\n")
        self.assert_kind("public-face-bypass")

    def test_narrow_root_version_metadata_is_supported(self):
        self.consumer("from mobe import __version__\n")
        self.assertEqual(self.report()["status"], "PASS")
        self.consumer("from mobe import unknown_metadata\n")
        self.assert_kind("public-face-bypass")

    def test_build_entry_literal_product_source_path_is_audited(self):
        self.write("src/mobe/gui_build_hook.py", """
            from pathlib import Path
            import runpy
            bundle = Path(__file__).parent / 'shell' / 'impl' / 'thing.py'
            runpy.run_path(str(bundle))
        """)
        report = self.report()
        self.assertEqual(report["status"], "PASS", report)
        self.assertTrue(any(edge["kind"] == "dynamic-source-path" for edge in report["edges"]))

    def test_dynamic_source_path_obeys_domain_and_unknown_path_blocks(self):
        self.consumer("from pathlib import Path\nimport runpy\nrunpy.run_path(str(Path(__file__).parent.parent.parent / 'shell' / 'impl' / 'thing.py'))\n", "kernel")
        self.assert_kind("reverse-domain")
        self.consumer("import runpy\nrunpy.run_path(unknown_path)\n", "kernel")
        self.assertEqual(self.report()["status"], "BLOCKED")

    def test_local_path_parameter_does_not_inherit_global_literal(self):
        self.write("src/mobe/gui_build_hook.py", """
            from pathlib import Path
            import runpy
            bundle = Path(__file__).parent / 'shell' / 'impl' / 'thing.py'
            def load(bundle):
                return runpy.run_path(str(bundle))
        """)
        self.assertEqual(self.report()["status"], "BLOCKED")

    def test_static_public_alias_reports_canonical_symbol(self):
        self.write("src/mobe/daemon/interface.py", "from .impl.thing import Thing as Alias\n__all__=['Alias']\n")
        self.write("src/mobe/daemon/__init__.py", "from .interface import __all__\nfrom .interface import Alias\n")
        report = self.report()
        self.assertEqual(report["status"], "PASS", report)
        face = next(row for row in report["publicFaces"] if row["module"] == "mobe.daemon")
        self.assertEqual(face["canonicalExports"]["Alias"], {"module": "mobe.daemon.impl.thing", "symbol": "Thing"})

    def test_literal_module_object_alias_has_exact_provider_handler(self):
        self.write("src/mobe/identity/interface.py", """
            _FACADE_EXPORTS = {'Thing': ('mobe.identity.impl.thing', None)}
            def __getattr__(name):
                try:
                    module_path, symbol_name = _FACADE_EXPORTS[name]
                except KeyError:
                    raise AttributeError(name) from None
                from importlib import import_module
                provider = import_module(module_path)
                export = provider if symbol_name is None else getattr(provider, symbol_name)
                globals()[name] = export
                return export
            __all__ = ['Thing']
        """)
        self.write("src/mobe/identity/__init__.py", "from .interface import __all__, __getattr__\n")
        report = self.report()
        self.assertEqual(report["status"], "PASS", {"status": report["status"], "violations": report["violations"], "unknown": report["unknownDynamicCalls"]})
        face = next(row for row in report["publicFaces"] if row["module"] == "mobe.identity")
        self.assertEqual(face["canonicalExports"]["Thing"], {"module": "mobe.identity.impl.thing", "symbol": None})

    def test_literal_and_aliased_dynamic_internal_edges_obey_direction(self):
        self.consumer("from importlib import import_module as load\nload('mobe.shell')\n", "kernel")
        self.assert_kind("reverse-domain")
        self.consumer("import importlib as il\nil.import_module('mobe.kernel.impl.thing')\n")
        self.assert_kind("public-face-bypass")

    def test_literal_relative_dynamic_import_is_resolved(self):
        self.consumer("import importlib\nimportlib.import_module('...kernel', __package__)\n")
        self.assertEqual(self.report()["status"], "PASS")

    def test_external_dynamic_literal_and_unrelated_callable_do_not_block(self):
        self.consumer("import importlib\nimportlib.import_module('json')\nclass Tool:\n    def import_module(self, x): pass\nTool().import_module(unknown)\n")
        self.assertEqual(self.report()["status"], "PASS")

    def test_native_engine_import_is_pinned_to_the_engine_backend(self):
        self.write(
            "src/mobe/core/engine/backends/native.py",
            "import importlib\nnative = importlib.import_module('mobe._core.actors')\n",
        )
        self.assertEqual(self.report()["status"], "PASS", self.report())
        self.write("src/mobe/kernel/impl/actor_runtime/backends/native.py",
                   "import importlib\nimportlib.import_module('mobe._core.actors')\n")
        self.assert_kind("native-module-import")

    def test_native_engine_allowance_is_exact(self):
        self.write(
            "src/mobe/core/engine/backends/native.py",
            "import importlib\nnative = importlib.import_module('mobe._core.other')\n",
        )
        self.assert_kind("missing-internal-module")
        self.write(
            "src/mobe/core/engine/backends/native.py",
            "from mobe._core import actors\n",
        )
        self.assert_kind("missing-internal-module")

    def test_type_checking_third_party_class_names_are_not_internal_modules(self):
        self.consumer("from typing import TYPE_CHECKING as TC\nif TC:\n    from collections.abc import Iterator\n    from mobe.kernel import Thing as Alias\n")
        self.assertEqual(self.report()["status"], "PASS")

    def test_product_only_scan_ignores_private_test_imports(self):
        self.write("tests/private.py", "from mobe.kernel.impl.thing import Thing\n")
        self.assertEqual(self.report()["status"], "PASS")

    def test_unknown_call_has_hash_and_qualified_stable_identity(self):
        self.consumer("def load(target):\n    import importlib\n    return importlib.import_module(target)\n")
        report = self.report()
        self.assertEqual(report["status"], "BLOCKED", report)
        unknown = report["unknownDynamicCalls"][0]
        self.assertEqual(unknown["owner"], "load")
        self.assertEqual(len(unknown["sha256"]), 64)
        self.assertEqual(unknown["site"], self.report()["unknownDynamicCalls"][0]["site"])

    def test_cli_nonzero_for_failure_and_json_output(self):
        self.consumer("from mobe.shell import Thing\n", "kernel")
        result = subprocess.run([sys.executable, str(SCRIPT), "--root", str(self.root)], text=True, capture_output=True)
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertEqual(json.loads(result.stdout)["status"], "FAIL")


CLIENT = "mobe.cli.commands.probe"
KERNEL = "mobe.kernel.impl.probe"
STORE = "mobe.core.domain.cells.kinds.user.store"
DEBT = f"from {STORE} import Token\n"
BYPASS = f"{STORE}:Token [from]"


class PrunedBaselineTests(unittest.TestCase):
    """`--write-pruned-baseline` generates the ledger, a declared generated output.

    A ledger row carries a human `reason`, so a scan cannot rebuild one. The generator
    writes the rows of the base ledger that the tree still reports, each as the base has it.
    """

    def setUp(self):
        directory = tempfile.TemporaryDirectory(prefix="mobe-pruned-baseline-")
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.git("init", "-q")
        for relative, text in GATE.mrules.SCAFFOLD.items():
            (self.root / relative).parent.mkdir(parents=True, exist_ok=True)
            (self.root / relative).write_text(text)
        self.write(CLIENT, DEBT * 2)
        self.write(KERNEL, DEBT)
        self.write(STORE, "Token = 1\n")
        self.ledger = GATE.mrules.ledger_path(self.root)

    def git(self, *args):
        return subprocess.check_output(["git", "-C", str(self.root), "-c", "user.name=Boundary Fixture",
                                        "-c", "user.email=fixture@example.invalid", *args], text=True).strip()

    def write(self, module, text):
        target = self.root / "src" / (module.replace(".", "/") + ".py")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text)

    def commit(self):
        self.git("add", ".")
        self.git("commit", "--no-verify", "-qm", "fixture")
        return self.git("rev-parse", "HEAD")

    def seed(self):
        """A base ledger that holds every finding of the tree, as the first seed wrote one."""

        report = GATE.audit_tree(self.root)
        self.ledger.parent.mkdir(parents=True, exist_ok=True)
        self.ledger.write_text(GATE.mrules.render_ledger(GATE.mrules.seed_entries(report)))
        self.base = self.commit()

    def generate(self, *extra):
        self.ledger.unlink()
        result = subprocess.run([sys.executable, "-I", "-B", str(SCRIPT), "--root", str(self.root),
                                 "--write-pruned-baseline", "--base-ref", self.base, *extra],
                                text=True, capture_output=True)
        self.assertEqual(json.loads(result.stdout)["status"], "PASS" if result.returncode == 0 else "FAIL", result.stderr)
        return result

    def rows(self):
        return GATE.mrules.read_ledger(self.ledger)

    def test_unchanged_tree_regenerates_the_base_ledger_byte_for_byte(self):
        self.seed()
        committed = self.ledger.read_bytes()
        result = self.generate()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.ledger.read_bytes(), committed)
        self.assertEqual(json.loads(result.stdout)["baseline"], {"mode": "prune", "baseEntries": 4, "entries": 4,
                                                                 "removed": 0, "growth": {}})

    def test_prune_drops_the_rows_the_tree_no_longer_reports_and_keeps_the_rest_whole(self):
        self.seed()
        committed = self.rows()
        self.write(KERNEL, "Token = None\n")
        self.assertEqual(sorted(row["kind"] for row in GATE.scan(self.root, self.base)["violations"]),
                         ["stale-module-boundary", "stale-module-boundary"])
        self.assertEqual(self.generate().returncode, 0)
        pruned = self.rows()
        self.assertEqual(set(pruned), set(committed) - {(rule, KERNEL, BYPASS) for rule in ("public-face-bypass", "reverse-domain")})
        self.assertEqual([pruned[key] for key in pruned], [committed[key] for key in pruned])
        self.assertEqual(GATE.scan(self.root, self.base)["violations"], [])
        self.assertEqual(GATE.scan(self.root)["status"], "PASS")

    def test_a_dropped_occurrence_lowers_the_count_and_keeps_the_row(self):
        self.seed()
        self.write(CLIENT, DEBT)
        self.assertEqual(self.generate().returncode, 0)
        pruned = self.rows()
        self.assertEqual(len(pruned), 4)
        self.assertEqual(pruned["public-face-bypass", CLIENT, BYPASS]["count"], 1)
        self.assertEqual(GATE.scan(self.root, self.base)["violations"], [])

    def test_a_kept_row_keeps_its_reason_target_and_witness(self):
        self.seed()
        committed = self.rows()
        self.write(KERNEL, "Token = None\n")
        self.generate()
        self.assertEqual(self.rows()["M1/client-core", CLIENT, "domain"], committed["M1/client-core", CLIENT, "domain"])

    def test_a_finding_the_base_does_not_hold_has_no_generated_output(self):
        self.write(KERNEL, "Token = None\n")
        self.seed()
        self.write(KERNEL, DEBT)
        result = self.generate()
        self.assertEqual(result.returncode, 1)
        self.assertFalse(self.ledger.exists())
        self.assertEqual(json.loads(result.stdout)["baseline"]["growth"], {})
        self.assertEqual(sorted(line.split(":")[0] for line in result.stderr.splitlines()
                                if f"module-boundary {KERNEL} -> {BYPASS} ×1" in line),
                         ["public-face-bypass", "reverse-domain"])

    def test_a_tree_that_fails_the_gate_has_no_generated_output(self):
        self.seed()
        self.write("mobe.daemon.impl.broken", "def broken(:\n")
        result = self.generate()
        self.assertEqual(result.returncode, 1)
        self.assertFalse(self.ledger.exists())
        self.assertIn("parse-error", result.stderr)

    def test_write_mode_needs_the_exact_base(self):
        self.seed()
        result = self.generate("--base-ref", "HEAD")
        self.assertEqual(result.returncode, 1)
        self.assertFalse(self.ledger.exists())

    def test_a_drifted_target_is_written_as_the_base_has_it(self):
        """Target drift does not fail the gate, and the generator does not sync it: the row keeps
        the target and the witness of the base, so a sync is never part of a generated diff."""

        for module in (CLIENT, KERNEL, STORE):
            (self.root / "src" / (module.replace(".", "/") + ".py")).unlink()
        pac, ipc, harness = "mobe.daemon.impl.pac.x", "mobe.daemon.impl.ipc.x", "mobe.daemon.impl.harnesses.claude.y"
        self.write(pac, f"import {ipc}\n")
        self.write(ipc, "X = 1\n")
        self.write(harness, "Y = 1\n")
        self.seed()
        committed = self.rows()
        self.assertEqual(set(committed), {("M2/domain-edge-app", pac, "edge")})
        self.write(pac, f"import {harness}\n")
        report = GATE.scan(self.root, self.base)
        self.assertEqual((report["status"], len(report["mDiagnostics"])), ("PASS", 1))
        self.assertEqual(self.generate().returncode, 0)
        self.assertEqual(self.ledger.read_bytes(), GATE.mrules.render_ledger(list(committed.values())).encode())


if __name__ == "__main__":
    unittest.main()


# ---------------------------------------------------------------------------------------
# `src/mobe/skills/**` IS DATA, NOT A SIXTH DOMAIN.
#
# `ste100/SKILL.md` documents its linter by a path RELATIVE to the skill directory, so the
# payload must ship inside the wheel; the five-domain rule is derived from the path and
# therefore rejects any `.py` there by construction.  The gate exempts the data area from the
# DOMAIN judgement ONLY -- the files are still parsed, still registered, and still checked for
# parse errors, symlinks and duplicate modules, because they are exactly the files that go
# into the package.  The invariant is enforced in BOTH directions and these tests pin every
# part of it, including the parts that must NOT relax.
# ---------------------------------------------------------------------------------------


class DataAreaTests(ModuleBoundaryTests):
    """The data-area exemption, its two hard failures, and what must NOT be relaxed."""

    def test_data_area_is_exempt_from_the_domain_rule(self):
        self.write("src/mobe/skills/ste100/scripts/ste-lint.py", "VALUE = 1\n")
        report = self.report()
        self.assertEqual(report["status"], "PASS", report)
        self.assertFalse(
            [row for row in report["violations"] if row["kind"] == "unmapped-product-file"],
            report,
        )

    def test_a_sibling_directory_is_not_swallowed_by_the_data_area(self):
        """Segment comparison, not string prefix: `skills-extra/` is NOT the data area."""

        self.write("src/mobe/skills-extra/thing.py", "VALUE = 1\n")
        self.assert_kind("unmapped-product-file")

    def test_product_code_import_of_data_area_fails(self):
        self.write("src/mobe/skills/stc/tools/cli.py", "VALUE = 1\n")
        self.consumer("from mobe.skills.stc.tools import cli\n")
        self.assert_kind("data-area-import")

    def test_data_area_import_of_product_code_fails(self):
        """The hole this closes: before the change this import reported NOTHING."""

        self.write(
            "src/mobe/skills/stc/tools/cli.py",
            "from mobe.daemon.impl.thing import Thing\n",
        )
        self.assert_kind("data-area-imports-product-code")

    def test_data_area_internal_import_is_not_a_false_positive(self):
        self.write("src/mobe/skills/stc/tools/core.py", "VALUE = 1\n")
        self.write(
            "src/mobe/skills/stc/tools/cli.py",
            "from mobe.skills.stc.tools import core\n",
        )
        self.assertEqual(self.report()["status"], "PASS", self.report())

    def test_data_area_still_reports_a_symlink(self):
        """The payload ships; a link crossing the package boundary is still a defect."""

        target = self.write("src/mobe/skills/stc/tools/real.py", "VALUE = 1\n")
        link = self.root / "src/mobe/skills/stc/tools/link.py"
        link.symlink_to(target)
        self.assert_kind("source-symlink")

    def test_data_area_still_reports_a_parse_error(self):
        self.write("src/mobe/skills/stc/tools/broken.py", "def broken(:\n")
        self.assert_kind("parse-error")

    def test_data_area_dynamic_import_of_product_code_fails(self):
        """The STATIC rule must not be bypassable through the reflective route.

        hot-fixer's review point: `dynamic_imports()` resolves through the same `edge()`, so
        this path IS blocked today -- but nothing pinned it, and a later refactor of
        `dynamic_imports` would reopen the hole WITHOUT going red.  This test is that pin.
        """

        self.write(
            "src/mobe/skills/stc/tools/cli.py",
            "import importlib\n"
            "MODULE = importlib.import_module(\"mobe.daemon.impl.thing\")\n",
        )
        self.assert_kind("data-area-imports-product-code")

    def test_data_area_importing_the_package_root_fails(self):
        """`mobe` itself is not a data-area module, and that is deliberate.

        Direction 2 fails for ANY non-data-area internal target, including the package root:
        the invariant is "the payload must not import product code", and the root is product
        code.  Pinned so it is read as intent rather than as a false positive.
        """

        self.write("src/mobe/skills/stc/tools/cli.py", "import mobe\n")
        self.assert_kind("data-area-imports-product-code")

    def test_structural_limits_still_governs_the_data_area(self):
        """The OTHER script in the same CI step must NOT be relaxed with this one.

        It measures file and line budgets rather than domains, so the data area is still a
        set of module directories to it.  This test exists so that a later "consistency
        cleanup" cannot exempt both checks at once.
        """

        for index in range(8):
            self.write(f"src/mobe/skills/payload/mod_{index}.py", "VALUE = 1\n")
        report = LIMITS.scan(self.root)
        kinds = [row["kind"] for row in report["violations"]]
        self.assertIn("module-file-count", kinds, report)


class LazyFacadeBudgetTests(unittest.TestCase):
    """The real lazy facades keep their shape and their line budget.

    A merge from a branch that never received the compression can silently
    re-expand those tables (that happened once already and pushed both facades
    back over 1000 lines).  This reads the actual files and tables, so the
    guard cannot pass by construction.
    """

    REPO = Path(__file__).resolve().parents[4]
    BUDGET = 900
    #: Names that must stay imported in the facade itself and are therefore not
    #: part of the split's table:
    #: * the model-vendor vocabulary below -- the terminology lint exempts only
    #:   ``interface.py``, so copying those import lines into a new file would
    #:   reintroduce non-whitelisted "provider" hits.
    FACADE_KEPT = {
        "daemon": {
            "ModelProviderError",
            "validate_model_selection",
        },
        "identity": {"DeviceLoginRunner", "OIDC_IDENTITY_MODE", "ProviderAuthAuthority"},
    }

    def _facade(self, domain: str) -> tuple[Path, ast.Module, str]:
        path = self.REPO / "src" / "mobe" / domain / "interface.py"
        self.assertTrue(path.is_file(), path)
        source = path.read_text(encoding="utf-8")
        return path, ast.parse(source), source

    def test_lazy_facades_keep_their_tables_and_stay_under_budget(self):
        for domain in ("daemon", "identity"):
            with self.subTest(domain=domain):
                path, tree, source = self._facade(domain)
                alls = [
                    node for node in tree.body
                    if isinstance(node, ast.Assign)
                    and any(getattr(t, "id", "") == "__all__" for t in node.targets)
                ]
                maps = [
                    node for node in tree.body
                    if isinstance(node, ast.Assign)
                    and any(getattr(t, "id", "") == "_FACADE_EXPORTS" for t in node.targets)
                ]
                self.assertEqual(len(alls), 1, f"{path} must declare one __all__")
                self.assertEqual(len(maps), 1, f"{path} must declare one _FACADE_EXPORTS")
                self.assertIsInstance(alls[0].value, ast.List, f"{path} __all__ must be literal")
                self.assertIsInstance(maps[0].value, ast.Dict, f"{path} table must be literal")
                names = [element.value for element in alls[0].value.elts]
                keys = [key.value for key in maps[0].value.keys]
                self.assertTrue(names, f"{path} __all__ is empty")
                self.assertEqual(
                    sorted(names), sorted(keys),
                    f"{path} _FACADE_EXPORTS and __all__ disagree",
                )
                self.assertGreaterEqual(len(source.splitlines()), 100)
                self.assertLessEqual(
                    len(source.splitlines()), self.BUDGET,
                    f"{path} is {len(source.splitlines())} lines; the lazy facade "
                    f"budget is {self.BUDGET} (keep the export tables, move data out)",
                )

                types_module = {"daemon": "edge/api/facade", "identity": "app/identity_facade"}[domain]
                types_path = self.REPO / "src/mobe/core" / types_module / "types.py"
                self.assertTrue(types_path.is_file(), types_path)
                types_tree = ast.parse(types_path.read_text(encoding="utf-8"))
                types_all = [
                    node for node in types_tree.body
                    if isinstance(node, ast.Assign)
                    and any(getattr(t, "id", "") == "__all__" for t in node.targets)
                ]
                self.assertEqual(len(types_all), 1, f"{types_path} must declare one __all__")
                kept = self.FACADE_KEPT[domain]
                split_names = {element.value for element in types_all[0].value.elts}
                self.assertEqual(
                    split_names | kept,
                    set(names),
                    f"{types_path} must re-export the facade's public names "
                    "(minus the explicitly kept ones)",
                )
                self.assertTrue(
                    split_names.isdisjoint(kept),
                    f"{types_path} must not duplicate a facade-kept name",
                )
                self.assertLessEqual(
                    len(types_path.read_text(encoding="utf-8").splitlines()),
                    1000,
                    f"{types_path} must stay inside the 1000-line structural limit",
                )
