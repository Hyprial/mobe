"""A10 uses the event commit as its ceiling, including after a deletion."""

import importlib.util
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

SCRIPT = Path(__file__).resolve().parents[4] / 'scripts/ci/check_module_boundaries.py'
SPEC = importlib.util.spec_from_file_location('gui_boundary_gate', SCRIPT)
assert SPEC is not None and SPEC.loader is not None
GATE = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = GATE
SPEC.loader.exec_module(GATE)
HOST = 'src/mobe/gui/host/app.py'
CORE = 'src/mobe/core/app/upgrade_bootstrap.py'
APP = 'from fastapi import FastAPI as Server\nservice = Server()\nservice.get("/old")(view)\n'
OLD = 'from mobe.gui import launcher as old\n'


class GuiRatchetTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.git('init', '-q')
        for name, body in GATE.mrules.SCAFFOLD.items():
            self.write(name, body)
        self.write(GATE.mrules.LEDGER_RELATIVE_PATH, GATE.mrules.render_ledger([]))
        self.write(HOST, APP)
        self.write(CORE, OLD)
        self.base = self.snapshot()

    def git(self, *args):
        return subprocess.check_output(['git', '-C', str(self.root), *args], text=True).strip()

    def snapshot(self):
        self.git('add', '.')
        self.git('-c', 'user.name=Fixture', '-c', 'user.email=fixture@example.invalid',
                 '-c', 'commit.gpgsign=false', 'commit', '-qm', 'base')
        return self.git('rev-parse', 'HEAD')

    def write(self, path, body):
        target = self.root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(body, encoding='utf-8')

    def findings(self):
        report = GATE.scan(self.root, self.base)
        return [row for row in report['violations'] if row['kind'] == 'A10']

    def test_existing_sites_and_unrelated_clients_are_allowed(self):
        self.write(HOST, '\n' + APP + 'data.get("/key")\nclient.post("/outbound")\n')
        self.write(CORE, 'import http.server\nfrom mobe import gui_build_hook\n' + OLD)
        self.assertEqual(self.findings(), [])

    def test_each_framework_and_dynamic_import_is_counted_by_symbol(self):
        for addition in ('from fastapi import Request as R', 'import starlette.responses as r',
                         'import uvicorn', 'from importlib import import_module as load\nload("fastapi")',
                         'from fastapi import FastAPI'):
            with self.subTest(addition=addition):
                self.write(HOST, APP + addition + '\n')
                self.assertEqual(len(self.findings()), 1)

    def test_routes_factories_and_duplicate_registrations(self):
        for addition in ('service.get("/old")(view)', 'service = Server()',
                         '@service.post("/new")\ndef post(): pass', 'service.add_api_route("/new", view)',
                         'service.include_router(child)', 'service.mount("/new", child)',
                         'service.websocket("/live")(stream)', 'router.add_websocket_route("/live", stream)'):
            with self.subTest(addition=addition):
                self.write(HOST, APP + addition + '\n')
                self.assertTrue(self.findings())
        self.write(HOST, APP.replace('/old', '/replacement'))
        self.assertTrue(self.findings())

    def test_core_absolute_relative_and_dynamic_dependencies(self):
        for addition in ('from mobe import gui', 'from ...gui import termination',
                         'import mobe.gui.host as alias', '__import__("mobe.gui")'):
            with self.subTest(addition=addition):
                self.write(CORE, OLD + addition + '\n')
                self.assertEqual(len(self.findings()), 1)

    def test_deletion_cannot_fund_a_move_or_be_restored_on_the_next_base(self):
        self.write(HOST, '')
        self.write(CORE, '')
        self.assertEqual(self.findings(), [])
        self.write('src/mobe/gui/host/second.py', APP)
        self.assertTrue(self.findings())
        self.base = self.snapshot()
        self.write(CORE, OLD)
        self.assertEqual(len(self.findings()), 1)
