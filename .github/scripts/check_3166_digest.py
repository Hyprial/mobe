"""仅在托管虚机内核验历史合成提交。标准流由工作流隔离。"""

import hashlib
import os
from pathlib import Path
import re
import signal
import stat
import subprocess
import sys
from tempfile import TemporaryFile
import time
import xml.etree.ElementTree as ET

BASE = '60c73c5adbb5229e0d2f97fef5d81cd86f418d56'
HEAD = '3417efb0a9a04ca00c80243067dbd8caee6ce2fe'
MERGE = '6e22f3277e1019e821e93c37d7d4b0fb62f1399b'
TREE = '1442da0937d098455e598b9270b708a7a89f1ffd'
NEG = '33f086cd42dd3a5b633a481994c55aeb71f49fc8'
DEV = '6430c148c42683c4599977627f1aea66a7d3367c'
LIVE = '962c32e191b242c454bcb979c2c4b4d9f63f9368'
LIVE_NEG = 'd65e4d177bf4c07b4d026ab6cda49350cac72b41'
CHANGE = 'ed9dd865a7345823bce4a4b6269864cbfbd7024212f9f25ba08609a20d1f4c30'
DRIFT = '36fb85b4ebd1dd76a1cd90308df56b6cd0a96f9a85d5fcb7d91796f86656a8ad'
PATCH = '065c66848658c9865b8fe99a1acd2bec3d984f9466dc65ddd71f145e3b4d8a61'
BAD = '2e2b5c59860cdb91d55fee77f67106e1cbf1281ce900c44030250156a786220d'
ADAPTER = 'src/mobe/core/edge/adapters/storage/impl/routine_journal.py'
PORT = 'src/mobe/core/runtime/ports/routine_journal/__init__.py'
TEST = 'tests/biz/routines/journal/test_routine_journal.py'
CASE = 'test_update_rejects_mismatched_identity[digest]'
FILES = {
    'src/mobe/core/edge/adapters/storage/impl/__init__.py': 'e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855',
    ADAPTER: '4db3673ed8022aa71925e364a6ddf8ee78f50edb7ea7172227ebb9a18bae89b3',
    PORT: '93198651507e9aabfb027e1039915ba91dad673b91031aab9a1af703eafbb41a',
    'tests/biz/routines/journal/__init__.py': 'aa1d44574701f024dfd88fc5d2756f5bfe95f2246dca8b8557f16b6fab22432c',
    TEST: '6f87a58409ef08507a3aeaa177e9e920896e9edf0562a08548af83d2d862022d',
    'tests/integration/native_harnesses/resident_metadata/native_origins_b_h.py': '0677654c303b05f3cd1beb6c92d5ce5dfa2deb847368ad441691e6b71629d2dc',
}
ROOT = Path.cwd()
BOX = Path(sys.argv[1])
PY = ROOT / '.venv/bin/python'
MODULE = ROOT / 'src/mobe/_core/actors.abi3.so'
STAMP = MODULE.with_name('actors.stamp.json')
DIFF = ('diff', '--binary', '--full-index', '--no-renames', '--no-ext-diff', '--no-textconv',
        '--diff-algorithm=myers', '--src-prefix=a/', '--dst-prefix=b/')


def require(ok):
    if not ok:
        raise ValueError('invalid')


def sha(data):
    return hashlib.sha256(data).hexdigest()


# 与托管 Linux 的 /proc/uptime 共用启动时钟。最后 60 秒不准再开子组。
WORK_UNTIL = int(sys.argv[2]) - 60
STOPPED = False


def clock() -> float:
    if sys.platform != 'linux':
        raise RuntimeError('Linux required')
    return time.clock_gettime(time.CLOCK_BOOTTIME)


def request_stop(_signum=None, _frame=None):
    # 只锁存，避免在 Popen 返回前或回收中途抛出异步异常。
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
    # poll 同时回收直子。即使组长已退出，仍须确认整个原组消失。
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


def run(args, seconds=45, *, data=None, env=None, capture=False, test=False):
    deadline = min(WORK_UNTIL, clock() + seconds)
    remaining(deadline)
    # Git 输入及捕获结果走私有临时文件，短等待不依赖管道 EOF。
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
        require(test or child.returncode == 0)
        dst.seek(0)
        out = dst.read() if capture else b''
        remaining(deadline)
        return child.returncode, out


def git(*args, data=None, index=None):
    env = os.environ.copy()
    if index is not None:
        env['GIT_INDEX_FILE'] = str(index)
    return run(['git', *args], env=env, data=data, capture=True)[1]


def line(*args, **kw):
    return git(*args, **kw).decode('ascii').strip()


def verify_remote():
    refs = {'refs/heads/dev': DEV, 'refs/heads/refactor/line-d-3082': HEAD,
            'refs/pull/3166/head': HEAD, 'refs/pull/3166/merge': MERGE}
    rows = line('ls-remote', '--refs', 'origin', *refs).splitlines()
    require(sorted(rows) == sorted(f'{value}\t{ref}' for ref, value in refs.items()))


def verify_tree(expected):
    require(line('rev-parse', 'HEAD') == MERGE and line('write-tree') == expected)
    git('diff', '--quiet', '--no-ext-diff', '--no-textconv', '--')
    for name, digest in FILES.items():
        p = Path(name)
        require(stat.S_ISREG(p.lstat().st_mode))
        require(sha(p.read_bytes()) == (BAD if name == ADAPTER and expected == NEG else digest))


def verify_inputs():
    require(line('rev-parse', '--is-shallow-repository') == 'false')
    require(line('show', '-s', '--format=%H %T %P', 'HEAD') == f'{MERGE} {TREE} {BASE} {HEAD}')
    require(line('rev-parse', f'{HEAD}^{{tree}}') == '20243e0dc81ca3b0e9cb5cf8d87ae51fbad46ead')
    require(line('rev-parse', f'{BASE}^{{tree}}') == '10903a77fdb07e2b3466f8db7b688d1c2fca624f')
    require(line('rev-parse', f'{DEV}^{{tree}}') == 'd4b4d2e0628e377439d8da94ced1320bca73a615')
    require(not git('status', '--porcelain', '--ignored'))
    verify_remote()
    verify_tree(TREE)
    for base, tree in ((BASE, TREE), (DEV, LIVE)):
        require(line('merge-tree', '--write-tree', base, HEAD) == tree)
        require(sha(git(*DIFF, base, tree)) == CHANGE)
        require(line('diff', '--name-only', base, tree).splitlines() == list(FILES))
        for name, digest in FILES.items():
            require(sha(git('show', f'{tree}:{name}')) == digest)
    for old, new in ((BASE, DEV), (TREE, LIVE)):
        require(sha(git(*DIFF, old, new)) == DRIFT)
        require(len(git('diff', '--name-only', '-z', old, new).split(b'\0')) == 46)


def negative_patch():
    original = Path(ADAPTER).read_bytes()
    condition = (b'"version=version+1 WHERE operation_id=? AND request_digest=? "\n'
                 b'                "AND version=?",')
    binding = b'operation_id, request_digest, expected_version,'
    require(original.count(condition) == original.count(binding) == 1)
    changed = original.replace(condition, b'"version=version+1 WHERE operation_id=? AND version=?",')
    changed = changed.replace(binding, b'operation_id, expected_version,')
    require(sha(changed) == BAD)
    blob = line('hash-object', '-w', '--stdin', data=changed)
    require(blob == 'd30dc6dbac97b815d2bebfc64d83b2b7614f5d46')
    index = BOX / 'projection.index'
    git('read-tree', TREE, index=index)
    git('update-index', '--cacheinfo', f'100644,{blob},{ADAPTER}', index=index)
    require(line('write-tree', index=index) == NEG)
    patch = git(*DIFF, TREE, NEG)
    require(sha(patch) == PATCH)
    # 只在临时索引证明当前基线投影，不将其检出为测试候选。
    git('read-tree', LIVE, index=index)
    git('apply', '--cached', '-', data=patch, index=index)
    require(line('write-tree', index=index) == LIVE_NEG)
    git('apply', '--cached', '--reverse', '-', data=patch, index=index)
    require(line('write-tree', index=index) == LIVE)
    return patch


def build():
    require(run(['uv', '--version'], capture=True)[1].split()[:2] == [b'uv', b'0.11.7'])
    require(not PY.exists() and not MODULE.exists() and not STAMP.exists())
    run(['uv', 'sync', '--locked', '--python', '3.12', '--extra', 'test'], 300)
    run(['rustup', 'toolchain', 'install', '1.93.1', '--profile', 'minimal'], 180)
    run(['bash', 'scripts/build/build_native_engine.sh'], 900)
    return fingerprint()


def fingerprint():
    return tuple(sha(p.read_bytes()) for p in (PY, MODULE, STAMP, Path('uv.lock')))


ORIGIN = '''
import json, pytest, runpy, sys
from pathlib import Path
from mobe._core import actors
from mobe.core.edge.adapters.storage.impl import routine_journal as adapter
from mobe.core.runtime.ports import routine_journal as port
root = Path.cwd()
assert sys.version_info[:2] == (3, 12) and pytest.__version__ == '8.4.2'
assert Path(sys.prefix) == root / '.venv'
assert Path(pytest.__file__).resolve().is_relative_to(root / '.venv')
for module, rel in zip((adapter, port, actors), sys.argv[1:], strict=True):
    assert Path(module.__file__).resolve() == root / rel
assert actors.ENGINE_ABI_VERSION == actors.transport.TRANSPORT_ABI_VERSION == 1
assert runpy.run_path('src/mobe/cli/packaging/native_engine.py')['verify_editable'](root)
stamp = json.loads(Path(actors.__file__).with_name('actors.stamp.json').read_bytes())
assert stamp['features'] == 'extension-module' and stamp['profile'] == 'release'
assert stamp['source_sha256'] == '7a14519663f3d7bc423528c0c95e89be78764c638434dcf01a81f22bb458dcd6'
'''


def phase(folder, tree, fingerprint_before):
    verify_tree(tree)
    require(fingerprint() == fingerprint_before)
    root = BOX / folder
    root.mkdir(mode=0o700)
    env = dict(PATH=f'{PY.parent}:/usr/bin:/bin', LANG='C.UTF-8', TZ='UTC', NO_COLOR='1',
               PYTHONHASHSEED='0', MOBE_BIN=str(PY.parent / 'mobe'))
    for key in ('HOME', 'TMPDIR', 'MOBE_HOME', 'HARNESS_STATE_DIR', 'XDG_RUNTIME_DIR',
                'XDG_CONFIG_HOME', 'XDG_CACHE_HOME', 'XDG_DATA_HOME', 'XDG_STATE_HOME'):
        (root / key).mkdir(mode=0o700)
        env[key] = str(root / key)
    env.update(TMP=env['TMPDIR'], TEMP=env['TMPDIR'], MOBE_TEST_TMP_ROOT=env['TMPDIR'])
    python = [str(PY), '-B', '-X', f'pycache_prefix={root}/pyc']
    run([*python, '-c', ORIGIN, ADAPTER, PORT, str(MODULE.relative_to(ROOT))], 60, env=env)
    report = root / 'report.xml'
    require(not os.path.lexists(report))
    rc, _ = run([*python, '-m', 'pytest', '-q', '-p', 'no:cacheprovider', '--no-showlocals',
                 '--tb=short', '--color=no', '-o', 'junit_family=xunit1', '-o', 'junit_logging=no',
                 '-o', 'xfail_strict=true', f'--basetemp={root}/bt', f'--junitxml={report}',
                 f'{TEST}::{CASE}'], 180, env=env, test=True)
    verify_tree(tree)
    require(fingerprint() == fingerprint_before)
    return rc, report


def counts(result, red):
    rc, report = result
    require(rc == int(red))
    with os.fdopen(os.open(report, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), 'rb') as stream:
        info = os.fstat(stream.fileno())
        require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and info.st_uid == os.getuid())
        require(0 < info.st_size <= 262144)
        raw = stream.read(262145)
    require(len(raw) == info.st_size and b'<!' not in raw and b'\0' not in raw)
    suites = ET.fromstring(raw.decode('utf-8'))
    require(suites.tag == 'testsuites' and len(suites) == 1)
    suite = suites[0]
    require(suite.tag == 'testsuite' and len(suite) == 1)
    case = suite[0]
    require(case.tag == 'testcase' and case.get('name') == CASE and case.get('file') == TEST)
    require(case.get('classname') == TEST[:-3].replace('/', '.'))
    require(all(e.tag in ('properties', 'failure') for e in case))
    require(all(e.tag in ('testsuites', 'testsuite', 'testcase', 'properties', 'property', 'failure')
                for e in suites.iter()))
    failures = list(suites.iter('failure'))
    require(len(list(suites.iter('testcase'))) == 1 and len(failures) == int(red))
    require(len(case.findall('failure')) == len(failures))
    for key, value in dict(tests=1, failures=len(failures), errors=0, skipped=0).items():
        require(suite.get(key) == str(value))
    if red:
        failure = failures[0]
        trace = failure.text or ''
        message = failure.get('message', '').splitlines()[0].strip()
        require(message.removeprefix('AssertionError: ') == 'assert 1 is None')
        pattern = (r'^' + re.escape(TEST) + r':190: in test_update_rejects_mismatched_identity\n'
                   r'[ \t]*assert _update\(journal, \*\*mismatch\) is None\n'
                   r'E[ \t]+(?:AssertionError: )?assert 1 is None$')
        require(re.search(pattern, trace, flags=re.MULTILINE) is not None)
        require(len(re.findall(r'(?m)^E[ \t]+(?:AssertionError: )?assert ', trace)) == 1)
    prefix = 'red' if red else 'green'
    return {f'{prefix}_tests': int(suite.attrib['tests']), f'{prefix}_passed': 1 - len(failures),
            f'{prefix}_failures': len(failures), f'{prefix}_errors': int(suite.attrib['errors']),
            f'{prefix}_skipped': int(suite.attrib['skipped']), f'{prefix}_exit{rc}': 1}


def main():
    signals = (signal.SIGTERM, signal.SIGINT, signal.SIGHUP)
    for sig in signals:
        signal.signal(sig, request_stop)
    remaining()
    os.umask(0o077)
    require(BOX.is_absolute() and BOX.stat().st_mode & 0o777 == 0o700)
    verify_inputs()
    patch = negative_patch()
    baseline = build()
    verify_tree(TREE)
    git('apply', '--check', '--index', '-', data=patch)
    git('apply', '--index', '-', data=patch)
    try:
        red = phase('a', NEG, baseline)
    finally:
        if not STOPPED:
            verify_tree(NEG)
            git('apply', '--reverse', '--check', '--index', '-', data=patch)
            git('apply', '--reverse', '--index', '-', data=patch)
            verify_tree(TREE)
            git('diff', '--quiet', MERGE, '--')
    remaining()
    fields = {'checkout': 1, 'drift_checks': 1}
    fields.update(counts(red, True))
    fields.update(digest_failure=fields['red_failures'], restored=1)
    fields.update(counts(phase('b', TREE, baseline), False))
    verify_remote()
    for sig in signals:
        signal.signal(sig, signal.SIG_DFL)
    remaining()
    print(' '.join(f'{key}={value}' for key, value in fields.items()))


if __name__ == '__main__':
    main()
