"""The private launch data controls the decision worker's model and credentials."""
from mobe.core.app.application.wiring.delivery_hooks import python_worker_delivery_gate

import json
import os
import subprocess
import sys

import pytest

MODEL = "typesafe/jev-latest"
OTHER = "typesafe/jev-preview"


def test_ambient_key_and_file_cannot_start_an_unbound_worker(tmp_path):
    path = tmp_path / ".config" / "typesafe" / "env"
    path.parent.mkdir(parents=True)
    path.write_text("TYPESAFE_API_KEY=synthetic-legacy")
    result = subprocess.run(
        [sys.executable, "-I", "-B", "-m", "mobe.core.edge.adapters.harness.python_worker._python_worker", "--kind", "jev"],
        env={"HOME": str(tmp_path), "PATH": os.defpath, "TYPESAFE_API_KEY": "synthetic-legacy"},
        capture_output=True, input=b'', timeout=8,
    )
    assert result.returncode != 0 and b'"ready"' not in result.stdout
    assert b"synthetic-legacy" not in result.stderr


@pytest.mark.parametrize(("override", "expected"), [(None, MODEL), (OTHER, OTHER), ("jev-preview", OTHER),
                                                    ("other/jev-preview", None), ("group/test", None), ("unknown", "typesafe/unknown"), ("typesafe/a/b", None), ("other/../a", None)])
def test_payload_selection_is_limited_to_the_bound_instance(override, expected):
    from mobe.core.edge.adapters.harness.python_worker.binding import WorkerBinding

    binding = WorkerBinding.decode(json.dumps({"model": MODEL, "url": "http://127.0.0.1:9", "key": "synthetic"}))
    if expected is None:
        with pytest.raises(ValueError):
            binding.select(override)
    else:
        assert binding.select(override) == expected


def test_bound_launch_rejects_a_custom_command_before_spawn(tmp_path):
    from mobe.core.edge.adapters.harness.python_worker import PythonHarnessProcess
    from mobe.core.runtime.harness.protocol.common import HarnessStartError
    from mobe.kernel import HarnessLaunchSpec
    from .support import bound_spec, child_launch

    spec = bound_spec(HarnessLaunchSpec("jev", "decision", True, cwd=str(tmp_path), command=("custom-worker",)))
    with pytest.raises(HarnessStartError, match="packaged command"):
        PythonHarnessProcess(spec, complete_launch=child_launch({"HOME": str(tmp_path)}), delivery_gate=python_worker_delivery_gate)
