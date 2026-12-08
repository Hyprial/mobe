"""Validate actual archived inputs and refusal to accept mismatched evidence."""
import copy
import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

HERE = Path(__file__).resolve().parent
SPEC = importlib.util.spec_from_file_location("materialize", HERE / "materialize.py")
MODULE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MODULE)


class MaterializeTests(unittest.TestCase):
    def setUp(self):
        self.manifest = json.loads((HERE / "manifest.json").read_text())

    def test_all_archived_versions_match_their_pinned_bytes(self):
        for key, item in self.manifest["versions"].items():
            with self.subTest(version=key):
                data = MODULE.materialize(key, self.manifest)
                self.assertEqual(MODULE.sha256(data), item["neutral_sha256"])
                self.assertEqual(len(data), item["neutral_bytes"])

    def test_original_modes_match_the_historical_recordings(self):
        for key, item in self.manifest["versions"].items():
            with self.subTest(version=key):
                data = MODULE.materialize(key, self.manifest, "original")
                self.assertEqual(MODULE.sha256(data), item["original_sha256"])
                self.assertEqual(len(data), item["original_bytes"])

    def test_unpinned_git_record_is_rejected(self):
        data = copy.deepcopy(self.manifest)
        data["normalization"]["source"]["object_sha256"] = "0" * 64
        with self.assertRaisesRegex(ValueError, "Git object checksum mismatch"):
            MODULE.materialize("current", data, "original")

    def test_wrong_replacement_position_is_rejected(self):
        data = copy.deepcopy(self.manifest)
        data["versions"]["current"]["replacement_offsets"][0] += 1
        with self.assertRaisesRegex(ValueError, "offset mismatch"):
            MODULE.materialize("current", data, "original")

    def test_missing_git_record_reports_the_dependency(self):
        data = copy.deepcopy(self.manifest)
        data["normalization"]["source"]["commit"] = "0" * 40
        with self.assertRaisesRegex(ValueError, "git fetch origin"):
            MODULE.materialize("current", data, "original")

    def test_changed_base_checksum_is_rejected(self):
        data = copy.deepcopy(self.manifest)
        data["versions"]["alice-input"]["neutral_sha256"] = "0" * 64
        with self.assertRaisesRegex(ValueError, "checksum mismatch"):
            MODULE.materialize("share-54", data)

    def test_changed_delta_checksum_is_rejected(self):
        data = copy.deepcopy(self.manifest)
        data["versions"]["share-54"]["patch_sha256"] = "0" * 64
        with self.assertRaisesRegex(ValueError, "checksum mismatch"):
            MODULE.materialize("share-54", data)

    def test_output_is_exact_and_different_existing_bytes_are_not_overwritten(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "current.html"
            command = [sys.executable, str(HERE / "materialize.py"), "--version", "current", "--output", str(target)]
            subprocess.run(command, check=True, capture_output=True)
            self.assertEqual(target.read_bytes(), MODULE.materialize("current", self.manifest))
            subprocess.run(command, check=True, capture_output=True)
            target.write_text("keep this file")
            result = subprocess.run(command, check=False, capture_output=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual(target.read_text(), "keep this file")


if __name__ == "__main__":
    unittest.main()
