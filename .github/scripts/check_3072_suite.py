"""只在一次性托管 Linux 作业内核验正向全域，外层工作流只接受固定计数。"""

from collections import Counter
import hashlib
import os
from pathlib import Path
import signal
import stat
import subprocess
import sys
from tempfile import TemporaryFile
import time
import xml.etree.ElementTree as ET

BASE = '7e0ed533a324d115058be15494d3059e9c5f4945'
BASE_TREE = 'cc21575a6964cfd2cbf13eda9714f3ad178ed67a'
PARENT = 'ea85994f4f9d95528e159131446d8e1506450067'
HEAD = 'ed55359c214c6d8c0eee894e919eb78a1d17879a'
HEAD_TREE = '3396a78ae329fff8dfe1fdc9e882463482c7f48f'
TREE = '1438a168a0cb954cd23bccf0b889681281c6270a'
CHANGE = 'de4a965678cfae72eb9f702cd39f9012d37186962dbb51ee9327d500692427c2'
DRIFT = '0676e32e04e1ab094cea6c0b7df36002cf524c5506ae3fbd49e7b5ecca592f41'
DOMAIN = Path('tests/daemon/user_key')
TEST = str(DOMAIN / 'storage/test_revoked.py')
CASE = 'test_revocation_erases_a_key_from_a_multi_page_database_and_its_hard_link'
SIX = {str(DOMAIN / f'test_{stem}.py'): n for stem, n in (
    ('existing_login', 4), ('hardening', 8), ('login_key', 11),
    ('policy_ipc', 100), ('signer', 17), ('signer_subject', 40))}
LOCKS = {
    'pyproject.toml': '3d4522eac50c5df5cab8778de499a5f20a14798ec4404eb73f9b2ccb9c8baf28',
    'uv.lock': '29918ebbfeb30da8996a11a9d051a1db05ce67d2a3d2b9f40b659ba6be2f71dc',
    'crates/Cargo.lock': '8b559d8c1c89ee62cd03560fd329b3d0dc2379012144c4363235cb6c20d57c4f',
}
ROOT = Path.cwd()
BOX = Path(sys.argv[1])
PY = ROOT / '.venv/bin/python'
MODULE = ROOT / 'src/mobe/_core/actors.abi3.so'
STAMP = MODULE.with_name('actors.stamp.json')
DIFF = ('diff', '--binary', '--full-index', '--no-renames', '--no-ext-diff', '--no-textconv',
        '--diff-algorithm=myers', '--src-prefix=a/', '--dst-prefix=b/')
WORK_UNTIL = int(sys.argv[2]) - 60
STOPPED = False

# #3072
PATCH = b'''diff --git a/tests/daemon/user_key/storage/test_revoked.py b/tests/daemon/user_key/storage/test_revoked.py
index 5bb303a77332a62bbd8bde13bf546601e76f6697..6a32c1a7608d1f974c6b44cee1e07af0b96ae8cf 100644
--- a/tests/daemon/user_key/storage/test_revoked.py
+++ b/tests/daemon/user_key/storage/test_revoked.py
@@ -2,20 +2,148 @@
\x20
 from __future__ import annotations
\x20
+import sqlite3
+from os.path import samestat
 from pathlib import Path
\x20
 import pytest
\x20
+from mobe.core.domain.cells.kinds.user.user_key.crypto import generate
 from mobe.kernel import harden_private_path
-from tests.support.user_keys import change_signing, database, day, revoked_signing, signing_rows
+from tests.support.user_keys import (
+    change_signing,
+    connected,
+    database,
+    day,
+    hidden,
+    revoked_signing,
+    signing_rows,
+)
 from tests.support.windows_suite.private_paths import make_nonprivate
\x20
\x20
-def no_trace(home, private):
+def no_trace(home, private, *, hard_link: Path | None = None):
     files = [path for path in database(home.root).parent.iterdir() if path.is_file()]
     assert files == [database(home.root)]
-    left = any(private.encode() in path.read_bytes() for path in files)
-    assert not left, "the private half is still on disk"
+    if hard_link is not None:
+        files.append(hard_link)
+    marker = private.encode()
+    remnants = tuple(marker in path.read_bytes() for path in files)
+    assert not any(remnants), f"the private half is still on disk (database first): {remnants}"
+
+
+def _padding_rows(start: int, stop: int):
+    for index in range(start, stop):
+        key_id, public, private = generate()
+        yield (
+            "page-padding@test.invalid", key_id, public, private,
+            "test-padding-" + "x" * 600, f"padding-device-{index}",
+        )
+
+
+def _fill_signing_pages(connection: sqlite3.Connection) -> int:
+    """Leave a free slot separated from the target cell by a live padding row."""
+    connection.execute("PRAGMA secure_delete = ON")
+    secure_delete = connection.execute("PRAGMA secure_delete").fetchone()[0]
+    assert secure_delete == 1, "padding must use secure deletion"
+    for start, stop in ((0, 129), (129, 257)):
+        connection.executemany(
+            "INSERT INTO signing_keys (owner, key_id, public_key, private_key, subject, device_uid, "
+            "machine_fingerprint, created_at, state, is_current, set_aside_on) "
+            "VALUES (?, ?, ?, ?, ?, ?, 'test-padding-machine', '2026-01-01', 'quarantined', 0, '2026-01-01')",
+            _padding_rows(start, stop),
+        )
+    removed = connection.execute(
+        "DELETE FROM signing_keys WHERE owner = ? AND device_uid = ?",
+        ("page-padding@test.invalid", "padding-device-1"),
+    )
+    assert removed.rowcount == 1
+    return secure_delete
+
+
+def _signing_leaf_cells(connection: sqlite3.Connection) -> dict[int, int] | None:
+    try:
+        return dict(connection.execute(
+            "SELECT pageno, ncell FROM dbstat WHERE name = 'signing_keys' AND pagetype = 'leaf'"
+        ).fetchall())
+    except sqlite3.OperationalError as error:
+        if str(error) != "no such table: dbstat":
+            raise
+        return None
+
+
+def test_revocation_erases_a_key_from_a_multi_page_database_and_its_hard_link(home, record_property):
+    store = home.store()
+    target_id = store.ensure()["keyId"]
+    db_path = database(home.root)
+    with connected(home.root) as connection:
+        private = connection.execute(
+            "SELECT private_key FROM signing_keys WHERE key_id = ?", (target_id,)
+        ).fetchone()[0]
+        has_private = isinstance(private, str) and bool(private)
+        assert has_private, "the target must have a private half before filling"
+        initial_pages = connection.execute("PRAGMA page_count").fetchone()[0]
+        filling_mode = _fill_signing_pages(connection)
+    with connected(home.root) as connection:
+        page_size = connection.execute("PRAGMA page_size").fetchone()[0]
+        pages = connection.execute("PRAGMA page_count").fetchone()[0]
+        subject_bytes = connection.execute("SELECT SUM(length(CAST(subject AS BLOB))) FROM signing_keys").fetchone()[0]
+        signing_leaves = _signing_leaf_cells(connection)
+
+    rows = signing_rows(home.root)
+    row_count = len(rows)
+    unique_key_count = len({row["key_id"] for row in rows})
+    assert row_count == unique_key_count == 257
+    target = next(row for row in rows if row["key_id"] == target_id)
+    target_intact = target["private_key"] == private
+    assert target_intact, "padding must preserve the target private half"
+    sentinels = hidden([row for row in rows if row["key_id"] != target_id])
+    raw = db_path.read_bytes()
+    marker = private.encode()
+    uniquely_visible = raw.count(marker) == 1
+    assert uniquely_visible, "expected one on-disk copy of the target before revocation"
+    page_index = raw.find(marker) // page_size
+    if signing_leaves is None:
+        assert pages - initial_pages >= 2 and subject_bytes > 2 * page_size
+        page_start = page_index * page_size
+        on_table_leaf = page_index > 0 and raw[page_start] == 0x0D
+        assert on_table_leaf
+        target_cells = int.from_bytes(raw[page_start + 3:page_start + 5], "big")
+    else:
+        assert len(signing_leaves) > 1
+        target_cells = signing_leaves.get(page_index + 1, 0)
+    assert target_cells > 1, "the target page must contain other live rows"
+    record_property("signing_rows", row_count)
+    record_property("signing_leaf_pages", len(signing_leaves) if signing_leaves is not None else "unavailable")
+    record_property("target_leaf_cells", target_cells)
+    record_property("page_size", page_size)
+    record_property("database_pages_before_and_after_filling", f"{initial_pages}->{pages}")
+    record_property("signing_subject_bytes", subject_bytes)
+    record_property("filling_secure_delete", filling_mode)
+
+    hard_link = home.root / "keys-hard-link.sqlite"
+    original_file = db_path.stat()
+    try:
+        hard_link.hardlink_to(db_path)
+    except OSError as error:
+        pytest.fail(f"BLOCKED: test filesystem could not create a hard link (errno={error.errno})", pytrace=False)
+    assert samestat(original_file, hard_link.stat()) and samestat(original_file, db_path.stat())
+    record_property("same_file_before_revocation", True)
+
+    store.apply_revocations(frozenset({target_id}))
+
+    rows = signing_rows(home.root)
+    target = next(row for row in rows if row["key_id"] == target_id)
+    cleared = target["private_key"] is None
+    retired = target["state"] == "retired" and target["set_aside_on"] is None
+    revoked = revoked_signing(home.root) == {target_id}
+    assert cleared and retired and revoked
+    sentinels_intact = hidden([row for row in rows if row["key_id"] != target_id]) == sentinels
+    assert sentinels_intact
+    assert samestat(original_file, db_path.stat()) and samestat(original_file, hard_link.stat())
+    record_property("revocation_committed", True)
+    record_property("same_file_after_revocation", True)
+    no_trace(home, private, hard_link=hard_link)
\x20
\x20
 @pytest.mark.parametrize("which", ["current", "saved"])
'''


def require(ok):
    if not ok:
        raise ValueError('invalid')


def sha(data):
    return hashlib.sha256(data).hexdigest()


def clock() -> float:
    if sys.platform != 'linux':
        raise RuntimeError('Linux required')
    return time.clock_gettime(time.CLOCK_BOOTTIME)


def request_stop(_signum=None, _frame=None):
    global STOPPED
    STOPPED = True


def remaining(deadline: float = WORK_UNTIL) -> float:
    left = deadline - clock()
    if STOPPED or left <= 0:
        request_stop()
        raise TimeoutError('stopped')
    return left


def group_exists(pgid):
    try:
        os.killpg(pgid, 0)
    except ProcessLookupError:
        return False
    return True


def settle(child):
    if child.poll() is not None and not group_exists(child.pid):
        return
    request_stop()
    start = clock()
    for sig, end in ((signal.SIGTERM, start + 5), (signal.SIGKILL, start + 15)):
        try:
            os.killpg(child.pid, sig)
        except ProcessLookupError:
            pass
        while True:
            if child.poll() is not None and not group_exists(child.pid):
                raise RuntimeError('group required termination')
            left = end - clock()
            if left <= 0:
                break
            time.sleep(min(0.05, left))
    raise RuntimeError('group exit unconfirmed')


def run(args, seconds=45, *, data=None, env=None, capture=False):
    deadline = min(WORK_UNTIL, clock() + seconds)
    remaining(deadline)
    with (BOX / 'private.log').open('ab') as log, TemporaryFile(dir=BOX) as src, TemporaryFile(dir=BOX) as dst:
        if data is not None:
            src.write(data)
            src.seek(0)
        remaining(deadline)
        child = subprocess.Popen(args, env=env, start_new_session=True,
                                 stdin=src if data is not None else subprocess.DEVNULL,
                                 stdout=dst if capture else log, stderr=log)
        try:
            while True:
                try:
                    child.wait(timeout=min(0.25, remaining(deadline)))
                    break
                except subprocess.TimeoutExpired:
                    continue
            remaining(deadline)
        finally:
            settle(child)
        require(child.returncode == 0)
        dst.seek(0)
        out = dst.read() if capture else b''
        remaining(deadline)
        return out


def git(*args, data=None, index=None):
    env = os.environ.copy()
    if index is not None:
        env['GIT_INDEX_FILE'] = str(index)
    return run(['git', '--no-replace-objects', *args], env=env, data=data, capture=True)


def line(*args, **kw):
    return git(*args, **kw).decode('ascii').strip()


def verify_remote():
    branch = 'refs/heads/dev'
    require(line('ls-remote', '--refs', 'origin', branch) == f'{BASE}\t{branch}')


def regular(name):
    path = Path(name)
    require(path.resolve() == path.absolute() and stat.S_ISREG(path.lstat().st_mode))
    return path.read_bytes()


def project():
    require(line('rev-parse', '--is-shallow-repository') == 'false')
    require(line('show', '-s', '--format=%H %T', 'HEAD') == f'{BASE} {BASE_TREE}')
    require(line('merge-base', BASE, PARENT) == PARENT)
    require(not git('status', '--porcelain', '--ignored'))
    verify_remote()
    # 只将原始净补丁应用于私有索引。控制代码不进入待测树。
    require(sha(PATCH) == CHANGE)
    index = BOX / 'original.index'
    git('read-tree', PARENT, index=index)
    git('apply', '--cached', '-', data=PATCH, index=index)
    require(line('write-tree', index=index) == HEAD_TREE)
    require(line('rev-parse', f'{HEAD_TREE}:{TEST}') == '6a32c1a7608d1f974c6b44cee1e07af0b96ae8cf')
    # 只复算原提交身份，不写提交或引用，不输出署名。
    anchor = 'f119d533577d14d511db75db20c48d813920f9f0'
    author, committer = git('show', '-s', '--format=%an <%ae>%n%cn <%ce>', anchor).decode().splitlines()
    raw = (f'tree {HEAD_TREE}\nparent {PARENT}\nauthor {author} 1798376796 +0800\n'
           f'committer {committer} 1798376796 +0800\n\n'
           'test(user-key): 验证撤销后多页库及其硬链接均无私钥残留\n\n'
           'Co-Authored-By: Claude Code <noreply@anthropic.com>\n').encode()
    require(sha(raw) == '1875b5eb12254f46dca574d2a524b8855ba209913404d81e2dd8954d5f289ea4')
    require(line('hash-object', '-t', 'commit', '--stdin', data=raw) == HEAD)
    patch = git(*DIFF, PARENT, HEAD_TREE)
    require(sha(patch) == CHANGE)
    git('apply', '--check', '--index', '-', data=patch)
    git('apply', '--index', '-', data=patch)
    require(line('write-tree') == TREE and git(*DIFF, BASE, TREE) == patch)
    require(line('diff', '--name-only', BASE, TREE) == TEST)
    for old, new in ((PARENT, BASE), (HEAD_TREE, TREE)):
        require(sha(git(*DIFF, old, new)) == DRIFT)


def verify_source():
    require(line('rev-parse', 'HEAD') == BASE and line('write-tree') == TREE)
    git('diff', '--quiet', '--no-ext-diff', '--no-textconv', '--')
    for path, digest in LOCKS.items():
        require(sha(regular(path)) == digest)
    files = sorted(str(p) for p in DOMAIN.rglob('test_*.py'))
    require(len(files) == 26 and set(SIX).issubset(files) and TEST in files)
    rows = {f: f'{sha(regular(f))}  {f}\n'.encode() for f in files}
    require(sha(b''.join(rows.values())) == '6a06c9cc11730286c4441efad12ba4ff850f62ce9d8626f4032d8b8b9cde7a30')
    require(sha(b''.join(rows[f] for f in SIX)) == '54c25bf309c7563670ea2c0ad7cb21cdaa12f90050a92b0d3dcb17cd72878184')
    return set(files)


def fingerprint():
    return tuple(sha(p.read_bytes()) for p in (PY, MODULE, STAMP))


ORIGIN = '''
import json, pytest, runpy, sys
from importlib.metadata import version
from pathlib import Path
from mobe._core import actors
from mobe.core.domain.cells.kinds.user.user_key.storage import database
root = Path.cwd()
assert sys.version_info[:2] == (3, 12) and pytest.__version__ == '9.0.3'
assert version('filelock') == '4.3.0' and version('PyYAML') == '6.0.5'
assert Path(sys.prefix) == root / '.venv'
assert Path(pytest.__file__).resolve().is_relative_to(root / '.venv')
assert Path(database.__file__).resolve() == root / 'src/mobe/core/domain/cells/kinds/user/user_key/storage/database.py'
assert Path(actors.__file__).resolve() == root / 'src/mobe/_core/actors.abi3.so'
assert actors.ENGINE_ABI_VERSION == actors.transport.TRANSPORT_ABI_VERSION == 1
assert runpy.run_path('src/mobe/cli/packaging/native_engine.py')['verify_editable'](root)
stamp = json.loads(Path(actors.__file__).with_name('actors.stamp.json').read_bytes())
assert stamp['features'] == 'extension-module' and stamp['profile'] == 'release'
assert stamp['source_sha256'] == '7a14519663f3d7bc423528c0c95e89be78764c638434dcf01a81f22bb458dcd6'
'''


def suite():
    require(run(['uv', '--version'], capture=True).split()[:2] == [b'uv', b'0.11.7'])
    require(not PY.exists() and not MODULE.exists() and not STAMP.exists())
    run(['uv', 'sync', '--locked', '--python', '3.12', '--extra', 'test'], 300)
    run(['rustup', 'toolchain', 'install', '1.93.1', '--profile', 'minimal'], 180)
    run(['bash', 'scripts/build/build_native_engine.sh'], 900)
    baseline = fingerprint()
    root = BOX / 's'
    root.mkdir(mode=0o700)
    env = dict(PATH=f'{PY.parent}:/usr/bin:/bin', LANG='C.UTF-8', TZ='UTC', NO_COLOR='1',
               PYTHONHASHSEED='0', MOBE_BIN=str(PY.parent / 'mobe'))
    for key in ('HOME', 'TMPDIR', 'MOBE_HOME', 'HARNESS_STATE_DIR', 'XDG_RUNTIME_DIR',
                'XDG_CONFIG_HOME', 'XDG_CACHE_HOME', 'XDG_DATA_HOME', 'XDG_STATE_HOME'):
        (root / key).mkdir(mode=0o700)
        env[key] = str(root / key)
    env.update(TMP=env['TMPDIR'], TEMP=env['TMPDIR'], MOBE_TEST_TMP_ROOT=env['TMPDIR'])
    python = [str(PY), '-I', '-B']
    run([*python, '-c', ORIGIN], 60, env=env)
    verify_source()
    require(fingerprint() == baseline)
    report = root / 'report.xml'
    require(not os.path.lexists(report))
    run([*python, '-m', 'pytest', '-q', '-p', 'no:cacheprovider', '--no-showlocals',
         '--tb=short', '--color=no', '-o', 'junit_family=xunit1', '-o', 'junit_logging=no',
         '-o', 'strict_xfail=true', f'--basetemp={root}/bt', f'--junitxml={report}', str(DOMAIN)], 600, env=env)
    require(fingerprint() == baseline)
    return report


def counts(report, files):
    require(report.resolve() == report)
    with os.fdopen(os.open(report, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), 'rb') as stream:
        info = os.fstat(stream.fileno())
        require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and info.st_uid == os.getuid())
        require(info.st_mode & 0o077 == 0 and 0 < info.st_size <= 16777216)
        raw = stream.read(16777217)
        require(info.st_ctime_ns == os.fstat(stream.fileno()).st_ctime_ns)
    require(len(raw) == info.st_size and b'<!' not in raw and b'\0' not in raw)
    doc = ET.fromstring(raw.decode('utf-8'))
    require(doc.tag == 'testsuites' and len(doc) == 1)
    group = doc[0]
    require(group.tag == 'testsuite' and len(group) == 623)
    for key, value in dict(tests=623, failures=0, errors=0, skipped=0).items():
        require(group.get(key) == str(value))
    ids = set()
    for case in group:
        name = case.attrib['name']
        file = case.attrib['file']
        require(case.tag == 'testcase' and name and file in files and (file, name) not in ids)
        ids.add((file, name))
        require(len(case) == 0 or (len(case) == 1 and case[0].tag == 'properties' and 0 < len(case[0]) <= 11))
        props = {}
        for prop in case.findall('properties/*'):
            require(prop.tag == 'property' and len(prop) == 0 and prop.attrib['name'] not in props)
            props[prop.attrib['name']] = prop.attrib['value']
        # 模块收尾时允许现有引擎守卫附加的单项属性，不导出其内容。
        props.pop('engine_close', None)
        if (file, name) != (TEST, CASE):
            require(not props)
            continue
        require(case.attrib['classname'] == TEST[:-3].replace('/', '.'))
        require(len(props) == 10 and props['signing_rows'] == '257' and props['filling_secure_delete'] == '1')
        require(all(props[key] == 'True' for key in ('same_file_before_revocation', 'same_file_after_revocation',
                                                      'revocation_committed')))
        before, after = map(int, props['database_pages_before_and_after_filling'].split('->'))
        require(0 < before < after and 1 < int(props['target_leaf_cells']) <= 257)
        size, total = int(props['page_size']), int(props['signing_subject_bytes'])
        require(size > 0 and total > 0)
        leaves = props['signing_leaf_pages']
        if leaves == 'unavailable':
            require(after - before >= 2 and total > 2 * size)
        else:
            require(1 < int(leaves) <= after)
    totals = Counter(file for file, _ in ids)
    require(set(totals) == files and totals[TEST] == 10 and (TEST, CASE) in ids)
    require(all(totals[f] == n for f, n in SIX.items()))
    return (f'valid=true checkout=1 candidate=1 locks=1 native=1 files={len(totals)} tests={len(ids)} '
            f'passed={len(ids)} failures=0 errors=0 skipped=0 rc=0 target=1 revoked={totals[TEST]} '
            f'six={sum(totals[f] for f in SIX)} existing={totals[next(iter(SIX))]} hardlink=1 committed=1')


def main():
    signals = (signal.SIGTERM, signal.SIGINT, signal.SIGHUP)
    for sig in signals:
        signal.signal(sig, request_stop)
    remaining()
    os.umask(0o077)
    require(BOX.is_absolute() and BOX.resolve() == BOX and BOX.stat().st_mode & 0o777 == 0o700)
    project()
    files = verify_source()
    result = counts(suite(), files)
    require(verify_source() == files)
    verify_remote()
    for sig in signals:
        signal.signal(sig, signal.SIG_DFL)
    remaining()
    print(result)


if __name__ == '__main__':
    try:
        main()
    except Exception:
        sys.exit(125)
