"""Isolated unit tests for ProxyStore persistence, locking, and strict decoding."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import json
import os
import subprocess
import sys
import threading
from pathlib import Path

import pytest

from mobe.core.app.configuration.daemon_proxy import store as store_module
from mobe.core.app.configuration.daemon_proxy.store import (
    OutcomeUnknown,
    ProxyStore,
    RevisionConflict,
    StoreUnavailable,
)
from mobe.kernel import (
    ProcessFileLock,
    inspect_private_file,
    secure_private_directory,
    write_private_file_atomic,
)
from mobe.kernel.impl.manysys.fs import private_access
from tests.support.windows_suite.private_paths import make_nonprivate


def _normalize(mode: object, endpoint: object, no_proxy: object) -> tuple[str, str | None, list[str]]:
    if not isinstance(mode, str) or mode.strip().lower() not in {"auto", "off", "custom"}:
        raise ValueError("invalid proxy mode")
    norm_mode = mode.strip().lower()
    norm_endpoint: str | None = None
    if norm_mode == "custom":
        if not isinstance(endpoint, str):
            raise ValueError("invalid proxy endpoint")
        candidate = endpoint.strip()
        if not candidate.lower().startswith("http://") or "@" in candidate:
            raise ValueError("invalid proxy endpoint")
        norm_endpoint = candidate.lower().rstrip("/")
        if norm_endpoint == "http:":
            raise ValueError("invalid proxy endpoint")
    elif endpoint is not None:
        raise ValueError("endpoint forbidden outside custom mode")
    if not isinstance(no_proxy, (list, tuple)):
        raise ValueError("invalid noProxy list")
    norm_no_proxy: list[str] = []
    for item in no_proxy:
        if not isinstance(item, str) or not item.strip() or "*" in item:
            raise ValueError("invalid noProxy entry")
        entry = item.strip().lower()
        if entry not in norm_no_proxy:
            norm_no_proxy.append(entry)
    return norm_mode, norm_endpoint, norm_no_proxy


def _home(tmp_path: Path, name: str = "home") -> Path:
    return secure_private_directory(tmp_path / name, create=True, mode=0o700)


def _write_raw(home: Path, payload: bytes) -> Path:
    path = home / "daemon-proxy.json"
    write_private_file_atomic(path, payload)
    return path


def test_missing_defaults_and_home_isolation(tmp_path: Path) -> None:
    home_a, home_b = _home(tmp_path, "home-a"), _home(tmp_path, "home-b")
    store_a, store_b = ProxyStore(home_a, normalize=_normalize), ProxyStore(home_b, normalize=_normalize)

    assert store_a.read() == {"version": 1, "revision": 0, "mode": "auto", "noProxy": []}
    assert not (home_a / "daemon-proxy.json").exists() and not (home_a / ".daemon-proxy.lock").exists()

    saved = store_a.set(
        expected_revision=0,
        mode="custom",
        endpoint="http://localhost:8080",
        no_proxy=["localhost", ".example.test"],
    )
    assert saved == {
        "version": 1,
        "revision": 1,
        "mode": "custom",
        "endpoint": "http://localhost:8080",
        "noProxy": ["localhost", ".example.test"],
    }
    inspect_private_file(home_a / "daemon-proxy.json", mode=0o600)
    assert store_a.read() == saved
    assert store_b.read()["revision"] == 0 and not (home_b / "daemon-proxy.json").exists()


def test_noop_reset_and_revision_conflict(tmp_path: Path) -> None:
    home = _home(tmp_path)
    store = ProxyStore(home, normalize=_normalize)

    assert store.set(expected_revision=0, mode="auto", no_proxy=[])["revision"] == 0
    assert not (home / "daemon-proxy.json").exists()

    rev1 = store.set(expected_revision=0, mode="custom", endpoint="http://localhost:8080", no_proxy=[".example.test"])
    before_ino = (home / "daemon-proxy.json").stat().st_ino
    assert rev1["revision"] == 1
    assert store.set(
        expected_revision=1,
        mode="CUSTOM",
        endpoint="HTTP://LOCALHOST:8080/",
        no_proxy=[".EXAMPLE.TEST", ".example.test"],
    ) == rev1
    assert (home / "daemon-proxy.json").stat().st_ino == before_ino

    rev2 = store.set(expected_revision=1, mode="auto", no_proxy=[])
    assert rev2 == {"version": 1, "revision": 2, "mode": "auto", "noProxy": []}
    assert (home / "daemon-proxy.json").exists() and "endpoint" not in rev2
    assert store.set(expected_revision=2, mode="auto", no_proxy=[]) == rev2

    with pytest.raises(RevisionConflict) as conflict:
        store.set(expected_revision=1, mode="off", no_proxy=[])
    assert conflict.value.current_revision == 2
    assert store.read() == rev2


@pytest.mark.parametrize(
    "kwargs",
    [
        {"expected_revision": -1, "mode": "auto", "no_proxy": []},
        {"expected_revision": True, "mode": "auto", "no_proxy": []},
        {"expected_revision": "secret-sentinel", "mode": "auto", "no_proxy": []},
        {"expected_revision": 0, "mode": "secret-sentinel", "no_proxy": []},
        {"expected_revision": 0, "mode": "custom", "endpoint": "http://secret-sentinel@localhost:8080", "no_proxy": []},
        {"expected_revision": 0, "mode": "off", "endpoint": "http://localhost:8080", "no_proxy": []},
        {"expected_revision": 0, "mode": "auto", "no_proxy": ["*secret-sentinel"]},
    ],
)
def test_invalid_new_input_raises_without_echo(tmp_path: Path, kwargs: dict[str, object]) -> None:
    home = _home(tmp_path)
    with pytest.raises(ValueError) as err:
        ProxyStore(home, normalize=_normalize).set(**kwargs)  # type: ignore[arg-type]
    assert "secret-sentinel" not in str(err.value)
    assert not (home / "daemon-proxy.json").exists()


@pytest.mark.parametrize(
    "raw_payload",
    [
        b'{"version":1,"version":1,"revision":1,"mode":"off","noProxy":[]}',
        b'{"broken":"secret-sentinel"',
        b'{"version":1,"revision":NaN,"mode":"off","noProxy":[]}',
        b'{"version":2,"revision":1,"mode":"off","noProxy":[]}',
        b'{"version":true,"revision":1,"mode":"off","noProxy":[]}',
        b'{"version":1,"revision":0,"mode":"auto","noProxy":[]}',
        b'{"version":1,"revision":true,"mode":"off","noProxy":[]}',
        b'{"version":1,"revision":1,"mode":"off","noProxy":[],"extra":1}',
        b'{"version":1,"revision":1,"mode":"auto","endpoint":null,"noProxy":[]}',
        b'{"version":1,"revision":1,"mode":"custom","noProxy":[]}',
        b'{"version":1,"revision":1,"mode":"OFF","noProxy":[]}',
        b'{"version":1,"revision":1,"mode":"custom","endpoint":"HTTP://LOCALHOST:8080/","noProxy":[]}',
        b'{"version":1,"revision":1,"mode":"auto","noProxy":["a.example.test","a.example.test"]}',
        b'\xef\xbb\xbf{"version":1,"revision":1,"mode":"off","noProxy":[]}',
    ],
)
def test_reject_corrupt_duplicate_newer_and_noncanonical(tmp_path: Path, raw_payload: bytes) -> None:
    home = _home(tmp_path)
    path = _write_raw(home, raw_payload)
    store = ProxyStore(home, normalize=_normalize)

    with pytest.raises(StoreUnavailable) as read_err:
        store.read()
    with pytest.raises(StoreUnavailable) as set_err:
        store.set(expected_revision=0, mode="off", no_proxy=[])
    assert "secret-sentinel" not in str(read_err.value)
    assert "secret-sentinel" not in str(set_err.value)
    assert path.read_bytes() == raw_payload


def test_reject_insecure_links_and_permissions(tmp_path: Path) -> None:
    valid = json.dumps({"version": 1, "revision": 1, "mode": "off", "noProxy": []}).encode()
    target = tmp_path / "outside.json"
    target.write_bytes(valid)
    os.chmod(target, 0o600)

    sym_file, broken_file, hard_file = _home(tmp_path, "h1"), _home(tmp_path, "h2"), _home(tmp_path, "h3")
    (sym_file / "daemon-proxy.json").symlink_to(target)
    (broken_file / "daemon-proxy.json").symlink_to(tmp_path / "missing-target")
    os.link(target, hard_file / "daemon-proxy.json")
    loose_file = _home(tmp_path, "h4")
    make_nonprivate(_write_raw(loose_file, valid))

    sym_home = tmp_path / "sym-home"
    sym_home.symlink_to(_home(tmp_path, "real-home"))
    parent_dir = _home(tmp_path, "real-parent")
    _home(parent_dir, "nested-home")
    sym_parent = tmp_path / "sym-parent"
    sym_parent.symlink_to(parent_dir)
    loose_home = _home(tmp_path, "loose-home")
    make_nonprivate(loose_home)

    for bad_home in (sym_file, broken_file, hard_file, loose_file, sym_home, sym_parent / "nested-home", loose_home, tmp_path / "missing"):
        with pytest.raises(StoreUnavailable):
            ProxyStore(bad_home, normalize=_normalize).read()

    lock_sym, lock_perm = _home(tmp_path, "h5"), _home(tmp_path, "h6")
    (lock_sym / ".daemon-proxy.lock").symlink_to(target)
    (lock_perm / ".daemon-proxy.lock").write_bytes(b"")
    make_nonprivate(lock_perm / ".daemon-proxy.lock")
    for bad_lock_home in (lock_sym, lock_perm):
        with pytest.raises(StoreUnavailable):
            ProxyStore(bad_lock_home, normalize=_normalize).set(expected_revision=0, mode="off", no_proxy=[])


def test_concurrent_writers_and_busy_lock(tmp_path: Path) -> None:
    home = _home(tmp_path)
    barrier = threading.Barrier(2)
    results: list[dict[str, object]] = []
    conflicts: list[int] = []

    def writer(mode: str, endpoint: str | None) -> None:
        store = ProxyStore(home, normalize=_normalize)
        barrier.wait()
        try:
            results.append(store.set(expected_revision=0, mode=mode, endpoint=endpoint, no_proxy=[]))
        except RevisionConflict as err:
            conflicts.append(err.current_revision)

    threads = [
        threading.Thread(target=writer, args=("off", None)),
        threading.Thread(target=writer, args=("custom", "http://localhost:8080")),
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=5.0)

    assert len(results) == 1 and results[0]["revision"] == 1 and conflicts == [1]
    client = ProxyStore(home, normalize=_normalize, lock_timeout=0.05)
    lock = ProcessFileLock(home / ".daemon-proxy.lock")
    lock.acquire(timeout=1.0)
    try:
        assert client.read() == results[0]
        with pytest.raises(StoreUnavailable):
            client.set(expected_revision=1, mode="auto", no_proxy=[])
    finally:
        lock.release()


def test_outcome_unknown_on_uncertain_commit(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    home = _home(tmp_path)
    store = ProxyStore(home, normalize=_normalize)
    real_write = store_module.write_private_file_atomic

    def failing_after_commit(path: Path, data: bytes, **kwargs: object) -> object:
        real_write(path, data, **kwargs)  # type: ignore[arg-type]
        raise OSError("secret-sentinel-fsync-failure")

    monkeypatch.setattr(store_module, "write_private_file_atomic", failing_after_commit)

    with pytest.raises(OutcomeUnknown) as err:
        store.set(expected_revision=0, mode="off", no_proxy=[])
    assert "secret-sentinel" not in str(err.value)
    assert store.read() == {"version": 1, "revision": 1, "mode": "off", "noProxy": []}


def test_lock_is_private_before_first_acquire_and_reused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    home = _home(tmp_path)
    path = home / ".daemon-proxy.lock"
    store = ProxyStore(home, normalize=_normalize)
    acquire = ProcessFileLock.acquire
    locks = []

    def acquire_existing(self, *args, **kwargs):
        locks.append(inspect_private_file(self.path))
        return acquire(self, *args, **kwargs)

    monkeypatch.setattr(ProcessFileLock, "acquire", acquire_existing)
    store.set(expected_revision=0, mode="off", no_proxy=[])
    store.set(expected_revision=1, mode="auto", no_proxy=[])
    assert len(locks) == 2
    assert all(os.path.samestat(meta, inspect_private_file(path)) for meta in locks)


def test_lock_replaced_before_acquisition_is_refused_and_released(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    home = _home(tmp_path)
    path = home / ".daemon-proxy.lock"
    store = ProxyStore(home, normalize=_normalize)
    store.set(expected_revision=0, mode="off", no_proxy=[])
    acquire = ProcessFileLock.acquire

    def swap(self, *args, **kwargs):
        path.rename(home / "previous")
        write_private_file_atomic(path, b"", exclusive=True)
        return acquire(self, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(ProcessFileLock, "acquire", swap)
        with pytest.raises(StoreUnavailable):
            store.set(expected_revision=1, mode="auto", no_proxy=[])
    assert store.read()["revision"] == 1
    assert ProcessFileLock(path).probe() == "free"
    assert store.set(expected_revision=1, mode="auto", no_proxy=[])["revision"] == 2


def test_other_process_cannot_acquire_the_lock_during_publication(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    home = _home(tmp_path)
    path = home / ".daemon-proxy.lock"
    store = ProxyStore(home, normalize=_normalize)
    write = store_module.write_private_file_atomic
    probes = []

    def check_lock(target, *args, **kwargs):
        if target == home / "daemon-proxy.json":
            result = subprocess.run(
                [sys.executable, "-c",
                 "from pathlib import Path\nimport sys\nfrom mobe.kernel import ProcessFileLock\n"
                 "print(ProcessFileLock(Path(sys.argv[1])).probe())", str(path)],
                check=True, capture_output=True, text=True, timeout=30,
            )
            probes.append(result.stdout.strip())
        return write(target, *args, **kwargs)

    monkeypatch.setattr(store_module, "write_private_file_atomic", check_lock)
    store.set(expected_revision=0, mode="off", no_proxy=[])
    assert probes == ["held"]
    assert ProcessFileLock(path).probe() == "free"


def test_two_creators_contend_on_one_private_lock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    home = _home(tmp_path)
    lock_path = home / ".daemon-proxy.lock"
    barrier = threading.Barrier(2)
    observed = []
    inspect = private_access.inspect_private_file

    def race(path, **kwargs):
        try:
            meta = inspect(path, **kwargs)
        except FileNotFoundError:
            if path == lock_path:
                barrier.wait(timeout=5)
            raise
        if path == lock_path:
            observed.append(meta)
        return meta

    def write():
        store = ProxyStore(home, normalize=_normalize)
        try:
            saved = store.set(expected_revision=0, mode="off", no_proxy=[])
            return "saved", saved["revision"]
        except RevisionConflict as exc:
            return "conflict", exc.current_revision

    monkeypatch.setattr(private_access, "inspect_private_file", race)
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(write) for _ in range(2)]
        assert {future.result(timeout=10) for future in futures} == {("saved", 1), ("conflict", 1)}
    assert len(observed) == 2
    assert all(os.path.samestat(item, inspect(lock_path)) for item in observed)


def test_first_lock_is_hardened_even_without_inherited_access(tmp_path: Path) -> None:
    home = tmp_path / "home"
    home.mkdir(mode=0o700)
    program = """
import sys
from pathlib import Path
from mobe.core.app.configuration.daemon_proxy.store import ProxyStore
from mobe.kernel import apply_private_umask, inspect_private_file
home = Path(sys.argv[1])
apply_private_umask(0o600)
store = ProxyStore(home, normalize=lambda mode, endpoint, excludes: (mode, endpoint, list(excludes)))
store.set(expected_revision=0, mode="auto", no_proxy=[])
inspect_private_file(home / ".daemon-proxy.lock")
"""
    subprocess.run([sys.executable, "-c", program, str(home)], check=True, timeout=30)
    assert not (home / "daemon-proxy.json").exists()


def test_lock_creation_race_never_repairs_a_foreign_link(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    home = _home(tmp_path)
    lock_path = home / ".daemon-proxy.lock"
    target = tmp_path / "elsewhere"
    target.write_bytes(b"preserve")
    make_nonprivate(target)
    inspect = private_access.inspect_private_file

    def insert_link(path, **kwargs):
        try:
            return inspect(path, **kwargs)
        except FileNotFoundError:
            assert path == lock_path
            os.link(target, path)
            raise

    monkeypatch.setattr(private_access, "inspect_private_file", insert_link)
    with pytest.raises(StoreUnavailable):
        ProxyStore(home, normalize=_normalize).set(expected_revision=0, mode="off", no_proxy=[])
    lock_path.unlink()
    assert target.read_bytes() == b"preserve"
    with pytest.raises(private_access.PrivateAccessUnsupported):
        inspect(target)
