"""Control cases for the POSIX runner. No product imports or live host probes."""

import importlib.util
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[4]
SCRIPT = ROOT / "scripts/ci/run_isolated.py"


@unittest.skipUnless(sys.platform in ("linux", "darwin"), "POSIX runner")
class RunnerTests(unittest.TestCase):
    def setUp(self):
        spec = importlib.util.spec_from_file_location("runner", SCRIPT)
        assert spec is not None and spec.loader is not None
        self.runner = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.runner)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.ticket = self.runner.Run(self.root, 30)

    def test_literal_arguments_and_expected_failure(self):
        command = 'tool "two words" "$HOME" ";"'
        self.assertEqual(self.runner.steps(command, "")[0][1], ["tool", "two words", "$HOME", ";"])
        plan = self.root / "plan.json"
        step = {"name": "red", "argv": ["false"], "expect": 1}
        plan.write_text(json.dumps({"steps": [step]}))
        self.assertEqual(self.runner.steps("", str(plan)), [("red", ["false"], 1)])
        for invalid in ([], [step, step], [dict(step, name="../bad")], [dict(step, argv="x")],
                        [dict(step, expect=True)], [dict(step, argv=[])], [dict(step, expect=124)]):
            plan.write_text(json.dumps({"steps": invalid}))
            with self.assertRaises(ValueError):
                self.runner.steps("", str(plan))

    def test_raw_exit_and_logs_survive_failure(self):
        with self.assertRaises(self.runner.Blocked):
            self.ticket.call("red", ["/bin/sh", "-c", "printf out; printf err >&2; exit 7"], self.ticket.end)
        self.assertEqual((self.ticket.evidence / "red.log").read_bytes(), b"outerr")
        row = self.ticket.data["stages"][-1]
        self.assertEqual(row["rc"], 7)
        self.assertTrue(row["group_absent"])
        self.ticket.call("expected", ["/usr/bin/false"], self.ticket.end, expect=1)

    def test_timeout_kills_term_ignoring_group(self):
        with self.assertRaises(TimeoutError):
            self.ticket.call("stall", ["/bin/sh", "-c", "trap '' TERM; sleep 60 & wait"], time.monotonic() + 0.5)
        row = self.ticket.data["stages"][-1]
        self.assertTrue(row["timed_out"])
        self.assertEqual(row["rc"], -signal.SIGKILL)
        self.assertTrue(row["group_absent"])
        with self.assertRaises(ProcessLookupError):
            os.killpg(row["pgid"], 0)

    def test_group_permission_error_needs_positive_departure_evidence(self):
        denied = PermissionError(1, "Operation not permitted")
        with patch.object(os, "killpg", side_effect=[denied, ProcessLookupError()]):
            probe = {"pgid": 1234}
            self.assertTrue(self.runner.group_pending(probe))
            self.assertFalse(self.runner.group_pending(probe))
        self.assertEqual(probe["group_permission_errors"], {"signal=0,errno=1": 1})
        with patch.object(os, "killpg", side_effect=denied), self.assertRaises(self.runner.Blocked):
            self.ticket.call("unknown", ["/usr/bin/true"], self.ticket.end)
        row = json.loads(self.ticket.receipt.read_text())["stages"][-1]
        self.assertEqual(row["rc"], 0)
        self.assertFalse(row["group_absent"])
        self.assertIn("signal=0,errno=1", row["group_permission_errors"])

    def test_leader_success_does_not_hide_background_process(self):
        with self.assertRaises(self.runner.Blocked):
            self.ticket.call("leak", ["/bin/sh", "-c", "sleep 60 & exit 0"], self.ticket.end)
        row = self.ticket.data["stages"][-1]
        self.assertEqual(row["rc"], 0)
        self.assertTrue(row["leftover"])
        self.assertTrue(row["group_absent"])

    def test_private_environment_and_sandbox(self):
        with patch.dict(os.environ, {"TOKEN": "do-not-forward", "GIT_DIR": "/elsewhere"}):
            env = self.runner.environment(self.ticket.work, None)
        self.assertFalse({"TOKEN", "GIT_DIR", "SSH_AUTH_SOCK", "MAKEFLAGS"} & env.keys())
        for key in ("HOME", "TMPDIR", "MOBE_HOME", "XDG_RUNTIME_DIR", "UV_CACHE_DIR"):
            self.assertTrue(Path(env[key]).is_relative_to(self.ticket.work))
        self.assertEqual(env["UV_OFFLINE"], "1")
        self.assertEqual(env["MOBE_NETWORK_ISOLATED"], "1")
        prefix = self.runner.sandbox(self.ticket.work, None)
        self.assertNotIn(str(ROOT), prefix)
        self.assertNotIn(str(self.ticket.evidence), prefix)
        if sys.platform == "linux":
            self.assertIn("--unshare-net", prefix)
            self.assertIn("--unshare-pid", prefix)
            self.assertNotIn("/", prefix)
        else:
            self.assertIn("(deny network*)", " ".join(prefix))

    def test_inputs_reject_live_directories_and_links(self):
        with self.assertRaises(ValueError):
            self.runner.unpack_inputs(self.root, self.ticket.work, self.ticket.end)
        tar = self.runner.tarfile
        path = self.root / "offline.tar"
        with tar.open(path, "w") as output:
            link = tar.TarInfo("outside")
            link.type = tar.SYMTYPE
            link.linkname = "/run"
            output.addfile(link)
        with self.assertRaises(ValueError):
            self.runner.unpack_inputs(path, self.ticket.work, self.ticket.end)

    def test_mac_fork_and_loopback_require_guard(self):
        with patch.object(self.runner.sys, "platform", "darwin"), patch.dict(os.environ, {}, clear=True):
            default = self.runner.sandbox(self.ticket.work, None)[-1]
            self.assertIn("(deny process-fork)", default)
            self.assertIn('(allow file-read* file-test-existence (literal "/"))', default)
            self.assertNotIn('(subpath "/")', default)
            os.environ["ISOLATED_PORT"] = "31415"
            with self.assertRaises(ValueError):
                self.runner.mac_options()
            os.environ.update(ISOLATED_GUARD="/usr/bin/true", ISOLATED_CHILDREN="1")
            profile = self.runner.sandbox(self.ticket.work, None)[-1]
            self.assertIn('remote ip "localhost:31415"', profile)
            self.assertNotIn("(deny process-fork)", profile)

    def test_guard_required_and_disk_boundary(self):
        with patch.object(self.runner.sys, "platform", "linux"), patch.dict(os.environ, {}, clear=True):
            with self.assertRaises(ValueError):
                self.runner.guard_path()
            with patch.object(self.runner.shutil, "disk_usage") as disk:
                disk.return_value.free = 100 * 2**30 - 1
                with self.assertRaises(self.runner.Blocked):
                    self.ticket.check_host("before", Path("/usr/bin/true"), self.ticket.end)
                disk.return_value.free += 1
                self.ticket.check_host("after", Path("/usr/bin/true"), self.ticket.end)
                with self.assertRaises(self.runner.Blocked):
                    self.ticket.check_host("changed", Path("/usr/bin/false"), self.ticket.end)

    def test_acceptance_required_and_identity_checked(self):
        self.ticket.save()
        with self.assertRaises(self.runner.Blocked):
            self.ticket.finalize(Path("/usr/bin/false"))
        self.assertTrue(self.ticket.work.exists())
        self.ticket.work.rename(self.root / "original")
        self.ticket.work.mkdir()
        with self.assertRaises(self.runner.Blocked):
            self.ticket.finalize(Path("/usr/bin/true"))
        self.assertTrue(self.ticket.work.exists())

    def test_approved_cleanup_keeps_evidence(self):
        other = self.root / "outside"
        other.write_text("preserved")
        (self.ticket.work / "link").symlink_to(other)
        self.ticket.save()
        self.ticket.finalize(Path("/usr/bin/true"))
        self.assertFalse(self.ticket.work.exists())
        self.assertEqual(other.read_text(), "preserved")
        self.assertTrue((self.ticket.evidence / "result.json").is_file())

    def test_make_never_evaluates_command_as_make_code(self):
        (self.root / "Makefile").write_bytes((ROOT / "Makefile").read_bytes())
        interpreter = self.root / "interpreter"
        interpreter.write_text('#!/bin/sh\nprintf "%s" "$CMD"\n')
        interpreter.chmod(0o700)
        literal = 'tool "$(shell printf touched > marker)" "$HOME"'
        result = subprocess.run(["make", "-s", "test-isolated", f"CMD={literal}"], cwd=self.root,
                                env={"PATH": "/usr/bin:/bin", "ISOLATED_PYTHON": str(interpreter)}, capture_output=True, timeout=5)
        self.assertFalse((self.root / "marker").exists())
        self.assertEqual(result.stdout.decode(), literal, result.stderr)


if __name__ == "__main__":
    unittest.main()
