# Documented: commit status contexts are case-insensitive.
# https://docs.github.com/en/rest/commits/statuses#create-a-commit-status
# Measured 2026-12-22: the check_name filter of the check-runs API is
# case-sensitive on one commit.
# https://docs.github.com/en/rest/checks/runs#list-check-runs-for-a-git-reference
# The parser here and the one GitHub runs may split lines differently at other
# line-break and control characters, so a file that has any is never "normal".
# UNKNOWN: whether a required check matches a check-run name case-insensitively.
# https://docs.github.com/en/repositories/configuring-branches-and-merges-in-your-repository/managing-protected-branches/about-protected-branches

"""Compare trusted gate workflow structures and classify stale gate runs."""

from __future__ import annotations

import re
import unicodedata

import yaml


PROTECTED_JOBS = ("pytest", "actor-turn-audit")
CARRIES = re.compile(r"GITHUB_(ENV|PATH|OUTPUT|STATE)", re.IGNORECASE)
RESERVED_STATUSES = (
    "contributing-rules",
    "no-new-blocking-waits",
    "architecture-review",
)
ALLOWED_JOB_KEYS = frozenset(
    {
        "continue-on-error",
        "container",
        "defaults",
        "env",
        "environment",
        "if",
        "name",
        "needs",
        "outputs",
        "permissions",
        "runs-on",
        "secrets",
        "services",
        "steps",
        "strategy",
        "timeout-minutes",
        "uses",
        "with",
    }
)
ALLOWED_STEP_KEYS = frozenset(
    {
        "continue-on-error",
        "env",
        "id",
        "if",
        "name",
        "run",
        "shell",
        "timeout-minutes",
        "uses",
        "with",
        "working-directory",
    }
)
PERMISSION_SCALARS = frozenset({"read", "none", "read-all"})
PERMISSION_MAP_VALUES = frozenset({"read", "write", "none"})
SAFE_ENV_NAME = re.compile(r"^[A-Z][A-Z0-9_]*$")
UNSAFE_ENV_NAMES = frozenset({"PATH", "IFS", "ENV", "SHELLOPTS"})
UNSAFE_ENV_PREFIXES = ("BASH", "LD_", "GITHUB_", "RUNNER_")
SAFE_ECHO = re.compile(r'^\s*echo "(?:[A-Za-z0-9 =_-]|\$\{[A-Z][A-Z0-9_]*\})*"\s*$')
SECRET_WORD = re.compile(r"\bsecrets\b", re.IGNORECASE)
AMBIGUOUS = re.compile("[\x00-\x08\x0b-\x1f\x7f-\x9f\u2028\u2029\ufeff]")


def _unambiguous(value: str, where: str) -> str:
    if AMBIGUOUS.search(value):
        raise ValueError(f"{where}: control or special line-break character")
    return value


def plain(node: yaml.Node, where: str = "workflow") -> object:
    if isinstance(node, yaml.MappingNode):
        out = {}
        for key, value in node.value:
            if not isinstance(key, yaml.ScalarNode) or key.value in out or key.value == "<<":
                raise ValueError(f"{where}: duplicate or unsupported key")
            out[_unambiguous(key.value, where)] = plain(value, f"{where}.{key.value}")
        return out
    if isinstance(node, yaml.SequenceNode):
        return [plain(item, f"{where}[]") for item in node.value]
    return (node.tag, _unambiguous(node.value, where))


def load(text: str) -> dict[str, object]:
    _unambiguous(text, "workflow")
    for token in yaml.scan(text, Loader=yaml.SafeLoader):
        if isinstance(token, (yaml.AnchorToken, yaml.AliasToken, yaml.TagToken)):
            raise ValueError("anchors, aliases and tags are not accepted")
    root = yaml.compose(text, Loader=yaml.SafeLoader)
    if root is None:
        raise ValueError("empty workflow")
    out = plain(root)
    if not isinstance(out, dict) or not isinstance(out.get("jobs"), dict):
        raise ValueError("no jobs mapping")
    return out


def text(node: object) -> str | None:
    return node[1] if isinstance(node, tuple) and len(node) == 2 else None


def writes(node: object) -> bool:
    if isinstance(node, tuple):
        return (text(node) or "").casefold() == "write-all"
    return isinstance(node, dict) and any((text(value) or "").casefold() == "write" for value in node.values())


def kept_in_order(old: list[object], new: list[object]) -> bool:
    rest = iter(new)
    return all(any(item == candidate for candidate in rest) for item in old)


def _normalise_name(value: str) -> str:
    value = unicodedata.normalize("NFKC", value).casefold().strip()
    return re.sub(r"\s+", " ", value)


def _is_pytest_name(value: str) -> bool:
    return bool(re.match(r"pytest(?:\b|$)", _normalise_name(value)))


def _job_names(name: str, job: object) -> set[str]:
    names = {_normalise_name(name)}
    if isinstance(job, dict):
        display = text(job.get("name"))
        if display is not None:
            names.add(_normalise_name(display))
    return names


def _name_is_reserved(value: str, reserved: set[str]) -> bool:
    return _normalise_name(value) in reserved or _is_pytest_name(value)


def _job_name_collision_reasons(old: dict[str, object], new: dict[str, object]) -> list[str]:
    reserved = {_normalise_name(status) for status in RESERVED_STATUSES}
    for name, job in old.items():
        reserved.update(_job_names(name, job))
    new_names = []
    reasons = []
    for name, job in new.items():
        if name in old:
            continue
        if not isinstance(job, dict):
            reasons.append(f"{name}: job name is not a mapping")
            continue
        values = _job_names(name, job)
        if any(_name_is_reserved(value, reserved) for value in values):
            reasons.append(f"{name}: job name may collide with a trusted job")
        new_names.append((name, values))
    for index, (left, left_names) in enumerate(new_names):
        for right, right_names in new_names[index + 1 :]:
            if left_names & right_names:
                reasons.append(f"{left}: job name collides with new job {right}")
    return reasons


def _contains_secrets(value: object) -> bool:
    return bool(SECRET_WORD.search(str(value)))


def _permission_is_malformed(value: object) -> bool:
    if isinstance(value, list):
        return True
    if isinstance(value, tuple):
        return (text(value) or "").casefold() not in PERMISSION_SCALARS | {"write", "write-all"}
    if isinstance(value, dict):
        return any(not isinstance(item, tuple) or (text(item) or "").casefold() not in PERMISSION_MAP_VALUES for item in value.values())
    return True


def _new_job_permission_is_allowed(value: object) -> bool:
    if isinstance(value, tuple):
        return (text(value) or "").casefold() in PERMISSION_SCALARS
    return isinstance(value, dict) and all(text(item) in ("read", "none") for item in value.values())


def _step_name(step: object) -> str | None:
    return text(step.get("name")) if isinstance(step, dict) else None


def _added_steps(old: list[object], new: list[object]) -> tuple[list[object], bool]:
    old_index = 0
    added = []
    for step in new:
        if old_index < len(old) and step == old[old_index]:
            old_index += 1
        else:
            added.append(step)
    return added, old_index == len(old)


def _run_lines(step: dict[str, object]) -> list[str]:
    run = text(step.get("run"))
    return [] if run is None else run.removesuffix("\n").split("\n")


def _comparable_run_lines(step: dict[str, object]) -> list[str]:
    return [line for line in _run_lines(step) if not SAFE_ECHO.fullmatch(line)]


def _safe_result_env_name(name: object) -> bool:
    if not isinstance(name, str) or not SAFE_ENV_NAME.fullmatch(name):
        return False
    return name not in UNSAFE_ENV_NAMES and not name.startswith(UNSAFE_ENV_PREFIXES)


def _unsupported_keys(value: dict[str, object], allowed: frozenset[str]) -> list[str]:
    return [key for key in value if key not in allowed]


def _new_step_reasons(job_name: str, old_steps: list[object], new_steps: list[object], added: list[object]) -> list[str]:
    reasons = []
    for step in added:
        if not isinstance(step, dict):
            reasons.append(f"{job_name}: malformed new step")
            continue
        for key in _unsupported_keys(step, ALLOWED_STEP_KEYS):
            reasons.append(f"{job_name}: unsupported step key {key}")
        step_name = _step_name(step)
        if step_name is not None and any(
            candidate is not step
            and _step_name(candidate) is not None
            and _normalise_name(_step_name(candidate)) == _normalise_name(step_name)
            for candidate in new_steps
        ):
            reasons.append(f"{job_name}: new step name collides with an existing step")
        if "continue-on-error" in step:
            reasons.append(f"{job_name}: failures are ignored")
        if any(key in step for key in ("shell", "working-directory", "id")):
            reasons.append(f"{job_name}: new step changes execution controls")
        if "uses" in step or CARRIES.search(str(step)):
            reasons.append(f"{job_name}: new step calls an action or can change later steps")
        if _contains_secrets(step):
            reasons.append(f"{job_name}: new step uses secrets")
    return reasons


def _job_shape_reasons(name: str, old: object, new: object) -> list[str]:
    if not isinstance(old, dict) or not isinstance(new, dict):
        return [f"{name}: job settings changed"]
    reasons = []
    old_steps, new_steps = old.get("steps"), new.get("steps")
    for value, label in ((old_steps, "old"), (new_steps, "new")):
        if value is None:
            reasons.append(f"{name}: steps missing")
        elif not isinstance(value, list):
            reasons.append(f"{name}: malformed {label} steps")
        elif any(not isinstance(step, dict) for step in value):
            reasons.append(f"{name}: malformed step")
    if not isinstance(old_steps, list) or not isinstance(new_steps, list):
        return reasons
    if {key: value for key, value in old.items() if key != "steps"} != {key: value for key, value in new.items() if key != "steps"}:
        reasons.append(f"{name}: job settings changed")
    added, kept = _added_steps(old_steps, new_steps)
    if not kept:
        reasons.append(f"{name}: existing step changed, removed or reordered")
    reasons.extend(_new_step_reasons(name, old_steps, new_steps, added))
    return reasons


def gate_job(old: object, new: object) -> list[str]:
    if not isinstance(old, dict) or not isinstance(new, dict):
        return ["gate: result job changed beyond adding needs"]

    def strip(job: dict[str, object]) -> dict[str, object]:
        return {key: value for key, value in job.items() if key not in ("needs", "steps")}

    old_needs, new_needs = old.get("needs"), new.get("needs")
    old_steps, new_steps = old.get("steps"), new.get("steps")
    if (
        not isinstance(old_needs, list)
        or not isinstance(new_needs, list)
        or not isinstance(old_steps, list)
        or not isinstance(new_steps, list)
        or any(not isinstance(step, dict) for step in old_steps + new_steps)
    ):
        return ["gate: result job changed beyond adding needs"]
    if strip(old) != strip(new) or not kept_in_order(old_needs, new_needs) or len(old_steps) != len(new_steps):
        return ["gate: result job changed beyond adding needs"]
    added = [text(node) for node in new_needs if node not in old_needs]
    if any(name is None for name in added):
        return ["gate: result job changed beyond adding needs"]
    reasons = []
    for before, after in zip(old_steps, new_steps, strict=True):
        env_b, env_a = before.get("env", {}), after.get("env", {})
        if not isinstance(env_b, dict) or not isinstance(env_a, dict):
            reasons.append("gate: result inputs changed")
            env_b, env_a = {}, {}
        extra = {key: value for key, value in env_a.items() if key not in env_b}
        allowed = {f"${{{{ needs.{name}.result }}}}" for name in added}
        if (
            any(env_a.get(key) != value for key, value in env_b.items())
            or any(not _safe_result_env_name(key) or text(value) not in allowed for key, value in extra.items())
            or len(extra) != len(added)
            or {text(value) for value in extra.values()} != allowed
        ):
            reasons.append("gate: result inputs changed")
        if {key: value for key, value in before.items() if key not in ("env", "run")} != {key: value for key, value in after.items() if key not in ("env", "run")}:
            reasons.append("gate: result step changed")
        expected = _comparable_run_lines(before)
        actual = _comparable_run_lines(after)
        expected_after = expected + [f'test "${{{key}}}" = success' for key in extra]
        if actual != expected_after:
            reasons.append("gate: a required result is not tested")
        if actual != expected_after and "gate: result step changed" not in reasons:
            reasons.append("gate: result step changed")
    return reasons


def _permission_reasons(name: str, job: dict[str, object], *, new_job: bool) -> list[str]:
    if "permissions" not in job:
        return []
    value = job["permissions"]
    if _permission_is_malformed(value):
        return [f"{name}: malformed permissions"]
    if new_job and not _new_job_permission_is_allowed(value):
        return [f"{name}: permissions value is not allowed"]
    return []


def compare(old_text: str, new_text: str) -> list[str]:
    try:
        old, new = load(old_text), load(new_text)
    except Exception as error:
        message = str(error).splitlines()[0] if str(error) else type(error).__name__
        return [f"cannot parse: {message}"]
    reasons = []
    if {key: value for key, value in old.items() if key != "jobs"} != {key: value for key, value in new.items() if key != "jobs"}:
        reasons.append("workflow-level settings changed")
    for workflow in (old, new):
        permissions = workflow.get("permissions")
        if permissions is not None and _permission_is_malformed(permissions):
            reasons.append("workflow: malformed permissions")
    before, after = old["jobs"], new["jobs"]
    if not isinstance(before, dict) or not isinstance(after, dict):
        return reasons + ["no jobs mapping"]
    for name, job in before.items():
        if isinstance(job, dict):
            reasons.extend(_permission_reasons(name, job, new_job=False))
    for name, job in after.items():
        if isinstance(job, dict):
            reasons.extend(_permission_reasons(name, job, new_job=name not in before))
    for name in before:
        if name not in after:
            reasons.append(f"{name}: job removed")
            continue
        old_job, new_job = before[name], after[name]
        if name in PROTECTED_JOBS:
            if old_job != new_job:
                reasons.append(f"{name}: protected job changed")
        elif name == "gate":
            reasons.extend(gate_job(old_job, new_job))
        else:
            reasons.extend(_job_shape_reasons(name, old_job, new_job))
    reasons.extend(_job_name_collision_reasons(before, after))
    for name, job in after.items():
        if not isinstance(job, dict):
            continue
        old_job = before.get(name)
        if job.get("permissions") != (old_job.get("permissions") if isinstance(old_job, dict) else None) and writes(job.get("permissions")):
            reasons.append(f"{name}: write permission added")
        if name not in before:
            for key in _unsupported_keys(job, ALLOWED_JOB_KEYS):
                reasons.append(f"{name}: unsupported job key {key}")
            if "steps" not in job:
                reasons.append(f"{name}: steps missing")
            elif not isinstance(job["steps"], list):
                reasons.append(f"{name}: malformed new steps")
            elif any(not isinstance(step, dict) for step in job["steps"]):
                reasons.append(f"{name}: malformed new step")
            else:
                if any("continue-on-error" in step for step in job["steps"]):
                    reasons.append(f"{name}: failures are ignored")
                for step in job["steps"]:
                    reasons.extend(f"{name}: unsupported step key {key}" for key in _unsupported_keys(step, ALLOWED_STEP_KEYS))
            if "continue-on-error" in job:
                reasons.append(f"{name}: failures are ignored")
            shown = text(job.get("name")) or name
            if "${{" in shown:
                reasons.append(f"{name}: job name may collide with a trusted job")
            if "uses" in job:
                reasons.append(f"{name}: calls another workflow")
            if "environment" in job or _contains_secrets(job):
                reasons.append(f"{name}: uses secrets or an environment")
        elif isinstance(old_job, dict) and _contains_secrets(job) and not _contains_secrets(old_job):
            reasons.append(f"{name}: secrets added")
    return reasons


def verdict(parent_text: str, merge_text: str, dev_text: str) -> tuple[str, list[str]]:
    """Classify the PR change and then compare the merge workflow with current dev."""
    reasons = compare(parent_text, merge_text)
    if reasons:
        return "owner", reasons
    reasons = compare(dev_text, merge_text)
    if reasons:
        return "rebase", reasons
    return "normal", []
