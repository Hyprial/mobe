"""Bind two independent jobs to one operation, one account and two device identities.

A worker never gets the other worker's receipt. Each records a fresh, salted
digest of an operation marker it actually observed through the product. A
correlation key from the runner is not itself a product observation. Only
validated fields go to the report. A failed local assertion always survives.
"""

from __future__ import annotations

import hashlib
import json
import re
import secrets

from . import managed, packages
from .catalog import Case, PAIRED

ROLES = ("A", "B")
WITH_PHONE = {"F30.06", "F30.08"}
MARKS = ("account", "device", "observation")
HEX = re.compile("[0-9a-f]{64}")
BLOCKED = {
    "account": "缺同一测试账号",
    "personal-space": "未确认同一账号的两台设备共用个人空间",
    "device": "缺已获准的独立设备",
    "cleanup": "测试后台退出未确认，已停止后续准备",
    "sender": "缺独立发信人",
    "groups": "缺指定测试群",
    "relay": "缺可互达的隔离中继",
    "phone": "缺已配对的 iPhone 真机",
    "not-observed": "未从产品取得同一操作",
    "timeout": "双机脚本超时",
    "skipped or not run": "双机脚本跳过",
    "invalid or missing evidence": "回执不完整",
}


def session(info: dict, code: str) -> str:
    binding = [
        info[k]
        for k in ("run", "attempt", "controller", "sha", "batch", "catalog", "suite")
    ]
    return hashlib.sha256(json.dumps([*binding, code]).encode()).hexdigest()


def request(info: dict, code: str, role: str) -> dict:
    """A must deliver a fresh marker via the product. B never receives it here."""
    job = {"role": role, "session": session(info, code)}
    if role == "A":
        job["marker"] = "mobe-pair-" + secrets.token_hex(16)
    if code in WITH_PHONE:
        job["requirePhone"] = True
    return job


def reason(data: object, request: dict) -> str | None:
    if isinstance(data, dict) and set(data) == {"role", "session", "blocked"}:
        if all(data[k] == request[k] for k in ("role", "session")):
            code = data["blocked"]
            if isinstance(code, str) and code in BLOCKED:
                return code
    return None


def validated_witness(data: object, request: dict) -> dict | None:
    marks = (*MARKS, "phone") if request.get("requirePhone") else MARKS
    if not isinstance(data, dict) or set(data) != {"role", "session", *marks}:
        return None
    if any(data[k] != request[k] for k in ("role", "session")):
        return None
    if any(not isinstance(data[k], str) or not HEX.fullmatch(data[k]) for k in marks):
        return None
    if len({data[k] for k in marks} | {request["session"]}) != len(marks) + 1:
        return None
    if "marker" in request:
        expected = f"{request['session']}\0observation\0{request['marker']}"
        if data["observation"] != hashlib.sha256(expected.encode()).hexdigest():
            return None
    return {k: data[k] for k in marks}


def binding(info: dict, role: str, target: str | None = None) -> dict:
    if info.get("managed"):
        if not target or not target.startswith(managed.SYSTEM[role] + "/"):
            raise ValueError("wrong device platform for role")
        installed = packages.native_wheel(info, target)
    else:
        installed = info["installed"]
        target = "macos-15"
    return {
        "role": role,
        "run": info["run"],
        "attempt": info["attempt"],
        "controller": info["controller"],
        "sha": info["sha"],
        "batch": info["batch"],
        "catalog": info["catalog"],
        "installed": installed,
        "platform": target,
    }


def verified(info: dict, role: str, job: object) -> bool:
    if not isinstance(job, dict) or not isinstance(job.get("identity"), dict):
        return False
    identity = job["identity"]
    target = identity.get("platform")
    if not isinstance(target, str):
        return False
    try:
        return identity == binding(info, role, target)
    except (KeyError, TypeError, ValueError):
        return False


def receipt(case: Case, info: dict, evidence: dict, role: str) -> dict:
    job = evidence.get(role)
    if not verified(info, role, job):
        return {"status": "BLOCKED", "reason": "未收到同批主机回执"}
    items = job.get("cases")
    if not isinstance(items, dict) or not set(items) <= PAIRED:
        return {"status": "BLOCKED", "reason": "双机回执格式错误"}
    item = items.get(case.code)
    key = session(info, case.code)
    if not isinstance(item, dict) or item.get("session") != key:
        return {"status": "BLOCKED", "reason": "缺本次操作回执"}
    message = item.get("reason")
    if (
        item.get("status") == "BLOCKED"
        and isinstance(message, str)
        and message in BLOCKED
    ):
        return {"status": "BLOCKED", "reason": BLOCKED[message]}
    checks = item.get("checks")
    if (
        not isinstance(checks, dict)
        or set(checks) != set(case.checks)
        or any(v not in ("PASS", "BLOCKED", "FAIL") for v in checks.values())
    ):
        return {"status": "BLOCKED", "reason": "断言不全"}
    status = next(s for s in ("FAIL", "BLOCKED", "PASS") if s in checks.values())
    if item.get("status") != status:
        return {"status": "BLOCKED", "reason": "断言与结论不符"}
    result = {"status": status, "checks": checks}
    if status != "PASS":
        return result
    if info.get("managed") and case.code in WITH_PHONE:
        return {"status": "BLOCKED", "reason": BLOCKED["phone"]}
    start, end = item.get("started"), item.get("ended")
    if type(start) is not int or type(end) is not int or not 0 < start < end:
        return {"status": "BLOCKED", "reason": "操作时段无效"}
    proof = item.get("witness")
    if not isinstance(proof, dict) or set(proof).intersection({"role", "session"}):
        return {"status": "BLOCKED", "reason": "缺操作证据"}
    witness = validated_witness(
        {**proof, "session": key, "role": role},
        {"session": key, "role": role, "requirePhone": case.code in WITH_PHONE},
    )
    if not witness:
        return {"status": "BLOCKED", "reason": "操作证据无效"}
    return {**result, "witness": witness, "started": start, "ended": end}


def installations(info: dict, devices: dict | None) -> dict:
    if devices is None:
        return dict.fromkeys(ROLES, "NOT_RUN")
    result = {}
    for side in ROLES:
        job = devices.get(side)
        result[side] = "PASS" if verified(info, side, job) else "BLOCKED"
    return result


def evaluate(case: Case, info: dict, evidence: dict) -> dict:
    if not case.pair_test:
        return {"status": "MISSING", "reason": "未登记双机脚本"}
    if not evidence:
        return {
            "adapter": case.pair_test,
            "status": "BLOCKED",
            "reason": "未取得本批双机结果",
        }
    sides = {r: receipt(case, info, evidence, r) for r in ROLES}
    row = {"adapter": case.pair_test, "roles": sides, "status": "BLOCKED"}
    if any(r["status"] == "FAIL" for r in sides.values()):
        return {**row, "status": "FAIL", "reason": "双机操作失败"}
    if any(r["status"] != "PASS" for r in sides.values()):
        details = "、".join(
            f"{side} {r['reason']}" for side, r in sides.items() if "reason" in r
        )
        return {**row, "reason": details or "双端证据不完整或受阻"}
    a, b = sides.values()
    left, right = a["witness"], b["witness"]
    if left["device"] == right["device"] or left["account"] != right["account"]:
        return {**row, "reason": "需同一账号和两台不同设备"}
    if left["observation"] != right["observation"]:
        return {**row, "reason": "两端观测未对应同一操作"}
    if case.code in WITH_PHONE and left["phone"] != right["phone"]:
        return {**row, "reason": "两端未核对同一台 iPhone"}
    if max(a["started"], b["started"]) >= min(a["ended"], b["ended"]):
        return {**row, "reason": "两端操作时段未重叠"}
    return {**row, "status": "PASS"}


def combine(case: Case, row: dict, info: dict, evidence: dict) -> None:
    if case.code not in PAIRED:
        return
    result = evaluate(case, info, evidence)
    row.update(single=row["status"], paired=result)
    if result["status"] == "FAIL":
        row["status"] = "FAIL"
    elif row["single"] == "PASS" and result["status"] != "PASS":
        row["status"] = "BLOCKED"
    if row["status"] != row["single"]:
        row["reason"] = result["reason"]
