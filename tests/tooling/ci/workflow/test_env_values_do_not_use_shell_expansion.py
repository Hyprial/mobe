"""GitHub Actions passes shell references in env values through literally."""

from __future__ import annotations

import re
from collections.abc import Iterator

import yaml

from tests.support.ci.ci_workflow_policy import workflow_files, workflow_text

SHELL_REFERENCE = re.compile(r"\$\{[A-Za-z_][A-Za-z0-9_]*\}")


def _env_blocks(workflow: dict) -> Iterator[tuple[str, dict]]:
    yield "env", workflow.get("env") or {}
    for job_id, job in (workflow.get("jobs") or {}).items():
        label = f"jobs.{job_id}"
        yield f"{label}.env", job.get("env") or {}
        for index, step in enumerate(job.get("steps") or []):
            yield f"{label}.steps[{index}].env", step.get("env") or {}


def test_workflow_env_values_do_not_use_shell_expansion() -> None:
    offenders = []
    for path in workflow_files():
        workflow = yaml.safe_load(workflow_text(path)) or {}
        for label, env in _env_blocks(workflow):
            offenders.extend(
                f"{path.name}:{label}.{name}"
                for name, value in env.items()
                if isinstance(value, str) and SHELL_REFERENCE.search(value)
            )

    assert offenders == [], (
        "Use a GitHub Actions expression in env or expand the variable in run. "
        "Shell references found in:\n" + "\n".join(offenders)
    )
