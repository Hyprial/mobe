"""Temporary device directories and synthetic evidence for unit tests only."""

from contextlib import contextmanager, ExitStack
from dataclasses import replace
import json
from pathlib import Path
import secrets
import shutil

from mobe.kernel import listen_local_ipc
from scripts.ci.project_release import catalog, paired


@contextmanager
def provisioned(work, job):
    ident = secrets.token_hex(12)
    root = Path("/tmp").resolve() / f"mobe-lab-{ident}"
    binding = {key: job[key] for key in ("role", "session")}

    def write(folder, **fields):
        scope = folder / "scope.json"
        scope.write_text(json.dumps({**binding, **fields}))
        scope.chmod(0o600)

    root.mkdir(mode=0o700)
    with ExitStack() as stack:
        stack.callback(shutil.rmtree, root)
        scope = work
        for sub in ("device-lab", job["session"], job["role"]):
            scope /= sub
            scope.mkdir(mode=0o700, exist_ok=True)
        write(scope, org="sample", groups=["first", "second"], labId=ident)
        for actor in ["member", "sender"] if job["role"] == "A" else ["member"]:
            folder = root / actor
            folder.mkdir(mode=0o700)
            write(folder, actor=actor)
            (folder / "home").mkdir(mode=0o700)
            (folder / "state").mkdir(mode=0o700)
            listener = listen_local_ipc(folder / "state/daemon.sock", exclusive=True)
            stack.callback(listener.close)
        yield root, scope


def with_adapters(cases):
    return [
        replace(c, pair_test=f"peer-{c.code}.py") if c.code in catalog.PAIRED else c
        for c in cases
    ]


def metadata():
    return {"controller": "c" * 40, "run": "77", "attempt": "1", "catalog": "d" * 64}


def receipts(cases, info):
    def job(role):
        rows = {}
        for case in cases:
            if not case.pair_test:
                continue
            rows[case.code] = {
                "session": paired.session(info, case.code),
                "started": 100 if role == "A" else 110,
                "ended": 200,
                "status": "PASS",
                "checks": dict.fromkeys(case.checks, "PASS"),
                "witness": {
                    "account": "1" * 64,
                    "device": ("2" if role == "A" else "3") * 64,
                    "observation": "4" * 64,
                    **({"phone": "5" * 64} if case.code in paired.WITH_PHONE else {}),
                },
            }
        return {"identity": paired.binding(info, role), "cases": rows}

    return {role: job(role) for role in paired.ROLES}
