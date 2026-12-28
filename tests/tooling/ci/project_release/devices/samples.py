"""Synthetic, in-memory evidence for unit tests only."""

from dataclasses import replace

from scripts.ci.project_release import catalog, paired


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
