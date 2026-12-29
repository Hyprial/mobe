"""A single VM cannot stand in for both ends of a cross-device operation."""

from dataclasses import replace
import json
import hashlib

import pytest
import yaml

from scripts.ci.project_release import catalog, execute, report, paired
from tests.tooling.ci.project_release.devices.samples import receipts, with_adapters

REQUIRED = {"F06.05", "F26.04", "F27.02", "F30.06", "F30.08"}
SHA = "b" * 40
GOOD = {"status": "PASS", "checks": dict.fromkeys(catalog.DEFAULT_CHECKS, "PASS")}


def inputs():
    case = next(c for c in catalog.load("3181") if c.code == "F27.02")
    return replace(case, test="local.py", pair_test=None), {
        "suite": "3181",
        "installed": {"source": SHA, "sha256": "c" * 64, "file": "m.whl"},
        "sha": SHA,
        "batch": "a" * 64,
        "gate": 2,
        "controller": SHA,
        "catalog": "d" * 64,
        "run": "11",
        "attempt": "2",
        "track": "diagnostic",
    }


def test_local_success_alone_never_passes_pair():
    case, info = inputs()
    d = report.evaluate([case], {case.code: GOOD}, info, True)
    assert d["e2e"] == "BLOCKED"
    row = d["cases"][case.code]
    assert row["status"] == "BLOCKED" and row["single"] == "PASS"
    assert row["paired"]["status"] == "MISSING"


def test_cannot_drop_a_required_device_or_change_the_id(tmp_path):
    doc = json.loads(catalog.SOURCE.read_text())
    assert set(doc["paired"]) == REQUIRED
    for code in REQUIRED:
        new = dict(doc["paired"])
        new["F27.08"] = new.pop(code)
        source = tmp_path / "cases.json"
        source.write_text(json.dumps({**doc, "paired": new}))
        with pytest.raises(ValueError, match="paired"):
            catalog.load("all", source)


def test_pair_jobs_need_single_preparation_and_one_terminal_report():
    path = catalog.ROOT / ".github/workflows/project-release.yml"
    workflow = yaml.load(path.read_text(), Loader=yaml.BaseLoader)
    jobs = workflow["jobs"]
    assert jobs["devices"]["needs"] == "acceptance"
    assert "name" not in jobs["devices"]
    assert jobs["devices"]["strategy"]["matrix"]["role"] == ["A", "B"]
    assert jobs["devices"]["strategy"]["fail-fast"] == "false"
    assert set(jobs["aggregate"]["needs"]) == {
        "devices", "managed-macos", "managed-linux", "acceptance"
    }
    assert "always()" in jobs["aggregate"]["if"]
    assert "secrets." not in path.read_text()


def test_valid_double_receipt_counts_once():
    case, info = inputs()
    cases = with_adapters([case])
    result = report.evaluate(
        cases, {case.code: GOOD}, info, True, devices=receipts(cases, info)
    )
    row = result["cases"][case.code]
    assert row["paired"]["status"] == row["single"] == row["status"] == "PASS"
    assert result["e2e"] == "PASS" and result["verdict"] == "BLOCKED"
    assert "已接脚本 1 / 1" in report.markdown(result)
    assert "| F27.02 | 通过 | 通过 | 通过 | 通过 |" in report.markdown(result)


@pytest.mark.parametrize(
    "fault",
    [
        "no_peer",
        "same_side",
        "sha",
        "installed",
        "batch",
        "run",
        "attempt",
        "controller",
        "catalog",
        "old_session",
        "same_device",
        "other_account",
        "no_common_observation",
        "sequential",
        "negative_elapsed",
        "checks",
        "summary",
        "no_witness",
        "raw_id",
        "invalid_job",
    ],
)
def test_mixed_evidence_does_not_pass(fault):
    case, info = inputs()
    cases = with_adapters([case])
    device = receipts(cases, info)
    other = device["B"]
    item = other["cases"][case.code]
    if fault == "no_peer":
        del device["B"]
    elif fault == "same_side":
        device["B"] = device["A"]
    elif fault in other["identity"]:
        other["identity"][fault] = "different"
    elif fault == "old_session":
        item["session"] = "a" * 64
    elif fault == "same_device":
        item["witness"]["device"] = "2" * 64
    elif fault == "other_account":
        item["witness"]["account"] = "5" * 64
    elif fault == "no_common_observation":
        item["witness"]["observation"] = "6" * 64
    elif fault == "sequential":
        item.update(started=200, ended=300)
    elif fault == "negative_elapsed":
        item.update(started=700)
    elif fault == "checks":
        del item["checks"]["outcome"]
    elif fault == "summary":
        item["status"] = "FAIL"
    elif fault == "no_witness":
        del item["witness"]
    elif fault == "raw_id":
        item["witness"]["device"] = "raw-sensitive-id"
    elif fault == "invalid_job":
        other["cases"] = None
    else:
        pytest.fail(fault)
    data = report.evaluate(cases, {case.code: GOOD}, info, True, devices=device)
    assert data["e2e"] == data["cases"][case.code]["status"] == "BLOCKED"
    assert "raw-sensitive-id" not in json.dumps(data)


def test_failure_on_either_side_survives_incomplete_peer():
    case, info = inputs()
    cases = with_adapters([case])
    broken = {"status": "FAIL", "checks": {**GOOD["checks"], "recovery": "FAIL"}}
    device = receipts(cases, info)
    del device["A"]
    device["B"]["cases"][case.code].update(broken)
    row = report.evaluate(cases, {case.code: GOOD}, info, True, devices=device)[
        "cases"
    ][case.code]
    assert row["status"] == row["paired"]["status"] == "FAIL"
    assert row["single"] == "PASS"
    row = report.evaluate(cases, {case.code: broken}, info, True)["cases"][case.code]
    assert row["single"] == row["status"] == "FAIL"
    assert row["paired"]["status"] == "BLOCKED"


def test_unpaired_or_shared_adapter_cannot_be_reused(tmp_path, monkeypatch):
    original = catalog.registered
    root = tmp_path.resolve()
    monkeypatch.setattr(catalog, "registered", lambda p: original(p, root))
    path = root / "cases.json"
    doc = json.loads(catalog.SOURCE.read_text())
    for group in doc["groups"]:
        for section in group["sections"]:
            for row in section["cases"]:
                row["test"] = None
    doc["collaboration"]["test"] = None
    doc["paired"] = dict.fromkeys(REQUIRED)
    test = "contract/e2e/product/shared.py"
    (root / test).parent.mkdir(parents=True)
    (root / test).touch()
    doc["paired"]["F27.02"] = test
    path.write_text(json.dumps(doc))
    assert (
        next(c for c in catalog.load("3181", path) if c.code == "F27.02").pair_test
        == test
    )
    doc["paired"]["F26.04"] = test
    path.write_text(json.dumps(doc))
    with pytest.raises(ValueError, match="separate adapter"):
        catalog.load("3181", path)
    doc["paired"]["F26.04"] = None
    doc["collaboration"]["test"] = test
    path.write_text(json.dumps(doc))
    with pytest.raises(ValueError, match="overlaps"):
        catalog.load("all", path)


def test_only_sender_sees_random_marker_and_must_observe_it(tmp_path):
    case, info = inputs()
    a = paired.request(info, case.code, "A")
    b = paired.request(info, case.code, "B")
    assert set(b) == {"role", "session"}
    assert a["session"] == b["session"] and a["role"] == "A" and b["role"] == "B"
    assert a["marker"] != paired.request(info, case.code, "A")["marker"]
    expected = hashlib.sha256(
        (a["session"] + "\0observation\0" + a["marker"]).encode()
    ).hexdigest()
    response = {
        "role": "A",
        "session": a["session"],
        "account": "1" * 64,
        "device": "2" * 64,
        "observation": expected,
    }
    job = {
        "token": "local-only",
        "sha": SHA,
        "batch": "b" * 64,
        "cases": {case.code: list(case.checks)},
        "pair": a,
    }
    output = tmp_path / "result.json"

    def decode(proof):
        output.write_text(
            json.dumps(
                {
                    "token": job["token"],
                    "sha": SHA,
                    "batch": job["batch"],
                    "results": {case.code: GOOD["checks"]},
                    "pair": proof,
                }
            )
        )
        return execute.decode(output, job)[case.code]

    actual = decode(response)
    assert actual["status"] == "PASS" and actual["witness"]["observation"] == expected
    assert a["marker"] not in json.dumps(actual)
    for change in (
        {"observation": "f" * 64},
        {"role": "B"},
        {"session": "4" * 64},
        {"marker": a["marker"]},
        {"device": a["session"]},
    ):
        with pytest.raises(ValueError):
            decode({**response, **change})


@pytest.mark.parametrize(
    "reason",
    [
        "account",
        "relay",
        "sender",
        "device",
        "phone",
        "groups",
        "not-observed",
        "raw-sensitive",
    ],
)
def test_blocked_only_keeps_allowlisted_reason(tmp_path, reason):
    case, info = inputs()
    pair = {"role": "B", "session": paired.session(info, case.code)}
    job = {
        "token": "local-only",
        "sha": SHA,
        "batch": "b" * 64,
        "cases": {case.code: list(case.checks)},
        "pair": pair,
    }
    output = tmp_path / "result.json"
    output.write_text(
        json.dumps(
            {
                "token": job["token"],
                "sha": SHA,
                "batch": job["batch"],
                "results": {case.code: dict.fromkeys(case.checks, "BLOCKED")},
                "pair": {**pair, "blocked": reason},
            }
        )
    )
    row = execute.decode(output, job)[case.code]
    assert row["status"] == "BLOCKED"
    if reason == "raw-sensitive":
        assert reason not in json.dumps(row)
    else:
        assert row["reason"] == reason


@pytest.mark.parametrize("code", ["F30.06", "F30.08"])
@pytest.mark.parametrize(
    "fault", ["none", "other_phone", "no_phone", "desktop_as_phone"]
)
def test_desktops_do_not_replace_the_paired_iphone(code, fault):
    case = next(c for c in catalog.load("3182") if c.code == code)
    cases = with_adapters([replace(case, test="ios.py")])
    _, info = inputs()
    info["suite"] = "3182"
    proof = receipts(cases, info)
    for role in paired.ROLES:
        witness = proof[role]["cases"][code]["witness"]
        witness["phone"] = "5" * 64
    if fault == "other_phone":
        witness["phone"] = "6" * 64
    elif fault == "no_phone":
        del witness["phone"]
    elif fault == "desktop_as_phone":
        for role in paired.ROLES:
            proof[role]["cases"][code]["witness"]["phone"] = "2" * 64
    assert paired.request(info, code, "B")["requirePhone"] is True
    result = report.evaluate(cases, {code: GOOD}, info, True, devices=proof)
    assert result["cases"][code]["status"] == ("PASS" if fault == "none" else "BLOCKED")


def test_a_registered_local_adapter_does_not_hide_missing_pair_coverage():
    case, info = inputs()
    data = report.evaluate([case], {case.code: GOOD}, info, True)
    assert "已接脚本 0 / 1" in report.markdown(data)
    assert "双机脚本 0 / 1" in report.markdown(data)
    assert data["devices"] == {"A": "NOT_RUN", "B": "NOT_RUN"}


def test_preflight_is_reported_separately_without_calling_it_a_product_pass():
    case, info = inputs()
    devices = receipts([], info)
    data = report.evaluate([case], {case.code: GOOD}, info, True, devices=devices)
    assert data["devices"] == {"A": "PASS", "B": "PASS"}
    assert data["cases"][case.code]["paired"]["status"] == "MISSING"
    assert data["e2e"] == "BLOCKED"
    del devices["B"]
    data = report.evaluate([case], {case.code: GOOD}, info, True, devices=devices)
    assert data["devices"] == {"A": "PASS", "B": "BLOCKED"}


def test_reason_is_visible_and_deferred_ids_never_become_paired():
    case, info = inputs()
    cases = with_adapters([case])
    devices = receipts(cases, info)
    devices["B"]["cases"][case.code].update(
        status="BLOCKED", reason="relay", checks=dict.fromkeys(case.checks, "BLOCKED")
    )
    data = report.evaluate(cases, {case.code: GOOD}, info, True, devices=devices)
    assert "缺可互达的隔离中继" in report.markdown(data)
    assert set(catalog.PAIRED).isdisjoint(
        c.code for c in catalog.load("all") if c.scope == "deferred"
    )


def test_real_adapter_receives_one_private_role_without_secrets(tmp_path, monkeypatch):
    import sys
    from tests.tooling.ci.project_release.devices.samples import provisioned

    case, info = inputs()
    path = tmp_path / "actor.py"
    path.write_text(r"""import hashlib,json,os,pathlib
request=json.loads(os.environ["MOBE_PRODUCT_REQUEST"])
pair=request.pop("pair")
checks=request.pop("cases")
assert os.environ["MOBE_NETWORK_ISOLATED"]=="1"
assert os.environ["MOBE_SERVICE_AUTOINSTALL"]==os.environ["MOBE_DAEMON_AUTOSTART"]=="0"
assert not {"GH_TOKEN","GITHUB_TOKEN","ACTIONS_RUNTIME_TOKEN","MOBE_STAGING_ACCOUNTS_JSON"} & os.environ.keys()
assert pathlib.Path(os.environ["HOME"]).resolve()!=pathlib.Path.cwd().resolve()
assert (pathlib.Path(os.environ["MOBE_PRODUCT_DEVICE_ROOT"])/"member/state/daemon.sock").is_socket()
if pair["role"]=="A":
    marker=pair.pop("marker")
    pair.update(account="1"*64,device="2"*64,
                observation=hashlib.sha256((pair["session"]+"\0observation\0"+marker).encode()).hexdigest())
    status="PASS"
else:
    assert "marker" not in pair
    pair["blocked"]="relay"
    status="BLOCKED"
out=dict(request,pair=pair,results={code:dict.fromkeys(keys,status) for code,keys in checks.items()})
pathlib.Path(os.environ["MOBE_PRODUCT_RESULTS"]).write_text(json.dumps(out))
""")
    for key in (
        "GH_TOKEN",
        "GITHUB_TOKEN",
        "ACTIONS_RUNTIME_TOKEN",
        "MOBE_STAGING_ACCOUNTS_JSON",
    ):
        monkeypatch.setenv(key, "never-propagate")
    monkeypatch.setattr(execute, "ROOT", tmp_path)
    monkeypatch.setattr(execute, "python_executable", lambda: sys.executable)
    for side in paired.ROLES:
        req = paired.request(info, case.code, side)
        with provisioned(tmp_path, req):
            results = execute.run_file(
                path.name, [case], SHA, info["batch"], tmp_path, pair=req
            )
        row = results[case.code]
        if side == "A":
            assert row["status"] == "PASS" and req["marker"] not in json.dumps(row)
        else:
            assert row["status"] == "BLOCKED" and row["reason"] == "relay"
