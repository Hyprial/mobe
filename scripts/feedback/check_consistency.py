"""Read-only consistency report between the public mobe repository and the feedback table."""

import json
from datetime import datetime, timezone
from pathlib import Path

from . import sync as s
from .sync import FailureCode

TOTALS = ("issues_total", "records_total")
PREFIXES = ("FB-", s.GH_PREFIX)
STRICT_PREFIXES = ("8_", "9_", "10_")
PHASE3_INFORMATIONAL = ("8_pm_known_pending", "8_pm_multi_row_conflicts", "9_human_override")


def empty_report():
    return {
        "1_issues_without_record": [],
        "1_issues_with_multiple_records": [],
        "2_records_without_link_awaiting_review": [],
        "2_records_without_link_other": [],
        "2_links_to_deleted": [],
        "2_links_to_staging_mapped": [],
        "2_links_to_staging_unmapped": [],
        "2_dangling_links": [],
        "3_key_mismatches": [],
        "4_state_mismatches": [],
        "5_title_mismatches": [],
        "6_issues_missing_from_board": [],
        "6_board_item_mismatches": [],
        "7_duplicate_keys": [],
    }


def scan(records, issues, board, plan, *, states=None, new=(), changed=None):
    from .phase3 import _changed_after, _timestamp

    by_id = {issue["id"]: issue for issue in issues}
    by_number = {issue["number"]: issue for issue in issues}
    old_ids = {value[1] for value in plan.values() if value[1]}
    report = empty_report()
    keys, linked = {}, {}
    for rid, row in records:
        key = s.cell(row.get(s.KEY))
        if key:
            keys[key] = keys.get(key, 0) + 1
        url = s.cell(row.get(s.URL))
        num = s.cell(row.get(s.NUM))
        item = s.cell(row.get(s.ITEM))
        num_id = int(num) if num.isdigit() else None
        ref = s.issue_ref(url)
        planned_state = (states or {}).get(rid)
        if planned_state and planned_state[1] != url:
            report["3_key_mismatches"].append(key)
        issue = None
        if ref and ref[0] == "mobe":
            issue = by_number.get(ref[1])
        if issue is None and num_id is not None:
            issue = by_id.get(num_id)
        if issue is None:
            if ref in new:
                continue
            if ref and ref[0] == "mobe" and s.cell(row.get(s.GH_STATE)) == "已删除":
                report["2_links_to_deleted"].append(key or rid)
            elif ref and ref[0] == "mobe-feedback":
                mapped = num_id in old_ids or key in plan
                bucket = (
                    "2_links_to_staging_mapped"
                    if mapped
                    else "2_links_to_staging_unmapped"
                )
                report[bucket].append(key or rid)
            elif ref or num_id is not None:
                report["2_dangling_links"].append(key or rid)
            else:
                awaiting = key.startswith("FB-") and s.cell(
                    row.get(s.STATUS)
                ) in ("需人工检查", "待同步", "")
                report[
                    "2_records_without_link_awaiting_review"
                    if awaiting
                    else "2_records_without_link_other"
                ].append(key or rid)
            continue
        linked.setdefault(issue["id"], []).append(key or rid)
        if ref and ref[0] == "mobe-feedback":
            report["3_key_mismatches"].append(f"{key}#{issue['number']}:staging-url")
        elif num_id is not None and num_id != issue["id"]:
            report["3_key_mismatches"].append(f"{key}#{issue['number']}:id")
        elif num_id is None:
            report["3_key_mismatches"].append(f"{key}#{issue['number']}:missing-id")
        latest = (changed or {}).get(issue["number"], {})
        latest_state = s.state_value(latest.get("state"), latest.get("state_reason"))
        expected, _, version = planned_state or (None, None, None)
        if states is None:
            expected = s.state_value(issue.get("state"), issue.get("state_reason", issue.get("stateReason")))
        guarded = item and s.cell(row.get(s.STATUS)) == "已加入看板" and ref and ref[0] == "mobe"
        if expected is not None and (states is not None or guarded):
            actual = s.cell(row.get(s.GH_STATE))
            if actual != expected:
                if actual and actual == latest_state and version and _changed_after(latest, _timestamp(version)):
                    report.setdefault("deferred_legacy", []).append(str(issue["number"]))
                else:
                    report["4_state_mismatches"].append(
                        f"{key}#{issue['number']}:{actual or 'empty'}!={expected}@{issue.get('updated_at')}"
                    )
        title = s.cell(row.get(s.PUBLIC[0]))
        if key.startswith(s.GH_PREFIX) and title != issue["title"]:
            version = issue.get("updated_at")
            newer = title and title == latest.get("title") and version and _changed_after(latest, _timestamp(version))
            bucket = "deferred_legacy" if newer else "5_title_mismatches"
            report.setdefault(bucket, []).append(str(issue["number"]))
        expected_item = board.get(issue["html_url"])
        if expected_item and item != expected_item:
            report["6_board_item_mismatches"].append(str(issue["number"]))
    for issue in issues:
        count = len(linked.get(issue["id"], []))
        if count == 0:
            report["1_issues_without_record"].append(str(issue["number"]))
        elif count > 1:
            report["1_issues_with_multiple_records"].append(str(issue["number"]))
    report["6_issues_missing_from_board"] = [
        str(issue["number"])
        for issue in issues
        if issue["html_url"] not in board
    ]
    report["7_duplicate_keys"] = sorted(
        key for key, count in keys.items() if count > 1
    )
    return report, keys


def build(records, issues, board, plan, *, states=None, new=(), changed=None):
    report, keys = scan(records, issues, board, plan, states=states, new=new, changed=changed)
    counts = {"issues_total": len(issues), "records_total": len(records)}
    counts.update({name: len(items) for name, items in report.items()})
    prefixes = {
        prefix: sum(1 for key in keys if key.startswith(prefix)) for prefix in PREFIXES
    }
    prefixes["other"] = sum(
        1 for key in keys if not any(key.startswith(prefix) for prefix in PREFIXES)
    )
    return {
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "counts": counts,
        "prefix_counts": prefixes,
        "lists": report,
    }


def regressions(now, baseline):
    exempt = {
        "1_issues_with_multiple_records",
        "2_records_without_link_awaiting_review",
        "2_records_without_link_other",
    }
    out = []
    for name, count in now["counts"].items():
        if name in TOTALS or name in exempt or name in PHASE3_INFORMATIONAL:
            continue
        allowed = (
            0 if name.startswith(STRICT_PREFIXES) else baseline.get("counts", {}).get(name)
        )
        if isinstance(allowed, int) and count > allowed:
            out.append(f"{name}: {count} > {allowed}")
    return out


def summary(data):
    lines = ["Consistency report", ""]
    lines += [
        f"- {name}: {count}"
        for name, count in data["counts"].items()
        if name not in TOTALS
    ]
    lines += [f"- {name}: {data['counts'][name]}" for name in TOTALS]
    lines += [f"- {name}: {data['prefix_counts'][name]}" for name in data["prefix_counts"]]
    return "\n".join(lines)


def audit(api, phase_api, *, gate=False, legacy=None, planned=None):
    from . import phase3

    records, current, board = list(api.records()), api.mobe_issues(), api.board_items()
    missing_rows = set()
    if gate:
        if legacy is None or planned is None:
            raise s.Failure(FailureCode.FEEDBACK_AUDIT_SCHEMA_ERROR)
        issues, legacy_states, read_started_at = legacy
        known = {issue["number"] for issue in issues}
        outside = {("mobe", issue["number"]): issue for issue in current if issue["number"] not in known}
        if known - {issue["number"] for issue in current} or any(
            not phase3._changed_after({"created_at": issue.get("created_at")}, read_started_at)
            for issue in outside.values()
        ):
            raise s.Failure(FailureCode.FEEDBACK_CONSISTENCY_REGRESSION)
        states = dict(legacy_states)
        phase_issues = {issue["html_url"]: issue for issue in planned.issues}
        for rid, row in planned.records:
            link = s.cell(row.get(s.URL))
            if link in phase_issues and s.cell(row.get(s.ITEM)) and (rid in planned.repaired_links or rid not in states):
                states[rid] = (s.cell(row.get(s.GH_STATE)) or None, link, phase_issues[link].get("updated_at"))
        missing_rows = states.keys() - {rid for rid, _ in records}
        planned_links = {link for _, link, _ in states.values()}
        scoped = [*issues, *(issue for url, issue in phase_issues.items()
                             if issue["number"] not in known and url in planned_links)]
        changed = {issue["number"]: issue for issue in current if phase3._changed_after(issue, read_started_at)}
        data = build(records, scoped, board, {}, states=states, new=outside, changed=changed)
        data["counts"]["new_since_legacy_plan"] = len(outside)
        if deferred := data["lists"].get("deferred_legacy"):
            print("Deferred feedback changes: " + " ".join(sorted(set(deferred))), flush=True)
    else:
        data = build(records, current, board, {})
    findings = phase3.audit(phase_api, planned, check=not gate)
    if set(findings) != set(phase3.AUDIT_CATEGORIES):
        raise s.Failure(FailureCode.FEEDBACK_AUDIT_SCHEMA_ERROR)
    data["counts"].update({name: len(items) for name, items in findings.items()})
    text = summary(data)
    print(text)
    s.write_step_summary(text)
    if gate:
        baseline = json.loads(Path(__file__).with_name("baseline.json").read_text(encoding="utf-8"))
        if missing_rows or data["counts"]["1_issues_without_record"] or regressions(data, baseline):
            raise s.Failure(FailureCode.FEEDBACK_CONSISTENCY_REGRESSION)
