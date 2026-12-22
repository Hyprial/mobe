"""Prototype for #1737: which part of gate.yml a change touches, and the verdict of today's and the proposed rule.

compare(base, head) returns the reasons that still need the owner; an empty list means the normal path.
Comments never count: the comparison is on parsed YAML nodes. Anything the parser cannot vouch for fails.
"""

import re
import yaml

PROTECTED_JOBS = ("pytest", "actor-turn-audit")
CARRIES = re.compile(r"GITHUB_(ENV|PATH|OUTPUT|STATE)")
RESERVED = re.compile(r"^(static|gate|actor-turn-audit|pytest\b.*)$")


def plain(node, where="workflow"):
    if isinstance(node, yaml.MappingNode):
        out = {}
        for key, value in node.value:
            if (
                not isinstance(key, yaml.ScalarNode)
                or key.value in out
                or key.value == "<<"
            ):
                raise ValueError(f"{where}: duplicate or unsupported key")
            out[key.value] = plain(value, f"{where}.{key.value}")
        return out
    if isinstance(node, yaml.SequenceNode):
        return [plain(item, f"{where}[]") for item in node.value]
    return (node.tag, node.value)


def load(text):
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


def text(node):
    return node[1] if isinstance(node, tuple) else None


def writes(node):
    if isinstance(node, tuple):
        return node[1] == "write-all"
    return isinstance(node, dict) and any(
        text(value) == "write" for value in node.values()
    )


def kept_in_order(old, new):
    rest = iter(new)
    return all(any(item == candidate for candidate in rest) for item in old)


def gate_job(old, new):
    reasons = []

    def strip(job):
        return {k: v for k, v in job.items() if k not in ("needs", "steps")}

    if (
        strip(old) != strip(new)
        or not kept_in_order(old["needs"], new["needs"])
        or len(old["steps"]) != len(new["steps"])
    ):
        return ["gate: result job changed beyond adding needs"]
    added = [text(n) for n in new["needs"] if n not in old["needs"]]
    for before, after in zip(old["steps"], new["steps"]):
        env_b, env_a = before.get("env", {}), after.get("env", {})
        extra = {k: v for k, v in env_a.items() if k not in env_b}
        allowed = {f"${{{{ needs.{name}.result }}}}" for name in added}
        if (
            any(env_a.get(k) != v for k, v in env_b.items())
            or any(text(v) not in allowed for v in extra.values())
            or len(extra) != len(added)
        ):
            reasons.append("gate: result inputs changed")
        if {k: v for k, v in before.items() if k not in ("env", "run")} != {
            k: v for k, v in after.items() if k not in ("env", "run")
        }:
            reasons.append("gate: result step changed")

        def tests(step):
            return [
                line.strip()
                for line in (text(step.get("run")) or "").splitlines()
                if not line.strip().startswith("echo ")
            ]

        if tests(after) != tests(before) + [
            f'test "${{{key}}}" = success' for key in extra
        ]:
            reasons.append("gate: a required result is not tested")
    return reasons


def compare(old_text, new_text):
    try:
        old, new = load(old_text), load(new_text)
    except (yaml.YAMLError, ValueError) as error:
        return [f"cannot parse: {str(error).splitlines()[0]}"]
    reasons = []
    if {k: v for k, v in old.items() if k != "jobs"} != {
        k: v for k, v in new.items() if k != "jobs"
    }:
        reasons.append("workflow-level settings changed")
    before, after = old["jobs"], new["jobs"]
    for name in before:
        if name not in after:
            reasons.append(f"{name}: job removed")
        elif name in PROTECTED_JOBS:
            if before[name] != after[name]:
                reasons.append(f"{name}: protected job changed")
        elif name == "gate":
            reasons.extend(gate_job(before[name], after[name]))
        else:

            def rest(job):
                return {k: v for k, v in job.items() if k != "steps"}

            if rest(before[name]) != rest(after[name]):
                reasons.append(f"{name}: job settings changed")
            if not kept_in_order(
                before[name].get("steps", []), after[name].get("steps", [])
            ):
                reasons.append(f"{name}: existing step changed, removed or reordered")
            added = [
                step
                for step in after[name].get("steps", [])
                if step not in before[name].get("steps", [])
            ]
            if any("uses" in step or CARRIES.search(str(step)) for step in added):
                reasons.append(
                    f"{name}: new step calls an action or can change later steps"
                )
    for name, job in after.items():
        if job.get("permissions") != before.get(name, {}).get("permissions") and writes(
            job.get("permissions")
        ):
            reasons.append(f"{name}: write permission added")
        if name not in before:
            shown = text(job.get("name")) or name
            if "${{" in shown or RESERVED.match(shown):
                reasons.append(f"{name}: job name may collide with a trusted job")
            if "uses" in job:
                reasons.append(f"{name}: calls another workflow")
            if "secrets." in str(job) or "secrets[" in str(job) or "environment" in job:
                reasons.append(f"{name}: uses secrets or an environment")
        elif "secrets" in str(job) and "secrets" not in str(before[name]):
            reasons.append(f"{name}: secrets added")
    return reasons


def verdict(parent_text, merge_text, dev_text):
    """The full rule: what this PR changed, then whether its gate ran with everything dev has now."""
    if reasons := compare(parent_text, merge_text):
        return "owner", reasons
    if reasons := compare(dev_text, merge_text):
        return "rebase", reasons
    return "normal", []
