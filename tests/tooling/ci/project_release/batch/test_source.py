"""Source and package selection must fail closed across workflow attempts."""

from io import BytesIO
import json

import pytest

from scripts.ci.project_release import source

TARGET = "c" * 40
CONTROL = "a" * 40
OLD = "e" * 40


def success(**updates):
    repo = {"full_name": source.REPO}
    return {
        **{
            "id": 7,
            "run_attempt": 2,
            "status": "completed",
            "conclusion": "success",
            "event": "push",
            "head_branch": "dev",
            "path": ".github/workflows/gate.yml",
            "head_sha": TARGET,
            "head_repository": repo,
            "repository": repo,
        },
        **updates,
    }


def checkout(monkeypatch, runs):
    commands = []

    def git(*args):
        commands.append(args)
        return {
            "rev-parse": CONTROL,
            "rev-list": f"{CONTROL}\n{TARGET}\n{OLD}",
            "merge-base": "",
            "show": "0.5.7",
        }[args[0]]

    monkeypatch.setattr(source, "git", git)
    monkeypatch.setattr(source, "api", lambda url: {"workflow_runs": runs})
    return commands


def test_latest_green_is_selected_in_history_order_not_rerun_order(monkeypatch):
    checkout(
        monkeypatch,
        [
            success(head_sha=OLD),
            success(),
            success(head_sha=CONTROL, event="pull_request"),
        ],
    )
    pick = source.select_target(CONTROL, "")
    assert pick == {
        "sha": TARGET,
        "controller": CONTROL,
        "version": "0.5.7",
        "gate": 7,
        "gate_attempt": 2,
    }


@pytest.mark.parametrize(
    "update",
    [
        {"head_sha": OLD},
        {"conclusion": "cancelled"},
        {"status": "in_progress"},
        {"event": "pull_request"},
        {"path": "gate.yml"},
        {"head_branch": "main"},
        {"head_repository": {"full_name": "external/fork"}},
    ],
)
def test_wrong_gate_cannot_be_substituted(monkeypatch, update):
    commands = checkout(monkeypatch, [success(**update)])
    with pytest.raises(ValueError, match="no successful"):
        source.select_target(CONTROL, TARGET)
    assert ("merge-base", "--is-ancestor", TARGET, CONTROL) in commands


@pytest.mark.parametrize(
    "raw", ["dev", "HEAD", "abc1234", "0" * 39, "f" * 40 + "\n", "--all"]
)
def test_reject_symbolic_and_short_refs(raw):
    with pytest.raises(ValueError):
        source.select_target(CONTROL, raw)


def test_target_must_be_in_workflow_history(monkeypatch):
    cmd = checkout(monkeypatch, [success()])
    helper = source.git

    def unrelated(*args):
        if args[0] == "merge-base":
            raise ValueError("not ancestor")
        return helper(*args)

    monkeypatch.setattr(source, "git", unrelated)
    with pytest.raises(ValueError, match="not ancestor"):
        source.select_target(CONTROL, TARGET)
    assert cmd == [("rev-parse", "HEAD")]


@pytest.mark.parametrize(
    "body",
    [
        "{}",
        "[]",
        "null",
        "https://example.org/manifest",
        '{"track":"stable","ios":"11/2"}',
        '{"wheels":"1/1","track":"stable","clients":"2/3","ios":"4/1","ios":"4/1"}',
        '{"track":"stable","wheels":"1/1","clients":"2/3","ios":"../../9"}',
        '{"track":"stable","wheels":"1/1","clients":"2/3","ios":"4/1","skip":true}',
    ],
)
def test_build_binding_is_data_not_a_url_or_command(body):
    with pytest.raises(ValueError):
        source.parse_manifest(body)


def test_exact_stage_not_dispatch_commit(monkeypatch):
    refs = {
        "track": "stable",
        "wheels": "7/2",
        "clients": "8/1",
        "ios": "9/1",
        "android": "10/1",
    }
    assert source.parse_manifest(json.dumps(refs)) == refs
    assert source.parse_manifest("") == {}
    checkout(monkeypatch, [])
    stage = success(
        path=".github/workflows/wheel-release.yml",
        event="workflow_dispatch",
        head_sha=CONTROL,
        display_title=f"wheel-release stable {TARGET} dry_run=true",
    )
    monkeypatch.setattr(source, "api", lambda path: stage)
    assert source.attempt("wheels", "7/2", TARGET, "stable") == stage
    with pytest.raises(ValueError):
        source.attempt("wheels", "7/1", TARGET, "stable")
    with pytest.raises(ValueError):
        source.attempt("wheels", "7/2", CONTROL, "stable")


def test_testflight_uses_admitted_target_not_workflow_head(monkeypatch):
    jobs = [
        {"id": n, "conclusion": "success", "name": key}
        for n, key in enumerate(["admit", "upload"], 1)
    ]
    monkeypatch.setattr(source, "api", lambda _: {"jobs": jobs})
    log = f"2026-12-21T07:01:02Z   TARGET: {TARGET}\n2026-12-21T07:01:02Z   TRACK: stable\n".encode()
    monkeypatch.setattr(
        source,
        "request",
        lambda url: BytesIO(log if url == "actions/jobs/1/logs" else b""),
    )
    run = success(run_number=31, head_sha=CONTROL)
    assert source.ios_build(run, TARGET, "stable") == "31.2"
    with pytest.raises(ValueError):
        source.ios_build(run, CONTROL, "stable")
    with pytest.raises(ValueError):
        source.ios_build(run, TARGET, "internal")
    jobs[1]["conclusion"] = "skipped"
    with pytest.raises(ValueError):
        source.ios_build(run, TARGET, "stable")


def test_daily_never_tests_a_stale_rolling_batch(monkeypatch):
    seen = []

    def get(url, timeout):
        seen.append(url)
        return BytesIO(json.dumps({"commit": OLD}).encode())

    monkeypatch.setattr(source, "urlopen", get)
    assert source.daily_manifest(TARGET, "0.5.7") == {}
    assert seen == ["https://dl.hyprial.com/release/internal.json"]


def test_download_verifies_outer_digest_and_expiry(monkeypatch, tmp_path):
    blob = {
        "id": 92,
        "workflow_run": {"id": 7},
        "name": "bundle",
        "expired": False,
        "digest": "sha256:" + "0" * 64,
        "size_in_bytes": 5,
    }
    monkeypatch.setattr(source, "api", lambda _: {"artifacts": [blob]})
    monkeypatch.setattr(source, "request", lambda _: BytesIO(b"bytes"))
    assert source.artifact(success(), "bundle") == blob
    with pytest.raises(ValueError, match="digest"):
        source.download(blob, tmp_path / "input.zip")
    blob["expired"] = True
    with pytest.raises(ValueError, match="expired"):
        source.artifact(success(), "bundle")
