"""Priority is an approval signal, not permission to publish private form fields."""

import hashlib
import re
import unicodedata
from collections import Counter
from dataclasses import dataclass
from difflib import SequenceMatcher

from . import approve
from . import sync as s

PRIORITIES = ("P0", "P1", "P2")
PRIORITY = "优先级"
DESCRIPTION = s.PUBLIC[0]


@dataclass(frozen=True)
class Publication:
    rid: str
    key: str
    marker: str
    priority: str
    description: str
    payload: dict | None
    existing: dict | None


@dataclass(frozen=True)
class ApprovalPlan:
    jobs: list[Publication]
    flags: dict[str, str]
    summary: dict[str, int]


def description_digest(description):
    return hashlib.sha256(description.encode()).hexdigest()


def stable_marker(key):
    return "<!-- mobe-auto-report:" + hashlib.sha256(key.encode()).hexdigest()[:32] + " -->"


def sanitized_copy(key, description, marker):
    title = " ".join(description.split())[:140].strip()
    data = approve.payload(key, title, description)
    data["body"] = description + "\n\n" + marker
    return data


def plan(records, issues, *, only=None):
    keys = Counter(s.cell(row.get(s.KEY)) or s.generated_feedback_key(rid) for rid, row in records)
    existing = {}
    for issue in issues:
        body = issue.get("body") or ""
        for marker in set(re.findall(r"(?m)^<!-- mobe-auto-report:[a-f0-9]{32} -->$", body)):
            existing.setdefault(marker, []).append(issue)
    jobs, flags = [], {}
    candidates = 0
    for rid, row in records:
        if only is not None and rid != only:
            continue
        key = s.cell(row.get(s.KEY)) or s.generated_feedback_key(rid)
        priority = s.cell(row.get(PRIORITY))
        if s.cell(row.get(s.URL)) or not key.startswith("FB-"):
            continue
        marker = stable_marker(key)
        error = s.cell(row.get(s.ERROR))
        claimed = error == s.AUTO_REPORT_CLAIM + marker
        if priority in PRIORITIES:
            candidates += 1
        elif not claimed:
            continue
        if (keys[key] != 1 or s.cell(row.get(s.NUM)) or s.cell(row.get(s.ITEM)) or
                s.cell(row.get(s.STATUS)) not in ("", "待同步", "需人工检查") or
                error not in ("", s.REVIEW, s.AUTO_REPORT_RISK, s.AUTO_REPORT_CLAIM + marker)):
            flags[rid] = "inconsistent_feedback_link_or_review_state"
            continue
        matches = existing.get(marker, [])
        if len(matches) > 1 or (matches and not claimed):
            flags[rid] = "unexpected_or_ambiguous_publication_marker"
            continue
        description = s.cell(row.get(DESCRIPTION))
        if claimed:
            if not matches:
                flags[rid] = "publication_reserved_reconcile_manually"
                continue
            jobs.append(Publication(rid, key, marker, priority, description, None, matches[0]))
            continue
        try:
            data = sanitized_copy(key, description, marker)
        except ValueError:
            flags[rid] = "risk_check"
            continue
        jobs.append(Publication(rid, key, marker, priority, description, data, None))
    return ApprovalPlan(jobs, flags, {"approval.candidates": candidates,
                                     "approval.create": sum(job.existing is None for job in jobs),
                                     "approval.relink": sum(job.existing is not None for job in jobs),
                                     "approval.risk_flagged": sum(reason == "risk_check" for reason in flags.values()),
                                     "approval.other_held": sum(reason != "risk_check" for reason in flags.values())})


def normalize_title(title):
    return "".join(char for char in unicodedata.normalize("NFKC", title).casefold() if char.isalnum())


def candidate_review(records, issues):
    batch = plan(records, issues)
    issue_titles = [(issue, normalize_title(issue["title"])) for issue in issues]
    candidates = []
    for job in batch.jobs:
        if job.payload is None:
            continue
        title = job.payload["title"]
        normalized = normalize_title(title)
        identifier = re.compile(r"(?<![\w-])(?:" + re.escape(job.key) + "|" + re.escape(job.rid) + r")(?![\w-])")
        matches = []
        for issue, issue_title in issue_titles:
            linked = bool(identifier.search(issue.get("body") or ""))
            similarity = SequenceMatcher(None, normalized, issue_title, autojunk=False).ratio()
            if linked or similarity > 0:
                matches.append({"number": issue["number"], "title": issue["title"], "state": issue["state"],
                                "body_reference": linked, "similarity": round(similarity, 3)})
        matches.sort(key=lambda match: (match["body_reference"], match["similarity"]), reverse=True)
        candidates.append({"record_id": job.rid, "title": title, "body_lines": job.description.splitlines()[:2],
                           "matches": [match for match in matches if match["body_reference"]] +
                                      [match for match in matches if not match["body_reference"]][:5]})
    return {"issues_reviewed": dict(Counter(issue["state"] for issue in issues)), "candidates": candidates}


def write_candidate_review(api):
    review = candidate_review(api.feedback_records(), api.issues())
    count = api.save_candidate_reviews(review["candidates"])
    print("Priority approval review records:", count)


def publish(api, jobs, *, denied=()):
    if not jobs:
        return set()
    published = set()
    author = api.approval_author().lower()
    for job in jobs:
        if job.existing is None:
            if job.rid in denied:
                api.release_denied_publication(job)
            api.reserve_publication(job)
            try:
                issue = api.submit_publication(job.payload)
            except s.HttpFailure as failure:
                if failure.status in (401, 403):
                    api.release_denied_publication(job)
                raise
        else:
            issue = job.existing
        number = issue.get("number")
        if (type(number) is not int or number < 1 or type(issue.get("id")) is not int or issue["id"] < 1
                or issue.get("html_url") != s.DEST + str(number)
                or "pull_request" in issue
                or (issue.get("user") or {}).get("login", "").lower() != author
                or job.marker not in (issue.get("body") or "").splitlines()):
            raise s.Failure("Automatic approval issue failed verification; publication remains reserved")
        print(f"Priority approval verified: #{number}", flush=True)
        api.link_publication(job, issue)
        published.add(number)
    return published
