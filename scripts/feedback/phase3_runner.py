"""Run the feedback reconciler using dedicated app credentials."""

import argparse
import os
import sys
from contextlib import nullcontext

from . import check_consistency, phase3, priority_approval, sync
from .github_requests import report_check_requests
from .phase3_cloud import PhaseCloud
from .sync import FailureCode


def run(mode, environ):
    if mode not in {"check", "sync", "review"}:
        raise sync.Failure(FailureCode.FEEDBACK_MODE_INVALID)
    if mode != "check" and (
        environ.get("SYNC_ENABLED") != "true" or environ.get("GITHUB_REF") != "refs/heads/dev"
    ):
        raise sync.Failure(FailureCode.FEEDBACK_WRITES_DISABLED)
    cloud = sync.Cloud(check=mode != "sync")
    api = PhaseCloud(cloud)
    if mode == "review":
        priority_approval.write_candidate_review(api)
        return
    check = mode == "check"
    legacy = sync.main(cloud, check=check, phase3=True)
    planned = []
    phase3.reconcile(api, check=check, allow_creates=environ.get("PHASE3_PUBLIC_CREATES") == "true",
                     capture=planned.append)
    check_consistency.audit(cloud, api, gate=not check, legacy=legacy, planned=planned[0])


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("check", "sync", "review"))
    mode = parser.parse_args(argv).mode
    try:
        with report_check_requests() if mode == 'check' else nullcontext():
            run(mode, os.environ)
    except sync.Failure as error:
        code = error.public_code
        label = code.name if isinstance(code, FailureCode) else "FEEDBACK_SYNC_ERROR"
        print(label + error.public_context, file=sys.stderr)
        return 1
    except Exception:
        print("FEEDBACK_INTERNAL_ERROR", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
