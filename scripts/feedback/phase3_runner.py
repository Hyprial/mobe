"""Run the feedback reconciler using dedicated app credentials."""

import argparse
import os
import sys

from . import check_consistency, phase3, priority_approval, sync
from .phase3_cloud import PhaseCloud


def run(mode, environ):
    if mode not in {"check", "sync", "review"}:
        raise sync.Failure("FEEDBACK_MODE_INVALID")
    if mode != "check" and (
        environ.get("SYNC_ENABLED") != "true" or environ.get("GITHUB_REF") != "refs/heads/main"
    ):
        raise sync.Failure("FEEDBACK_WRITES_DISABLED")
    cloud = sync.Cloud(check=mode != "sync")
    api = PhaseCloud(cloud)
    if mode == "review":
        priority_approval.write_candidate_review(api)
        return
    check = mode == "check"
    sync.main(cloud, check=check, phase3=True)
    phase3.reconcile(api, check=check, allow_creates=environ.get("PHASE3_PUBLIC_CREATES") == "true")
    check_consistency.audit(cloud, api, gate=not check)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("check", "sync", "review"))
    mode = parser.parse_args(argv).mode
    try:
        run(mode, os.environ)
    except sync.HttpFailure as error:
        codes = [str(value) for value in (error.status, error.code) if type(value) is int]
        print("FEEDBACK_HTTP_ERROR", *codes, file=sys.stderr)
        return 1
    except sync.FeishuFailure as error:
        print("FEISHU_API_ERROR", error.code, file=sys.stderr)
        return 1
    except sync.Failure as error:
        known = {
            "FEEDBACK_MODE_INVALID", "FEEDBACK_WRITES_DISABLED", "FEISHU_APP_CONFIG_MISSING",
            "FEEDBACK_CONFIG_INVALID", "FEISHU_WIKI_TARGET_INVALID", "GITHUB_PROJECT_ACCESS_MISSING",
            "GITHUB_REPOSITORY_ACCESS_MISSING", "GITHUB_GRAPHQL_ERROR", "FEEDBACK_AUDIT_SCHEMA_ERROR",
            "FEEDBACK_CONSISTENCY_REGRESSION", "FEEDBACK_REVIEW_FIELD_INVALID",
            "FEEDBACK_REVIEW_READBACK_MISMATCH",
        }
        reason = str(error)
        print(reason if reason in known else "FEEDBACK_SYNC_ERROR", file=sys.stderr)
        return 1
    except Exception:
        print("FEEDBACK_INTERNAL_ERROR", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
