"""Publish only separately reviewed copy, using the reviewer's local GitHub login."""

import argparse
import json
import os
import re
import secrets
import subprocess
import unicodedata
from pathlib import Path

from . import sync
from .sync import RISK

TARGET = f"repos/{sync.PUBLIC_REPO}/issues"


def gh(path, body=None):
    sync.require_public_repository()
    args = ["gh", "api", "--hostname", "github.com", path]
    if body is not None:
        args += ["--input", "-"]
    return json.loads(
        subprocess.check_output(args, input=json.dumps(body).encode() if body else None, stderr=subprocess.PIPE)
    )


def payload(key, title, body):
    if not re.fullmatch(r"FB-[a-zA-Z0-9-]{1,40}", key):
        raise ValueError("Invalid feedback key")
    text = unicodedata.normalize("NFKC", title + "\n" + body)
    if (
        not title.strip()
        or not body.strip()
        or len(title) > 140
        or len(body) > 5000
        or RISK.search(text)
        or any(unicodedata.category(c) == "Cf" for c in text)
        or any(c in text for c in "<>")
    ):
        raise ValueError("Check reviewed copy")
    marker = secrets.token_hex(12)
    return {"title": title, "body": body + "\n\n<!-- mobe-report:" + marker + " -->"}


def publish(key, title, body, folder=None):
    data = payload(key, title, body)
    if folder is None:
        folder = Path.home() / '.local' / 'state' / 'mobe-feedback' / 'approved'
    path = Path(folder) / key
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    try:
        with path.open("x") as out:
            json.dump(data, out)
    except FileExistsError:
        raise RuntimeError(
            "Already attempted. Check the issue and link its number instead."
        )
    issue = gh(TARGET, data)
    path.with_suffix(".result").write_text(str(issue["number"]))
    return issue


def main():
    if os.environ.get("GITHUB_ACTIONS") == "true":
        raise SystemExit("FEEDBACK_LOCAL_APPROVAL_REQUIRED")
    parser = argparse.ArgumentParser()
    parser.add_argument("key")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--existing", type=int)
    group.add_argument(
        "--reviewed", type=Path, help="Reviewed JSON with title and body"
    )
    parser.add_argument("--approve", action="store_true")
    args = parser.parse_args()
    if not re.fullmatch("FB-[a-f0-9]{20}", args.key):
        parser.error("Use the generated feedback key")
    from .phase3 import preflight, reviewed_decisions, reviewed_snapshot
    from .phase3_cloud import PhaseCloud

    pending = None
    if args.reviewed:
        copy = json.loads(args.reviewed.read_text())
        title, body = copy["title"], copy["body"]
        payload(args.key, title, body)
        if not args.approve:
            return
        api = PhaseCloud(sync.Cloud())
        state = reviewed_snapshot(api)
        pending = sync.validate_pending(state.records, args.key)
        preflight(state, new_feedback=pending[1])
        issue = publish(args.key, title, body)
    else:
        issue = gh(TARGET + "/" + str(args.existing))
        api = PhaseCloud(sync.Cloud()) if args.approve else None
        if api is not None:
            matches = [(rid, row) for rid, row in api.feedback_records() if sync.cell(row.get(sync.KEY)) == args.key]
            if len(matches) != 1:
                raise sync.Failure("Missing or ambiguous review")
            pending = matches[0]
    number, issue_id = issue.get("number"), issue.get("id")
    if (type(number) is not int or number < 1 or type(issue_id) is not int or issue_id < 1
            or "pull_request" in issue or issue.get("html_url") != sync.DEST + str(number)
            or (args.existing is not None and number != args.existing)):
        parser.error("Expected a mobe issue")
    print("Reviewed issue:", number)
    if api is not None and pending is not None:
        rid, row = pending
        reviewed_decisions(api, {rid: number}, check=False, expected_link=(rid, row, number, issue_id))


if __name__ == "__main__":
    try:
        main()
    except Exception:
        raise SystemExit("FEEDBACK_LOCAL_APPROVAL_ERROR") from None
