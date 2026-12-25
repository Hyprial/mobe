"""Verify offline membership commands against real CLI and daemon processes."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
import hashlib
from itertools import count
import json
import os
from pathlib import Path
import select
import signal
import sqlite3
import stat
import subprocess
import sys
from threading import Event
import time
from uuid import uuid4

import pytest

from mobe.core.domain.cells.kinds.user.device import DeviceRecord, write_device_record
from mobe.identity import address_path
from tests.daemon.forwarding.membership.hardening.support import LOCAL_DEVICE, OWNER, LegacyHome, legacy_row
from tests.integration.cli import isolated_daemon as daemon
from tests.support.process_table import wait_until
from tests.support.tailnet_membership import key


_LATE_MAINTENANCE = """\
from mobe.core.app.application.messaging.maintenance import _MaintenanceMixin
from mobe.cli import main
schedule = _MaintenanceMixin._schedule_maintenance

def defer_background_writes(self, generation, *, delay):
    schedule(self, generation, delay=max(delay, 600.0))

_MaintenanceMixin._schedule_maintenance = defer_background_writes
main()
"""


def start_quiet_daemon(root, env):
    env = {**env, "MOBE_DAEMON_KEEPALIVE_DURATION": "600"}
    return daemon.start_daemon(root, env, cli_entrypoint=("-c", _LATE_MAINTENANCE))


@contextmanager
def paused(process):
    """Stop every thread of *process*; the parent is told only once all of them have stopped.

    Windows has no such signal, so a write by the daemon itself can still show up there.
    """
    if os.name != "posix":
        yield
        return
    process.send_signal(signal.SIGSTOP)
    try:
        report = []

        def stopped():
            report[:] = os.waitpid(process.pid, os.WUNTRACED | os.WNOHANG)
            return report[0] == process.pid

        assert wait_until(stopped, 10.0) and os.WIFSTOPPED(report[1]), f"the daemon was not paused: {report}"
        yield
    finally:
        process.send_signal(signal.SIGCONT)


@contextmanager
def snapshot_scope(env, process, *, live):
    """Pause a live daemon, so that only the command under test can write; it keeps its lock and its open files.

    A command that asks the daemon gets no answer until its own time limit.
    """
    if not live:
        yield
        return
    database = Path(env["HARNESS_STATE_DIR"]) / "pac-graph.sqlite3"
    with closing(sqlite3.connect(f"{database.as_uri()}?mode=ro", uri=True)) as pac:
        pac.execute("PRAGMA user_version").fetchone()
        with paused(process):
            yield


def snapshot(env, *, live=False):
    """Every file; a live daemon opens and closes its lifecycle database by itself, with these two files."""
    transient = {f"lifecycle-operations.sqlite3-{part}" for part in ("wal", "shm")} if live else set()
    result = {}
    roots = {Path(env[name]) for name in ("MOBE_HOME", "HARNESS_STATE_DIR", "HOME", "XDG_RUNTIME_DIR")}
    roots.update(Path(env[name]).parent for name in ("XDG_CONFIG_HOME", "XDG_CACHE_HOME"))
    for root in roots:
        for path in (root, *sorted(root.rglob("*"))):
            if path.name in transient:
                continue
            try:
                mode = path.lstat().st_mode
            except FileNotFoundError:
                continue
            value = None
            if stat.S_ISREG(mode):
                value = hashlib.sha256(path.read_bytes()).hexdigest()
            elif stat.S_ISLNK(mode):
                value = os.readlink(path)
            result[(root.name, str(path.relative_to(root)))] = (mode, value)
    return result


def expect_unchanged(before, after):
    assert before == after, {
        "removed": sorted(before.keys() - after.keys()),
        "added": sorted(after.keys() - before.keys()),
        "changed": sorted(key for key in before.keys() & after.keys() if before[key] != after[key]),
    }


def cli(env, *args, code=0):
    result = daemon.run_cli(env, ["org", *args, "--json"])
    assert result["exitCode"] == code, result
    return json.loads(result["stdout"])


def ipc(env, method, **params):
    answer = daemon.ipc(Path(env["HARNESS_STATE_DIR"]) / "daemon.sock", method, params)
    assert "error" not in answer, answer
    return answer["result"]


def create(env):
    sid = ipc(env, "orgfs.create", name="retained space")["space_id"]
    ipc(env, "orgfs.write", spaceId=sid, path="a.txt", text="kept data")
    return sid


def stop(process, log):
    process.terminate()
    try:
        process.wait(timeout=30)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait(timeout=30)
    finally:
        log.close()


@pytest.fixture
def home(tmp_path):
    env = daemon.environment(tmp_path)
    env.update(MOBE_SERVICE_AUTOINSTALL="0", MOBE_DAEMON_AUTOSTART="0", NO_COLOR="1")
    home = Path(env["MOBE_HOME"])
    write_device_record(home, DeviceRecord(device_id=daemon.NODE, owner=daemon.OWNER,
                                            client_public=key("c"), server_public=key("s")))
    address_path(home).write_text("address")
    return env


def space_root(env):
    return Path(env["HARNESS_STATE_DIR"]) / "orgfs" / "spaces"


def mark_purge(env, sid):
    intents = space_root(env).parent / "purge-intents"
    intents.mkdir(exist_ok=True)
    (intents / f"{sid}.json").write_text(json.dumps({"schemaVersion": 1, "spaceId": sid, "state": "prepared"}))


@pytest.mark.parametrize("case", ["control-live", "control-stopped", "purge-live", "purge-stopped", "join", "create"])
def test_migration_status_preserves_home_and_state(tmp_path, home, case):
    env = home
    process, log = start_quiet_daemon(tmp_path, env)
    try:
        sid = create(env)
        if case.endswith("stopped"):
            stop(process, log)
        if case.startswith("purge"):
            mark_purge(env, sid)
        if case == "join":
            (space_root(env) / sid / "join.pending").write_text("{}")
        if case == "create":
            sid = str(uuid4())
            (space_root(env) / sid / "docs").mkdir(parents=True)
        live = process.poll() is None
        with snapshot_scope(env, process, live=live):
            before = snapshot(env, live=live)
            result = cli(env, "migration-status")
            expect_unchanged(before, snapshot(env, live=live))
        assert result["ok"] is True
        if not case.startswith("control"):
            skipped = {entry["spaceId"]: entry["reason"] for entry in result["skippedSpaces"]}
            assert skipped[sid] == {"join": "join-pending", "create": "space-incomplete"}.get(case, "purge-pending")
            text = daemon.run_cli(env, ["org", "migration-status"])
            assert text["exitCode"] == 0 and sid in text["stdout"] and skipped[sid] in text["stdout"], text
        if process.poll() is None:
            target = create(env) if case == "create" else sid
            assert ipc(env, "orgfs.read", spaceId=target, path="a.txt")["text"] == "kept data"
            ipc(env, "orgfs.write", spaceId=target, path="b.txt", text="new data")
            assert ipc(env, "orgfs.read", spaceId=target, path="b.txt")["text"] == "new data"
    finally:
        if process.poll() is None:
            stop(process, log)


def test_migration_status_before_first_daemon_start(home):
    state = Path(home["HARNESS_STATE_DIR"])
    state.rmdir()
    before = snapshot(home)
    result = cli(home, "migration-status")
    expect_unchanged(before, snapshot(home))
    assert result["spaces"] == [] and result["skippedSpaces"] == []


@pytest.fixture
def legacy_home(tmp_path, request):
    env = daemon.environment(tmp_path)
    node = LegacyHome(tmp_path / "legacy", owner=OWNER, device=LOCAL_DEVICE)
    rows = [legacy_row(OWNER, LOCAL_DEVICE)]
    members = ()
    if getattr(request, "param", False):
        rows += [legacy_row(OWNER, "alice-spare"), legacy_row("bob", "bob-dev")]
        members = ("bob",)
    try:
        sid = node.seed_org("group-legacy", rows, members=members)
    finally:
        node.close()
    env.update(MOBE_HOME=str(node.home), HARNESS_STATE_DIR=str(node.state_dir), MOBE_OWNER=OWNER,
               MOBE_NODE_ID=LOCAL_DEVICE, MOBE_SERVICE_AUTOINSTALL="0", MOBE_DAEMON_AUTOSTART="0")
    return env, sid


def test_pin_authority_refuses_a_live_daemon_before_recovery(tmp_path, legacy_home):
    env, sid = legacy_home
    process, log = start_quiet_daemon(tmp_path, env)
    try:
        other = create(env)
        mark_purge(env, other)
        with snapshot_scope(env, process, live=True):
            before = snapshot(env, live=True)
            result = cli(env, "pin-authority", sid, "--device", LOCAL_DEVICE, "--yes", code=1)
            expect_unchanged(before, snapshot(env, live=True))
        assert result["code"] == "NETWORK_NOT_QUIESCENT" and "stop the daemon" in result["error"].lower()
        assert ipc(env, "orgfs.read", spaceId=other, path="a.txt")["text"] == "kept data"
        ipc(env, "orgfs.write", spaceId=other, path="b.txt", text="new data")
    finally:
        stop(process, log)


def test_stopped_pin_changes_only_settings_with_purge_pending(legacy_home):
    env, sid = legacy_home
    root = space_root(env)
    other = str(uuid4())
    (root / other / "docs").mkdir(parents=True)
    mark_purge(env, other)
    state = Path(env["HARNESS_STATE_DIR"])
    (state / "daemon.lock").touch(mode=0o600)
    before = snapshot(env)
    result = cli(env, "pin-authority", sid, "--device", LOCAL_DEVICE, "--yes")
    after = snapshot(env)
    setting = (Path(env["MOBE_HOME"]).name, "settings.json")
    assert result["pinned"] is True
    assert setting in after and before.get(setting) != after.get(setting)
    before.pop(setting, None)
    after.pop(setting)
    expect_unchanged(before, after)


@pytest.mark.parametrize("marker", ["retired", "guard", "refused", "redo", "torn", "cut-redo"])
def test_migration_status_preserves_startup_leftovers(legacy_home, marker):
    from mobe.core.edge.adapters.storage.replicated_spaces.state import Batch, FileStateStore
    from mobe.core.edge.adapters.storage.replicated_spaces.state.codec import encode_batch
    from mobe.core.edge.adapters.storage.replicated_spaces.state.layout import document_paths

    env, sid = legacy_home
    directory = space_root(env) / sid
    if marker == "retired":
        directory.rename(directory.with_name(f".discard-{sid}"))
    elif marker == "guard":
        directory.with_name(f".purge-v3-{sid}").mkdir()
    elif marker == "refused":
        (directory / "space.json").write_text("bad state")
    elif marker == "redo":
        update = FileStateStore.preview_meta(directory)
        assert update is not None
        (directory / "batch.pending").write_bytes(encode_batch(Batch(appends=(("meta", update),))))
        for path in document_paths(directory, "meta"):
            path.unlink(missing_ok=True)
    elif marker == "cut-redo":
        (directory / "batch.pending").write_bytes(b"\x00")
    else:
        _, delta = document_paths(directory, "meta")
        delta.write_bytes(delta.read_bytes() + b"\x00")
    before = snapshot(env)
    result = cli(env, "migration-status")
    expect_unchanged(before, snapshot(env))
    if marker == "redo":
        row = next(row for row in result["spaces"] if row["spaceId"] == sid)
        assert row["state"] == "active" and row["rows"]["accepted"] == [LOCAL_DEVICE]
    else:
        assert any(row["spaceId"] == sid and row["reason"] for row in result["skippedSpaces"])
        pin = cli(env, "pin-authority", sid, "--device", LOCAL_DEVICE, "--yes", code=1)
        reason = next(row["reason"] for row in result["skippedSpaces"] if row["spaceId"] == sid)
        assert reason in pin["error"]
        if marker in {"torn", "cut-redo"}:
            assert reason == "corrupt-file"
            assert "start the daemon once, stop it, and try again" in pin["error"].lower()


def content_files(env, sid, path):
    from mobe.core.edge.adapters.storage.replicated_spaces.state.layout import document_paths
    from mobe.identity import protected_directory_doc_id

    doc_id = protected_directory_doc_id(sid, path, space_owner=f"user:{OWNER}")
    return document_paths(space_root(env) / sid, doc_id)


@pytest.mark.parametrize("legacy_home", [True], indirect=True)
@pytest.mark.parametrize(("owner", "device"), [(OWNER, LOCAL_DEVICE), ("bob", "bob-dev")])
@pytest.mark.parametrize(("damage", "reason"), [
    ("pending", "content-pending"), ("corrupt", "corrupt-file"), ("unreadable", "invalid-file-type"),
])
def test_bad_device_content_rejects_only_the_row(legacy_home, owner, device, damage, reason):
    env, sid = legacy_home
    row_path = f"directory/devices/{owner}/{device}.json"
    state, delta = content_files(env, sid, row_path)
    if damage == "pending":
        state.unlink(missing_ok=True)
        delta.unlink()
    elif damage == "corrupt":
        delta.write_bytes(delta.read_bytes() + b"\x00")
    else:
        delta.unlink()
        delta.mkdir()
    before = snapshot(env)
    result = cli(env, "migration-status")
    expect_unchanged(before, snapshot(env))
    assert result["skippedSpaces"] == []
    row = next(row for row in result["spaces"] if row["spaceId"] == sid)
    assert device not in row["rows"]["accepted"]
    healthy = "alice-spare" if owner == OWNER else LOCAL_DEVICE
    assert healthy in row["rows"]["accepted"]
    refusal = {"code": reason} if damage == "pending" else {"code": "unavailable", "reason": reason}
    assert row["rows"]["rejected"] == [{"path": row_path, **refusal}]
    refused = cli(env, "pin-authority", sid, "--device", device, "--yes", code=1)
    assert refused["code"] == "MEMBER_UNKNOWN" and reason in refused["error"]
    if damage == "corrupt":
        assert "start the daemon once, stop it, and try again" in refused["error"].lower()
    assert cli(env, "pin-authority", sid, "--device", healthy, "--yes")["pinned"] is True


def test_status_classifies_non_catalog_entries(home):
    root = space_root(home)
    root.mkdir(parents=True)
    legacy, file, payload = (str(uuid4()) for _ in range(3))
    (root / legacy).mkdir()
    (root / legacy / "journal.sqlite3").touch()
    (root / file).touch()
    (root / payload / "docs").mkdir(parents=True)
    (root / payload / "docs" / "kept.state").touch()
    (root / "invalid-name-space").mkdir()
    (root / "other-file").touch()
    before = snapshot(home)
    result = cli(home, "migration-status")
    expect_unchanged(before, snapshot(home))
    assert {row["spaceId"]: row["reason"] for row in result["skippedSpaces"]} == {
        legacy: "legacy-journal", file: "invalid-directory", payload: "owner-metadata-missing",
        "invalid-name-space": "invalid-name",
    }


@pytest.mark.parametrize("damage", ["receipt", "left-orgs", "org-document"])
def test_status_attributes_unreadable_documents(legacy_home, damage):
    from mobe.core.edge.services.tailnet.receipts import receipt_path

    env, sid = legacy_home
    home = Path(env["MOBE_HOME"])
    if damage == "receipt":
        receipt = receipt_path(home, sid)
        receipt.parent.mkdir(parents=True)
        receipt.write_text("{")
    elif damage == "left-orgs":
        left_orgs = home / "state" / "tailcat" / "left-orgs.json"
        left_orgs.parent.mkdir(parents=True, exist_ok=True)
        left_orgs.write_bytes(b"\xff")
    else:
        _, delta = content_files(env, sid, "directory/org.json")
        delta.write_bytes(delta.read_bytes() + b"\x00")
    before = snapshot(env)
    result = cli(env, "migration-status")
    expect_unchanged(before, snapshot(env))
    if damage == "org-document":
        assert result["skippedSpaces"] == [{"spaceId": sid, "reason": "corrupt-file"}]
    else:
        assert result["skippedSpaces"] == []
        row = next(row for row in result["spaces"] if row["spaceId"] == sid)
        assert row["rows"]["accepted"] == [LOCAL_DEVICE]
        if damage == "receipt":
            assert row["receipt"] is None and row["lastError"]["code"] == "MIGRATION_RECEIPT_INVALID"


@pytest.mark.parametrize("text", ["{", "[]"])
def test_malformed_org_document_reads_as_empty_like_the_daemon(tmp_path, text):
    from mobe.daemon import OfflineMembership

    node = LegacyHome(tmp_path / "legacy")
    try:
        sid = node.seed_org("group-legacy", [legacy_row(OWNER, LOCAL_DEVICE)])
        node.fs.write_text(sid, "directory/org.json", text)
    finally:
        node.close()
    with OfflineMembership(node.home, node.state_dir) as tool:
        rows = tool.migration_status()
        assert tool.skipped_spaces == []
        pinned = tool.pin_authority(sid, LOCAL_DEVICE, confirmed=True)
    assert [(row["spaceId"], row["state"], row["rows"]["accepted"]) for row in rows] == [(sid, None, [LOCAL_DEVICE])]
    assert pinned["pinned"] is True


def test_unchanged_row_failure_does_not_retry(legacy_home, monkeypatch):
    from mobe.core.edge.adapters.storage.replicated_spaces import membership_preview
    from mobe.daemon import OfflineMembership

    env, sid = legacy_home
    _, delta = content_files(env, sid, f"directory/devices/{OWNER}/{LOCAL_DEVICE}.json")
    opened = Path.open
    reads = []
    sleeps = []

    def deny(path, *args, **kwargs):
        if path == delta:
            reads.append(path)
            raise PermissionError("test row denied")
        return opened(path, *args, **kwargs)

    monkeypatch.setattr(Path, "open", deny)
    monkeypatch.setattr(membership_preview, "sleep", sleeps.append)
    with OfflineMembership(Path(env["MOBE_HOME"]), Path(env["HARNESS_STATE_DIR"])) as tool:
        rows = tool.migration_status()
        assert tool.skipped_spaces == []
    assert len(reads) == 1 and sleeps == []
    [refusal] = rows[0]["rows"]["rejected"]
    assert (refusal["code"], refusal["reason"]) == ("unavailable", "permission-denied")


def test_catalog_read_permission_is_reported(legacy_home, monkeypatch):
    from mobe.daemon import OfflineMembership

    env, sid = legacy_home
    denied = space_root(env) / sid / "space.json"
    opened = Path.open

    def deny(path, *args, **kwargs):
        if path == denied:
            raise PermissionError("test catalog denied")
        return opened(path, *args, **kwargs)

    monkeypatch.setattr(Path, "open", deny)
    with OfflineMembership(Path(env["MOBE_HOME"]), Path(env["HARNESS_STATE_DIR"])) as tool:
        assert tool.migration_status() == []
        assert tool.skipped_spaces == [{"spaceId": sid, "reason": "permission-denied"}]


def test_changed_pending_row_is_read_again(legacy_home, monkeypatch):
    from mobe.core.edge.adapters.storage.replicated_spaces import membership_preview
    from mobe.daemon import OfflineMembership

    env, sid = legacy_home
    row_path = f"directory/devices/{OWNER}/{LOCAL_DEVICE}.json"
    state, delta = content_files(env, sid, row_path)
    content = delta.read_bytes()
    state.unlink(missing_ok=True)
    delta.unlink()
    preview = membership_preview._MembershipSpace.read_text
    reads = 0

    def deliver(space, space_id, path):
        nonlocal reads
        if path != row_path:
            return preview(space, space_id, path)
        reads += 1
        try:
            return preview(space, space_id, path)
        finally:
            if reads == 1:
                delta.write_bytes(content)

    monkeypatch.setattr(membership_preview._MembershipSpace, "read_text", deliver)
    with OfflineMembership(Path(env["MOBE_HOME"]), Path(env["HARNESS_STATE_DIR"])) as tool:
        rows = tool.migration_status()
        assert tool.skipped_spaces == []
    assert reads == 2
    assert rows[0]["rows"] == {"accepted": [LOCAL_DEVICE], "rejected": [], "dropped": []}


@pytest.mark.parametrize(("missing", "expected_name"), [("name", None), ("spaceId", "group-legacy")])
def test_catalog_uses_daemon_metadata_fallback(legacy_home, missing, expected_name):
    from pycrdt import Doc, Map

    from mobe.core.edge.adapters.storage.replicated_spaces.interface import offline_membership_catalogs
    from mobe.core.edge.adapters.storage.replicated_spaces.state import Batch, FileStateStore
    from mobe.core.edge.adapters.storage.replicated_spaces.state.codec import encode_batch

    env, sid = legacy_home
    directory = space_root(env) / sid
    doc = Doc()
    doc.apply_update(FileStateStore.preview_meta(directory))
    before = doc.get_state()
    del doc.get("space", type=Map)[missing]
    (directory / "batch.pending").write_bytes(encode_batch(Batch(appends=(("meta", doc.get_update(before)),))))
    catalogs = offline_membership_catalogs(Path(env["HARNESS_STATE_DIR"]))
    info, reason = catalogs.inspect(sid, lambda _fs, space: space)
    assert reason is None and info is not None
    assert (info.space_id, info.name) == (sid, expected_name or sid)


def test_status_shares_retry_budget_across_spaces(tmp_path, monkeypatch):
    from mobe.core.edge.adapters.storage.replicated_spaces import membership_preview
    from mobe.daemon import OfflineMembership

    node = LegacyHome(tmp_path / "legacy")
    try:
        large = node.seed_org("group-large", [legacy_row(OWNER, LOCAL_DEVICE)] + [
            legacy_row(OWNER, f"large-{index}") for index in range(200)
        ])
        small = node.seed_org("group-small", [legacy_row(OWNER, LOCAL_DEVICE)])
    finally:
        node.close()
    by_space = {large: 0, small: 0}
    original_ids = membership_preview._MembershipCatalogs.space_ids

    def large_first(catalogs):
        return sorted(original_ids(catalogs), key=lambda sid: sid != large)

    now = 0.0
    slept = 0.0
    original = membership_preview._MembershipSpace.read_text

    def wait(seconds):
        nonlocal now, slept
        now += seconds
        slept += seconds

    def read(space, sid, path):
        nonlocal now
        result = original(space, sid, path)
        if path == f"directory/devices/{OWNER}/{LOCAL_DEVICE}.json":
            by_space[sid] += 1
            now += 0.25
            tree = node.state_dir / "orgfs" / "spaces" / sid / "tree.delta"
            entry = tree.stat()
            os.utime(tree, ns=(entry.st_atime_ns, entry.st_mtime_ns + 1_000_000))
        return result

    monkeypatch.setattr(membership_preview, "sleep", wait)
    monkeypatch.setattr(membership_preview, "monotonic", lambda: now, raising=False)
    monkeypatch.setattr(membership_preview._MembershipCatalogs, "space_ids", large_first)
    monkeypatch.setattr(membership_preview._MembershipSpace, "read_text", read)
    with OfflineMembership(node.home, node.state_dir) as tool:
        assert tool.migration_status() == []
        assert tool.skipped_spaces == [
            {"spaceId": sid, "reason": "catalog-changing"} for sid in (large, small)
        ]
    assert by_space == {large: 5, small: 1}
    assert now - 0.50 == pytest.approx(1.0 + slept)
    assert 0 < slept <= 0.05


def test_offline_catalog_has_no_write_api(legacy_home):
    from mobe.daemon import OfflineMembership

    env, _ = legacy_home
    with OfflineMembership(Path(env["MOBE_HOME"]), Path(env["HARNESS_STATE_DIR"])) as tool:
        assert not hasattr(tool.fs, "write_text")
        assert not hasattr(tool.fs, "create_space")


def test_status_does_not_report_wrong_results_while_daemon_writes(tmp_path, legacy_home):
    env, sid = legacy_home
    process, log = daemon.start_daemon(tmp_path, env)
    written = Event()
    done = Event()

    def write():
        for revision in count():
            if done.is_set():
                return revision
            ipc(env, "orgfs.write", spaceId=sid, path="churn.txt", text=f"revision {revision}")
            written.set()

    try:
        with ThreadPoolExecutor(max_workers=1) as executor:
            writer = executor.submit(write)
            try:
                assert written.wait(30)
                for _ in range(6):
                    written.clear()
                    result = cli(env, "migration-status")
                    assert written.is_set(), "the daemon did not write during the CLI call"
                    skipped = [entry["reason"] for entry in result["skippedSpaces"] if entry["spaceId"] == sid]
                    rows = [row for row in result["spaces"] if row["spaceId"] == sid]
                    assert skipped in ([], ["catalog-changing"]), result
                    assert len(rows) == 1 - len(skipped), result
                    for row in rows:
                        assert row["state"] == "active" and row["rows"]["accepted"] == [LOCAL_DEVICE]
            finally:
                done.set()
            assert writer.result() >= 6
        result = cli(env, "migration-status")
        assert all(entry["spaceId"] != sid for entry in result["skippedSpaces"]), result
        row = next(row for row in result["spaces"] if row["spaceId"] == sid)
        assert row["state"] == "active" and row["rows"]["accepted"] == [LOCAL_DEVICE]
    finally:
        stop(process, log)


@pytest.mark.skipif(os.name != "posix", reason="requires a POSIX terminal")
@pytest.mark.parametrize("cancel", ["interrupt", "terminal-close"])
def test_pin_releases_daemon_ownership_when_confirmation_ends(tmp_path, legacy_home, cancel):
    import pty

    from mobe.kernel import DaemonOwnershipBusy, DaemonStateOwnershipFence

    env, sid = legacy_home
    master, slave = pty.openpty()
    start = None
    with (tmp_path / "managed-daemon.log").open("w+") as daemon_log:
        pin = subprocess.Popen(
            [sys.executable, "-m", "mobe.cli", "org", "pin-authority", sid, "--device", LOCAL_DEVICE],
            env=env, stdin=slave, stdout=slave, stderr=slave,
        )
        os.close(slave)
        state = Path(env["HARNESS_STATE_DIR"])
        try:
            deadline = time.monotonic() + 30
            output = bytearray()
            while b"Confirm authority pin?" not in output and time.monotonic() < deadline:
                readable, _, _ = select.select([master], [], [], 0.2)
                if readable:
                    output.extend(os.read(master, 8192))
            assert b"Confirm authority pin?" in output, output.decode(errors="replace")
            with pytest.raises(DaemonOwnershipBusy):
                DaemonStateOwnershipFence.acquire(state, timeout=0).close()
            if cancel == "interrupt":
                entered = tmp_path / "managed-lock-attempt"
                managed = (
                    "from pathlib import Path\n"
                    "from mobe.kernel import DaemonStateOwnershipFence, DaemonOwnershipBusy\n"
                    "from mobe.cli import main\n"
                    "acquire = DaemonStateOwnershipFence.acquire\n"
                    "def observe(path, **kwargs):\n"
                    "    try:\n"
                    "        return acquire(path, **kwargs)\n"
                    "    except DaemonOwnershipBusy:\n"
                    f"        Path({str(entered)!r}).touch()\n"
                    "        raise\n"
                    "DaemonStateOwnershipFence.acquire = observe\n"
                    "main()\n"
                )
                start = subprocess.Popen([sys.executable, "-c", managed, "daemon", "run"],
                                         env={**env, "MOBE_SERVICE_MANAGED": "1"},
                                         stdout=daemon_log, stderr=daemon_log)
                deadline = time.monotonic() + 30
                while not entered.exists() and start.poll() is None and time.monotonic() < deadline:
                    time.sleep(0.05)
                assert entered.exists() and start.poll() is None
                pin.send_signal(signal.SIGINT)
            else:
                os.close(master)
                master = -1
            assert pin.wait(timeout=30) != 0
            assert not (Path(env["MOBE_HOME"]) / "settings.json").exists()
            if start is None:
                DaemonStateOwnershipFence.acquire(state, timeout=0).close()
            else:
                deadline = time.monotonic() + 30
                while time.monotonic() < deadline and start.poll() is None:
                    try:
                        if ipc(env, "ping").get("running") is True:
                            break
                    except OSError:
                        time.sleep(0.05)
                else:
                    daemon_log.seek(0)
                    pytest.fail(daemon_log.read())
        finally:
            if master != -1:
                os.close(master)
            if pin.poll() is None:
                pin.kill()
                pin.wait(timeout=30)
            if start is not None and start.poll() is None:
                start.terminate()
                try:
                    start.wait(timeout=30)
                except subprocess.TimeoutExpired:
                    start.kill()
                    start.wait(timeout=30)
