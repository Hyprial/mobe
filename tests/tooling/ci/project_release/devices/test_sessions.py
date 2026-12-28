"""A three-user setup check is separate from the real team journey."""

from copy import deepcopy

import pytest

from scripts.ci.project_release import catalog, report, sessions


def evidence():
    return {
        "scenario": "E2E-033-invitation",
        "result": "PASS",
        "steps": [
            {"step": "login", "status": "PASS", "distinctUsersAndDevices": True},
            {
                "step": "01-org-and-device-keys",
                "status": "PASS",
                "joinStepCounts": {"b": 4, "c": 4},
                "directoryMatchesCommittedDevices": dict.fromkeys("abc", True),
                "committedRoleSubjects": dict.fromkeys("abc", True),
            },
        ],
        "teardown": {
            "unconfirmedDaemonRoles": [],
            "labrelayReady": True,
            "labrelayExitCode": 0,
            "shutdownUnconfirmed": False,
            "rootRetained": False,
        },
    }


def test_three_homes_alone_cannot_clear_team():
    info = {"suite": "all", "local_sessions": "PASS"}
    data = report.evaluate(catalog.load("all"), {}, info, True)
    assert data["cases"]["team"]["status"] != "PASS"
    assert data["verdict"] == "BLOCKED"
    assert "本机三个独立测试会话 · 通过" in report.markdown(data)


@pytest.mark.parametrize(
    "fault",
    ["same_user", "no_join", "missing", "unconfirmed", "other", "one_side", "extra"],
)
def test_requires_all_members_login_replication_and_clean_teardown(fault):
    raw = evidence()
    assert sessions.complete(raw)
    if fault == "same_user":
        raw["steps"][0]["distinctUsersAndDevices"] = False
    elif fault == "no_join":
        del raw["steps"][1]["joinStepCounts"]["c"]
    elif fault == "missing":
        raw["steps"].pop()
    elif fault == "unconfirmed":
        raw["teardown"]["rootRetained"] = True
    elif fault == "other":
        raw["scenario"] = "other"
    elif fault == "one_side":
        raw["steps"][1]["directoryMatchesCommittedDevices"]["b"] = False
    else:
        raw["steps"].append(deepcopy(raw["steps"][0]))
    assert not sessions.complete(raw)


def test_missing_prerequisites_do_not_borrow_an_ambient_account(tmp_path, monkeypatch):
    monkeypatch.setenv("MOBE_STAGING_ACCOUNTS_JSON", "must-not-propagate")
    monkeypatch.setenv("GH_TOKEN", "unavailable")
    monkeypatch.setattr(sessions, "ROOT", tmp_path)
    assert sessions.probe(tmp_path) == "BLOCKED"
    assert not (tmp_path / "home").exists()


def test_probe_uses_only_the_disposable_issuer_and_erases_its_raw_state(
    tmp_path, monkeypatch
):
    import json
    from pathlib import Path
    from subprocess import CompletedProcess

    monkeypatch.setattr(sessions, "ROOT", tmp_path)
    monkeypatch.setenv("GH_TOKEN", "unused")
    monkeypatch.setenv("MOBE_STAGING_ACCOUNTS_JSON", "unused")
    monkeypatch.setenv("MOBE_HOME", "unused")
    binary = tmp_path / ".venv/bin"
    binary.mkdir(parents=True)
    for name in ("mobe", "python"):
        (binary / name).touch()
    tools = tmp_path / "test-tools"
    tools.mkdir()
    lab = tools / sessions.RELAY
    lab.touch(mode=0o700)
    homes = []

    def run(args, *, env, **kwargs):
        assert args[:2] == [str(binary / "python"), "-I"]
        assert not (
            {"MOBE_STAGING_ACCOUNTS_JSON", "GH_TOKEN", "MOBE_HOME"} & env.keys()
        )
        assert env["MOBE_NETWORK_ISOLATED"] == env["MOBE_E2E_SIGNIN_STAND_IN"] == "1"
        assert env["MOBE_TAILCAT_LABRELAY"] == str(lab)
        homes.append(Path(env["HOME"]))
        evidence_dir = Path(env["MOBE_E2E_ARTIFACTS"]) / "trial"
        assert evidence_dir.is_relative_to(homes[-1])
        evidence_dir.mkdir(parents=True)
        (evidence_dir / "e2e-033-evidence.json").write_text(json.dumps(evidence()))
        return CompletedProcess(args, 0)

    monkeypatch.setattr(sessions.subprocess, "run", run)
    assert sessions.probe(tmp_path) == "PASS"
    assert len(homes) == 1 and not homes[0].exists()
