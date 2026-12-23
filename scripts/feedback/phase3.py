"""Plan and reconcile Feishu-owned triage and PR-derived development status."""

import json
import os
import re
from collections import Counter, defaultdict
from dataclasses import dataclass, replace
from datetime import datetime, timezone

from . import priority_approval as approval
from . import sync as s
from .sync import FailureCode

STATUS = "Status"
TRIAGE, PRIORITY, VERSION, OWNER = "处理状态", "优先级", "解决版本", "负责人"
PM = (TRIAGE, PRIORITY, VERSION)
PRIORITIES = ("P0", "P1", "P2")
DEV = {"Todo": "待开发", "In progress": "开发中", "Done": "完成"}
NUMBER, TITLE, LINK, DEV_STATUS, PRS = "Issue 编号", "标题", "链接", "开发状态", "关联 PR"
PROGRESS_FIELDS = (TITLE, NUMBER, LINK, s.GH_STATE, DEV_STATUS, PRS, *PM, OWNER)
PM_PENDING_DUPLICATES = frozenset({916, 1053})
STATUS_HOLDS = frozenset({611, 1250, 1254})
CLEARABLE_DONE = frozenset({"automation-done", "reopened-after-human-done"})
HUMAN_OVERRIDE = "9_human_override"
PM_KNOWN_PENDING = "8_pm_known_pending"
PM_MULTI_ROW_CONFLICTS = "8_pm_multi_row_conflicts"
AUDIT_CATEGORIES = (
    "8_pm_field_mismatches", PM_MULTI_ROW_CONFLICTS, PM_KNOWN_PENDING,
    "9_dev_status_mismatches", HUMAN_OVERRIDE, "10_progress_missing", "10_progress_duplicates",
    "10_progress_unexpected", "10_progress_value_mismatches",
)


def parse_issue_refs(body):
    refs = set()
    fence = None
    for line in (body or "").splitlines():
        marker = re.match(r"^[ \t]*(`{3,}|~{3,})(.*)$", line)
        if fence:
            if marker and marker[1][0] == fence[0] and len(marker[1]) >= len(fence) and not marker[2].strip():
                fence = None
            continue
        if marker:
            fence = marker[1]
            continue
        match = re.fullmatch(r"[ \t]*Issue:[ \t]+#([1-9][0-9]{0,9})[ \t]*", line)
        if match:
            refs.add(int(match[1]))
    return refs


def untrusted_reason(pull):
    if pull.get("author_association") in ("OWNER", "MEMBER", "COLLABORATOR"):
        return None
    same = pull.get("same_repository")
    if same is not True:
        return "fork" if same is False else "head-repository-unknown"
    kind = pull.get("author_type")
    if kind == "User":
        return None
    return "bot-author" if kind == "Bot" else "author-type-unknown"


def ignored_open_refs(state, number):
    out = []
    for pr in state.pulls:
        reason = untrusted_reason(pr)
        if reason and pr.get("state") == "open" and number in parse_issue_refs(pr.get("body")):
            out.append((pr["number"], reason))
    return sorted(out)


def trusted_issue_refs(pull):
    if untrusted_reason(pull) is not None:
        return set()
    return parse_issue_refs(pull.get("body"))


def index_prs(pulls):
    out = defaultdict(list)
    for pull in pulls:
        for number in trusted_issue_refs(pull):
            out[number].append(pull)
    return dict(out)


def dev_status(issue, pulls):
    state = str(issue["state"]).lower()
    if state not in ("open", "closed") or any(p["state"] not in ("open", "closed") for p in pulls):
        raise s.Failure(FailureCode.GITHUB_ISSUE_OR_PR_STATE_INVALID, "Unexpected issue or PR state")
    if state == "closed":
        return "Done"
    return "In progress" if any(pr["state"] == "open" or pr.get("merged_at") for pr in pulls) else "Todo"


def normalize_people(value):
    if not isinstance(value, list):
        value = [value] if isinstance(value, dict) else []
    ids = set()
    for one in value:
        if not isinstance(one, dict):
            continue
        ident = one.get("id") or one.get("open_id") or one.get("user_id")
        if isinstance(ident, str) and re.fullmatch(r"[a-zA-Z0-9_-]{1,100}", ident):
            ids.add(ident)
    return tuple(sorted(ids))


def member_map(records):
    candidates = defaultdict(set)
    for _, row in records:
        people = normalize_people(row.get("飞书人员"))
        login = s.cell(row.get("GitHub 登录名")).lower()
        if len(people) == 1 and re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,37}[a-z0-9])?", login):
            candidates[people[0]].add(login)
    return {person: next(iter(logins)) for person, logins in candidates.items() if len(logins) == 1}


def mapped_assignees(value, mapping):
    people = set(normalize_people(value))
    return {mapping[person].lower() for person in people & mapping.keys()}, people - mapping.keys()


def seed_fields(issue, values, schema, members):
    """Initial GH-row values only. Never guess an option or a partial owner set."""
    fields = {}
    for name in PM:
        value = values.get(name)
        options = schema[name]
        if value and (options is None or value in options):
            fields[name] = value if options is None else [value]
    logins = {a['login'].lower() for a in issue.get('assignees') or []}
    by_login = defaultdict(list)
    for ident, login in members.items():
        by_login[login].append(ident)
    if logins and all(len(by_login[login]) == 1 for login in logins):
        fields[OWNER] = [{'id': by_login[login][0]} for login in sorted(logins)]
    return fields


def pm_values(row):
    priority = s.cell(row.get(PRIORITY))
    raw_owner = row.get(OWNER)
    people = normalize_people(raw_owner)
    if raw_owner and (not people or (isinstance(raw_owner, list) and any(
        not normalize_people(person) for person in raw_owner
    ))):
        raise s.Failure(
            FailureCode.FEISHU_OWNER_VALUE_INVALID,
            "Feishu returned a nonempty people cell without stable IDs; refusing assignee updates",
        )
    return {
        TRIAGE: s.cell(row.get(TRIAGE)) or None,
        PRIORITY: priority if priority in PRIORITIES else None,
        VERSION: s.cell(row.get(VERSION)) or None,
        OWNER: people,
    }


def integer(value):
    if type(value) is int or (type(value) is float and value.is_integer()):
        return int(value)
    text = s.cell(value)
    return int(text) if re.fullmatch(r"[0-9]{1,20}", text) else None


def feedback_by_issue(records, issues):
    by_url = {one["html_url"]: one for one in issues}
    linked = defaultdict(list)
    for _, row in records:
        one = by_url.get(s.cell(row.get(s.URL)))
        if (one is not None and one["number"] not in PM_PENDING_DUPLICATES
                and integer(row.get(s.NUM)) == one["id"]):
            linked[one["number"]].append(pm_values(row))
    return linked


def resolve_pm(values):
    """Resolve the highest priority; require agreement on the other fields."""
    if not values:
        return {}, []
    priorities = {one[PRIORITY] for one in values}
    resolved = {PRIORITY: next((priority for priority in PRIORITIES if priority in priorities), None)}
    conflicts = []
    for name in (TRIAGE, VERSION, OWNER):
        choices = {one[name] for one in values}
        if len(choices) == 1:
            resolved[name] = choices.pop()
        else:
            conflicts.append(name)
    return resolved, conflicts


def progress_value(field, value):
    if field == NUMBER:
        return integer(value)
    if field == OWNER:
        return normalize_people(value)
    return s.cell(value) or None


def projection(issue, pulls, status, pm):
    reason = issue.get("state_reason") or issue.get("stateReason") or ""
    desired = {
        NUMBER: issue["number"], TITLE: issue["title"], LINK: issue["html_url"],
        s.GH_STATE: s.state_value(issue["state"].upper(), reason.upper()), DEV_STATUS: DEV[status],
        PRS: ", ".join(f"#{n}" for n in sorted({pr["number"] for pr in pulls})) or None,
    }
    desired.update({name: pm[name] for name in PM if name in pm})
    if OWNER in pm:
        desired[OWNER] = [{"id": ident} for ident in pm[OWNER]] or None
    return desired


def pulls_with_open_refresh(api):
    listed = api.pulls()
    fresh_open = api.open_pulls()
    by_number = {pr["number"]: pr for pr in listed}
    if os.getenv("MODE") == "check":
        for pr in sorted(fresh_open, key=lambda one: one["number"]):
            rest = by_number.get(pr["number"], {})
            print("Open PR associations: " + str(pr["number"])
                  + " rest=" + str(rest.get("author_association"))
                  + " graphql=" + str(pr.get("author_association")), flush=True)
    missing = [pr["number"] for pr in fresh_open if pr["number"] not in by_number]
    if missing:
        read_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
        print(f"Open PR GraphQL refresh at {read_at}: " + " ".join(map(str, missing)), flush=True)
    by_number.update({pr["number"]: pr for pr in fresh_open})
    return [by_number[number] for number in sorted(by_number)]


@dataclass
class Snapshot:
    issues: list
    records: list
    fields: dict
    schema: dict
    items: dict
    prs: dict
    table: str | None
    progress: list
    members: dict
    status_holds: frozenset = STATUS_HOLDS
    deferred_status: frozenset | None = None
    read_started_at: datetime | None = None
    pulls: tuple = ()
    repaired_links: frozenset = frozenset()
    automated_done: frozenset = frozenset()


def snapshot(api, *, records=None, use_members=True, use_pulls=True):
    read_started_at = datetime.now(timezone.utc)
    issues = api.issues()
    table = api.progress_table()
    if table:
        api.validate_progress_schema(table)
    records = api.feedback_records() if records is None else records
    fields, schema, items = api.project_fields(), api.feedback_schema(), api.project_items()
    pulls = tuple(pulls_with_open_refresh(api)) if use_pulls else ()
    state = Snapshot(issues, records, fields, schema, items, index_prs(pulls), table,
                     api.progress_records(table) if table else [], member_map(api.member_records()) if use_members else {},
                     read_started_at=read_started_at, pulls=pulls)
    candidates = {}
    if use_pulls:
        for issue in issues:
            number = issue['number']
            item = state.items.get(issue['html_url'])
            if (number not in STATUS_HOLDS and item and item['values'].get(STATUS) != 'Done'
                    and dev_status(issue, state.prs.get(number, [])) == 'Done'):
                candidates[item['id']] = number
    if candidates:
        state.status_holds |= {candidates[key] for key in api.recent_status_edits(list(candidates))}
    return state


def schema_gaps(state):
    """Check schema before any write; return only additions the planner expects."""
    status = state.fields.get(STATUS) or {}
    if status.get("type") != "SINGLE_SELECT" or not set(DEV) <= status.get("options", {}).keys():
        raise s.Failure(FailureCode.GITHUB_PROJECT_SCHEMA_INVALID, "Project Status is missing development options")
    gaps = Counter()
    for name in PM:
        if name not in state.schema:
            raise s.Failure(FailureCode.FEISHU_PM_SCHEMA_INVALID, "Missing PM field schema: " + name)
        options = state.schema[name]
        field = state.fields.get(name)
        if field is None:
            gaps["schema.project." + name] = 1
        elif field["type"] != ("TEXT" if options is None else "SINGLE_SELECT"):
            raise s.Failure(FailureCode.GITHUB_PROJECT_SCHEMA_INVALID, "Incompatible Project field: " + name)
        elif options:
            gaps["schema.options." + name] = len(set(options) - field["options"].keys())
    if not state.table:
        gaps["schema.progress.table"] = 1
    return gaps


def changes(state, *, numbers=None, use_pm=True, use_dev=True):
    findings = {name: [] for name in AUDIT_CATEGORIES}
    board, assignees, creates, updates, unmapped = [], [], [], {}, {}
    missing_items = []
    rows = defaultdict(list)
    all_numbers = {one["number"] for one in state.issues}
    deleted_numbers = {
        ref[1] for _, row in state.records if s.cell(row.get(s.GH_STATE)) == "已删除"
        if (ref := s.issue_ref(s.cell(row.get(s.URL)))) and ref[0] == "mobe"
    }
    for rid, row in state.progress:
        number = integer(row.get(NUMBER))
        if number not in all_numbers:
            if numbers is not None and number not in numbers:
                continue
            if number in deleted_numbers:
                if (s.cell(row.get(s.GH_STATE)), s.cell(row.get(DEV_STATUS))) != ("已删除", DEV["Done"]):
                    findings["10_progress_value_mismatches"].append(f"{number}:deleted")
                    if use_dev:
                        updates[rid] = {s.GH_STATE: "已删除", DEV_STATUS: DEV["Done"]}
            else:
                findings["10_progress_unexpected"].append(str(number) if number else rid)
            continue
        rows[number].append((rid, row))

    by_issue = feedback_by_issue(state.records, state.issues)
    for issue in sorted(state.issues, key=lambda i: i["number"]):
        number, url = issue["number"], issue["html_url"]
        if numbers is not None and number not in numbers:
            continue
        label = str(number)
        pm, conflicts = resolve_pm(by_issue.get(number, []))
        if number in PM_PENDING_DUPLICATES:
            findings[PM_KNOWN_PENDING].append(label)
        findings[PM_MULTI_ROW_CONFLICTS].extend(f"{label}:{field}" for field in conflicts)
        pulls = state.prs.get(number, [])
        status = dev_status(issue, pulls)
        item = state.items.get(url)
        if not item:
            missing_items.append(issue)
        existing = item["values"] if item else {}
        held = number in state.status_holds
        board_status = "Done" if state.deferred_status and number in state.deferred_status else status
        if held:
            findings[HUMAN_OVERRIDE].append(label)
        elif use_dev and existing.get(STATUS) != board_status:
            board.append((url, STATUS, board_status))
            findings["9_dev_status_mismatches"].append(label)
            if numbers is None and existing.get(STATUS) == "In progress" and board_status == "Todo":
                ignored = ignored_open_refs(state, number)
                if ignored:
                    print(f"Untrusted Issue lines: issue={number} "
                          + " ".join(f"{pr}:{reason}" for pr, reason in ignored), flush=True)
        if use_pm:
            for name in PM:
                desired = pm.get(name)
                if not desired:
                    continue
                options = state.schema.get(name)
                if options is not None and desired not in options:
                    raise s.Failure(FailureCode.FEISHU_PM_VALUE_INVALID,
                                    f"Value outside Feishu options for {name} on issue {number}")
                if (existing.get(name) or None) != desired:
                    board.append((url, name, desired))
                    findings["8_pm_field_mismatches"].append(f"{label}:{name}")
            want, unknown = mapped_assignees([{"id": ident} for ident in (pm.get(OWNER) or ())], state.members)
            if unknown:
                unmapped[label] = len(unknown)
            actual = {a["login"].lower() for a in issue.get("assignees") or []}
            if want and not unknown and actual != want:
                assignees.append((number, sorted(want)))
                findings["8_pm_field_mismatches"].append(f"{label}:{OWNER}")

        current = rows[number]
        if len(current) > 1:
            findings["10_progress_duplicates"].append(label)
            continue
        desired = projection(issue, pulls, status, pm)
        if held:
            desired.pop(DEV_STATUS)
            if not current and existing.get(STATUS) in DEV:
                desired[DEV_STATUS] = DEV[existing[STATUS]]
        if not current:
            creates.append({name: value for name, value in desired.items() if value is not None})
            findings["10_progress_missing"].append(label)
        else:
            rid, row = current[0]
            patch = {name: value for name, value in desired.items()
                     if (use_pm or name not in (*PM, OWNER))
                     and progress_value(name, row.get(name)) != progress_value(name, value)}
            if patch:
                updates[rid] = patch
                findings["10_progress_value_mismatches"].extend(f"{label}:{name}" for name in patch)
    return board, assignees, missing_items, creates, updates, unmapped, findings


def report_check_plan(state, board, creates, updates, *, corrections=()):
    numbers = {one["html_url"]: one["number"] for one in state.issues}
    rank = {"Todo": 0, "In progress": 1, "Done": 2}
    directions, regressions = defaultdict(list), set()
    for url, field, target in board:
        if field != STATUS:
            continue
        previous = state.items.get(url, {}).get("values", {}).get(STATUS)
        source = "unset" if previous is None else "other"
        if isinstance(previous, str) and previous in rank:
            source = previous
        number = numbers[url]
        directions[f"{source} -> {target}"].append(number)
        if number not in corrections and source in rank and rank[source] > rank[target]:
            regressions.add(number)
    open_refs, merged_refs = set(), set()
    if regressions:
        for pr in state.pulls:
            if pr.get("state") == "open":
                open_refs.update(parse_issue_refs(pr.get("body")) & regressions)
            elif pr.get("merged_at"):
                merged_refs.update(parse_issue_refs(pr.get("body")) & regressions)
    reasons = {
        (False, False): "no-open-or-merged-pr-reference", (True, False): "open-pr-reference",
        (False, True): "merged-pr-reference", (True, True): "open-and-merged-pr-reference",
    }
    rows = dict(state.progress)
    empty = (None, ())
    details = {
        "project_status": {
            "direction_counts": {direction: len(issues) for direction, issues in directions.items()},
            "issues_by_direction": dict(directions),
            "regressions": {number: reasons[number in open_refs, number in merged_refs] for number in regressions},
            "regressions_with_pr_refs": len(open_refs | merged_refs),
        },
        "progress": {
            "create_fields": Counter(field for row in creates for field in row),
            "update_fields": Counter(field for patch in updates.values() for field in patch),
            "clears": sum(progress_value(field, value) in empty and progress_value(field, rows[rid].get(field)) not in empty
                          for rid, patch in updates.items() for field, value in patch.items()),
        },
    }
    print("Check plan details:", json.dumps(details, ensure_ascii=False, sort_keys=True), flush=True)


def report(counts, unmapped, conflicts, pending, check, approvals=None):
    summary = {"mode": "dry-run" if check else "applied", "changes": dict(sorted(counts.items())),
               "unmapped_assignees_by_issue": unmapped,
               "awaiting_pm_decision_duplicate_rows": pending,
               "multi_row_conflicts": conflicts}
    if approvals is not None:
        summary["priority_approval"] = approvals
    public = {
        "changes": summary["changes"],
        "unmapped_assignees": sum(unmapped.values()),
        "awaiting_pm_decision_duplicate_rows": len(pending),
        "multi_row_conflicts": len(conflicts),
    }
    if approvals is not None:
        public["priority_approval"] = {key: value for key, value in approvals.items() if type(value) is int}
    print("Phase 3:", json.dumps(public, ensure_ascii=False, sort_keys=True), flush=True)
    return summary


def repair_feedback_links(api, state, *, check, numbers):
    issues = {issue["html_url"]: issue for issue in state.issues}
    records = []
    repairs = set()
    for rid, row in state.records:
        url = s.cell(row.get(s.URL))
        issue = issues.get(url)
        item = state.items.get(url, {}).get("id")
        number_id, item_id = s.cell(row.get(s.NUM)), s.cell(row.get(s.ITEM))
        if (issue and item and (numbers is None or issue["number"] in numbers)
                and (not number_id or integer(row.get(s.NUM)) == issue["id"])
                and (not item_id or item_id == item) and (not number_id or not item_id)):
            if check:
                row = {**row, s.NUM: issue["id"], s.ITEM: item}
            else:
                row = api.repair_link_metadata(rid, row, issue, item)
                print(f"Feedback link metadata verified: #{issue['number']}", flush=True)
            repairs.add(rid)
        records.append((rid, row))
    return replace(state, records=records, repaired_links=frozenset(repairs)), len(repairs)


def guard_volume(plan, *, extra_writes=0, check=False):
    board, assignees, _, creates, updates, _, _ = plan
    values = [value for _, name, value in board if name in PM]
    values.extend(logins for _, logins in assignees)
    values.extend(value for row in [*creates, *updates.values()]
                  for name, value in row.items() if name in (*PM, OWNER))
    writes, clears = len(values) + extra_writes, sum(not value for value in values)
    print(f'PM volume: {writes} writes, {clears} clears (limits: 30, 10)', flush=True)
    if check or (writes <= 30 and clears <= 10):
        return
    if not (os.getenv('GITHUB_EVENT_NAME') == 'workflow_dispatch' and
            os.getenv('GITHUB_REF') == 'refs/heads/dev' and os.getenv('MODE') == 'sync' and
            os.getenv('CONFIRM_LARGE_PM') == 'true'):
        raise s.Failure(f'PM volume blocked: {writes} writes, {clears} clears. Review check mode, then '
                        'manually dispatch sync on dev with confirm_large_pm=true if approved.')


def new_feedback_pm_writes(state, row):
    values = pm_values(row)
    for name in PM:
        options = state.schema.get(name)
        if values[name] and options is not None and values[name] not in options:
            raise s.Failure("Reviewed feedback contains a value outside Feishu PM options")
    return 2 * sum(bool(value) for value in values.values())


def preflight(state, *, jobs=(), seeds=None, new_feedback=None, check=False):
    """Model links and new rows before even metadata repairs or publication can write."""
    state, _ = repair_feedback_links(None, state, check=True, numbers=None)
    records = dict(state.records)
    extra = new_feedback_pm_writes(state, new_feedback) if new_feedback is not None else 0
    for job in jobs:
        row = records[job.rid]
        if job.existing:
            records[job.rid] = {**row, s.URL: job.existing['html_url'], s.NUM: job.existing['id']}
        else:
            extra += 2 * sum(bool(value) for value in pm_values(row).values())
    for issue in state.issues:
        number = issue['number']
        if seeds and number in seeds:
            fields = seeds[number]
            extra += len(fields)
            records[f'planned-{number}'] = {s.NUM: issue['id'], s.URL: issue['html_url'], **fields}
    planned = changes(replace(state, records=list(records.items())), use_dev=False)
    guard_volume(planned, extra_writes=extra, check=check)


def legacy_preflight(api, links, *, check=False):
    state = snapshot(api, use_pulls=False)
    schema_gaps(state)
    todo = s.plan_creations(state.records, state.issues, links)
    seeds = {one['number']: seed_fields(one, state.items.get(one['html_url'], {}).get('values', {}),
                                        state.schema, state.members) for one in todo}
    records = []
    for rid, row in state.records:
        link = links.get(s.cell(row.get(s.KEY)))
        if link:
            row = {**row, s.URL: s.DEST + str(link[2]), s.NUM: link[3]}
        records.append((rid, row))
    jobs = approval.plan(records, state.issues).jobs
    preflight(replace(state, records=records), seeds=seeds, check=check,
              jobs=[j for j in jobs if j.existing or os.getenv('PHASE3_PUBLIC_CREATES') == 'true'])
    return seeds


def report_preserved_done(holds):
    print("Preserved open Done:", json.dumps({"count": len(holds), "issues": holds}, sort_keys=True), flush=True)


def defer_downgrades(api, state, numbers):
    candidates = {issue["number"]: state.items[issue["html_url"]]["id"] for issue in state.issues
                  if (numbers is None or issue["number"] in numbers)
                  and issue["number"] not in state.status_holds
                  and state.items.get(issue["html_url"], {}).get("values", {}).get(STATUS) == "Done"
                  and dev_status(issue, state.prs.get(issue["number"], [])) != "Done"}
    fresh = {number: api.read_issue(number) for number in candidates}
    closed = {number for number, issue in fresh.items() if issue["state"] == "closed"}
    if closed:
        print("Refreshed closed Issues:", " ".join(map(str, sorted(closed))), flush=True)
    ids = {candidates[number]: number for number in sorted(candidates.keys() - closed)}
    history = api.done_status_history(list(ids)) if ids else {}
    holds = {ids[item]: reason for item, reason in history.items() if reason not in CLEARABLE_DONE}
    report_preserved_done(holds)
    return replace(state, issues=[fresh.get(issue["number"], issue) for issue in state.issues],
                   deferred_status=frozenset(holds),
                   automated_done=frozenset(ids[item] for item, reason in history.items() if reason == "automation-done"))


def run(api, state, *, check, numbers=None, use_pm=True, use_dev=True, approvals=None, capture=None):
    counts = schema_gaps(state)
    if use_dev and state.deferred_status is None:
        state = defer_downgrades(api, state, numbers)
    if not check and not state.table:
        raise s.Failure("Provision 开发进度 in the browser before applying Phase 3")
    if use_pm:
        if numbers is None:
            preflight(state, check=check)
        state, counts["feedback.link_repairs"] = repair_feedback_links(api, state, check=check, numbers=numbers)
    else:
        counts = Counter({k: v for k, v in counts.items() if k == "schema.progress.table"})
    if capture is not None:
        capture(state)
    board, assignees, missing, creates, updates, unmapped, findings = changes(
        state, numbers=numbers, use_pm=use_pm, use_dev=use_dev)
    if findings[HUMAN_OVERRIDE]:
        print('Status held (human override):', ' '.join(findings[HUMAN_OVERRIDE]), flush=True)
    counts.update({"project.items": len(missing),
                   "progress.creates": len(creates), "progress.updates": len(updates),
                   "project." + OWNER: len(assignees)})
    for name in (STATUS, *PM):
        counts["project." + name] = sum(field == name for _, field, _ in board)
    for name in PROGRESS_FIELDS:
        counts["progress." + name] = sum(name in row for row in creates) + sum(name in row for row in updates.values())
    numbers_by_url = {issue["html_url"]: issue["number"] for issue in state.issues}
    corrections = sorted(numbers_by_url[url] for url, field, value in board
                         if field == STATUS and value == "In progress" and numbers_by_url[url] in state.automated_done)
    if use_dev:
        print("Automated Done corrections:", json.dumps({"count": len(corrections), "issues": corrections}), flush=True)
    if check:
        report_check_plan(state, board, creates, updates, corrections=corrections)
    else:
        fields = api.ensure_project_fields(state.schema) if use_pm and any(
            value for key, value in counts.items() if key.startswith(("schema.project.", "schema.options."))) else state.fields
        items = api.ensure_project_items(missing, state.items) if missing else state.items
        if board:
            status_urls = {items[url]["id"]: url for url, field, _ in board if field == STATUS}
            options = {"status_urls": status_urls} if status_urls else {}
            api.write_project([(items[url]["id"], field, value) for url, field, value in board], fields, **options)
        for number, logins in assignees:
            api.set_assignees(number, logins)
        if creates or updates:
            api.write_progress(state.table, creates, updates)
    return report(counts, unmapped, findings[PM_MULTI_ROW_CONFLICTS], findings[PM_KNOWN_PENDING], check, approvals)


def process_approvals(api, state, *, check, allow_creates, record_id=None):
    schema_gaps(state)
    batch = approval.plan(state.records, state.issues, only=record_id)
    jobs = [job for job in batch.jobs if allow_creates or job.existing is not None]
    if record_id is None and (jobs or batch.flags):
        preflight(state, jobs=jobs, check=check)
    summary = {**batch.summary, "flagged_records": batch.flags, "risk_flags_written": 0,
               "held_for_pm_review": len(batch.jobs) - len(jobs), "published_or_relinked": 0}
    published = set()
    if not check:
        if not state.table:
            raise s.Failure("Provision 开发进度 in the browser before applying Phase 3")
        for rid, reason in batch.flags.items():
            if reason == "risk_check" and api.flag_publication_risk(rid):
                summary["risk_flags_written"] += 1
        published = approval.publish(api, jobs)
        summary["published_or_relinked"] = len(published)
        if published:
            state = snapshot(api)
            linked = {ref[1] for _, row in state.records
                      if (ref := s.issue_ref(s.cell(row.get(s.URL)))) and ref[0] == "mobe"}
            if not published <= linked & {issue["number"] for issue in state.issues}:
                raise s.Failure("New priority approvals were not visible in the reconciliation snapshot")
    return state, summary, published


def reviewed_snapshot(api):
    state = snapshot(api)
    schema_gaps(state)
    if not state.table:
        raise s.Failure("Missing development progress table")
    return state


def reviewed_decisions(api, decisions, *, check, expected_link=None):
    """Apply a reviewed batch independently of the standing auto-create toggle."""
    if not isinstance(decisions, dict) or not decisions:
        raise s.Failure("Expected reviewed decisions keyed by Feishu record ID")
    state = reviewed_snapshot(api)
    records = dict(state.records)
    issues = {issue["number"]: issue for issue in state.issues}
    if expected_link is not None:
        rid, _, number, issue_id = expected_link
        if decisions != {rid: number} or issues.get(number, {}).get("id") != issue_id:
            raise s.Failure("Reviewed target changed")
    batch = approval.plan(state.records, state.issues)
    candidates = {job.rid: job for job in batch.jobs}
    links, creates, already_created, blocked_creates = [], [], {}, {}
    denied = set()
    prospective = dict(records)
    for rid, decision in decisions.items():
        if not re.fullmatch(r"rec[A-Za-z0-9]{1,100}", rid) or rid not in records:
            raise s.Failure("Unknown feedback record in reviewed decisions")
        row = records[rid]
        job = candidates.get(rid)
        url = s.cell(row.get(s.URL))
        if type(decision) is int and decision in issues:
            issue = issues[decision]
            item = state.items.get(issue["html_url"], {}).get("id")
            issue_id = integer(row.get(s.NUM))
            if (url == issue["html_url"] and issue_id == issue["id"] and item
                    and s.cell(row.get(s.ITEM)) == item and s.cell(row.get(s.STATUS)) == "已加入看板"):
                continue
            pending = s.validate_pending(state.records, s.cell(row.get(s.KEY)))
            if pending[0] != rid or (expected_link is not None and row != expected_link[1]):
                raise s.Failure("Feedback changed after review preflight")
            links.append((rid, row, issue))
            prospective[rid] = {**row, s.URL: issue["html_url"], s.NUM: issue["id"]}
        elif isinstance(decision, str) and re.fullmatch(r"(?:create|retry-denied):[0-9a-f]{64}", decision):
            action, digest = decision.split(":", 1)
            description = s.cell(row.get(approval.DESCRIPTION))
            if digest != approval.description_digest(description):
                raise s.Failure("Reviewed public copy changed: " + rid)
            if job is not None:
                creates.append(job)
                continue
            if action == "retry-denied" and batch.flags.get(rid) == "publication_reserved_reconcile_manually":
                key = s.cell(row.get(s.KEY))
                marker = approval.stable_marker(key)
                priority = s.cell(row.get(PRIORITY))
                if priority in PRIORITIES:
                    payload = approval.sanitized_copy(key, description, marker)
                    creates.append(approval.Publication(rid, key, marker, priority, description, payload, None))
                    denied.add(rid)
                    continue
            ref = s.issue_ref(url)
            issue = issues.get(ref[1]) if ref and ref[0] == "mobe" else None
            marker = approval.stable_marker(s.cell(row.get(s.KEY)))
            if (issue and integer(row.get(s.NUM)) == issue["id"] and s.cell(row.get(s.ITEM))
                    and marker in (issue.get("body") or "").splitlines()):
                already_created[rid] = issue["number"]
                continue
            if ref and ref[0] == "mobe":
                blocked_creates[rid] = f"already_linked_to_{ref[1]}"
            else:
                blocked_creates[rid] = batch.flags.get(rid, "no_longer_eligible")
        else:
            raise s.Failure("Invalid reviewed feedback decision: " + rid)
    print("Reviewed Phase 3 decisions:", json.dumps({
        "links": [issue["number"] for _, _, issue in links],
        "creates": len(creates),
        "already_created": len(already_created),
        "blocked_creates": len(blocked_creates),
    }), flush=True)
    if not links and not creates:
        return report({}, {}, [], [], check)
    numbers = {issue["number"] for _, _, issue in links}
    planned = replace(state, records=list(prospective.items()))
    preflight(planned, jobs=creates, check=check)
    if check:
        return run(api, planned, check=True, numbers=numbers or None)
    for rid, row, issue in links:
        api.link_reviewed_feedback(rid, row, issue)
        print(f"Reviewed feedback linked: #{issue['number']}", flush=True)
    published = approval.publish(api, creates, denied=denied)
    fresh = snapshot(api)
    if not published <= {issue["number"] for issue in fresh.issues}:
        raise s.Failure("Reviewed creations are not yet visible in the reconciliation snapshot")
    return run(api, fresh, check=False, numbers=numbers | published)


def reconcile(api, *, check=False, allow_creates=False, capture=None):
    state = snapshot(api)
    state = defer_downgrades(api, state, None)
    state, approvals, _ = process_approvals(api, state, check=check, allow_creates=allow_creates)
    return run(api, state, check=check, approvals=approvals, capture=capture)


def feishu_change(api, record_id, *, check=False, allow_creates=False):
    if not isinstance(record_id, str) or not re.fullmatch(r"rec[A-Za-z0-9]{1,100}", record_id):
        raise s.Failure("Invalid Feishu record ID")
    row = api.feedback_record(record_id)
    if row is None:
        return report({}, {}, [], [], check)
    rid, fields = row
    if rid != record_id:
        raise s.Failure("Feishu returned an unexpected record ID")
    ref = s.issue_ref(s.cell(fields.get(s.URL)))
    if not ref and (s.cell(fields.get(s.URL)) or (
            s.cell(fields.get(PRIORITY)) not in PRIORITIES
            and not s.cell(fields.get(s.ERROR)).startswith(s.AUTO_REPORT_CLAIM))):
        return report({}, {}, [], [], check)
    records = [entry for entry in api.feedback_records() if entry[0] != rid] + [row]
    state = snapshot(api, records=records)
    if not ref:
        state, approvals, published = process_approvals(api, state, check=check,
                                                        allow_creates=allow_creates, record_id=rid)
        if published:
            return run(api, state, check=check, numbers=published, approvals=approvals)
        return report({}, {}, [], [], check, approvals)
    if ref[0] != "mobe" or not any(
        one["html_url"] == s.cell(fields.get(s.URL))
        and (not s.cell(fields.get(s.NUM)) or one["id"] == integer(fields.get(s.NUM)))
        for one in state.issues
    ):
        raise s.Failure("Feishu record and issue keys disagree")
    return run(api, state, check=check, numbers={ref[1]}, use_dev=False)


def _validate_number(number):
    if type(number) is not int or not 0 < number < 10**10:
        raise s.Failure("Invalid issue or PR number")


def pr_change(api, number, *, check=False):
    _validate_number(number)
    return run(api, snapshot(api, use_members=False), check=check, use_pm=False)


def issue_change(api, number, *, check=False):
    _validate_number(number)
    return run(api, snapshot(api, use_members=False), check=check, numbers={number}, use_pm=False)


def _timestamp(value):
    try:
        stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except (AttributeError, TypeError, ValueError):
        raise s.Failure(FailureCode.GITHUB_ISSUE_OR_PR_STATE_INVALID) from None
    if stamp.tzinfo is None:
        raise s.Failure(FailureCode.GITHUB_ISSUE_OR_PR_STATE_INVALID)
    return stamp


def _changed_after(record, started_at, version=None):
    if version is not None:
        started_at = max(started_at, _timestamp(version))
    return any(record.get(name) is not None and _timestamp(record[name]) > started_at
               for name in ("created_at", "updated_at"))


def recheck_late_closures(api, state, mismatches):
    """A later Project read may already show Done while the bulk Issue read is stale."""
    pending = set(mismatches)
    urls = {issue['html_url']: str(issue['number']) for issue in state.issues
            if str(issue['number']) in pending and issue['state'] == 'open'}
    candidates = {state.items[url]['id']: url for url in urls
                  if state.items.get(url, {}).get('values', {}).get(STATUS) == 'Done'}
    if not candidates:
        return set()
    current = api.recheck_closed_statuses(candidates, state.read_started_at)
    confirmed = {urls[url] for url in candidates.values() if url in current}
    mismatches[:] = [label for label in mismatches if label not in confirmed]
    return confirmed


def audit(api, planned=None, *, check=False):
    if check or planned is None:
        state = snapshot(api)
        if planned is not None and planned.deferred_status:
            still_done = {issue["number"] for issue in state.issues
                          if state.items.get(issue["html_url"], {}).get("values", {}).get(STATUS) == "Done"}
            state = replace(state, deferred_status=planned.deferred_status & still_done)
        findings = changes(state)[-1]
    else:
        state = snapshot(api, records=planned.records, use_members=False)
        current = {issue["number"]: issue for issue in state.issues}
        known = {issue["number"] for issue in planned.issues}
        started_at = planned.read_started_at
        new = {number for number in current.keys() - known
               if _changed_after({"created_at": current[number].get("created_at")}, started_at)}
        if known ^ (current.keys() - new):
            raise s.Failure(FailureCode.FEEDBACK_CONSISTENCY_REGRESSION)
        cells = Counter(integer(row.get(NUMBER)) for _, row in state.progress)
        fixed = replace(planned, items=state.items,
                        issues=[{**issue, "assignees": current[issue["number"]].get("assignees", [])}
                                for issue in planned.issues],
                        progress=[(rid, row) for rid, row in state.progress if integer(row.get(NUMBER)) not in new])
        findings = changes(fixed)[-1]
        findings["10_progress_duplicates"].extend(str(number) for number in sorted(new) if cells[number] > 1)
        versions = {pr["number"]: pr.get("updated_at") for pr in planned.pulls}
        confirmed = {pr["number"] for pr in state.pulls
                     if _changed_after(pr, started_at, versions.get(pr["number"]))}
        later = replace(fixed, issues=[], prs={})
        for issue in fixed.issues:
            number = issue["number"]
            latest = current[number]
            later.issues.append(latest if _changed_after(latest, started_at, issue.get("updated_at")) else issue)
            before, after = fixed.prs.get(number, []), state.prs.get(number, [])
            edited = {pr["number"] for pr in [*before, *after] if pr not in before or pr not in after}
            later.prs[number] = after if edited <= confirmed else before
        live = changes(later)[-1]
        progress = {integer(row.get(NUMBER)): row for _, row in fixed.progress}
        deferred = set()
        for category in ("9_dev_status_mismatches", "10_progress_value_mismatches"):
            for label in set(findings[category]) ^ set(live[category]):
                number, _, field = label.partition(":")
                if field and (field not in (TITLE, s.GH_STATE, DEV_STATUS, PRS)
                              or not progress_value(field, progress[int(number)].get(field))):
                    continue
                deferred.add(number)
                if label in findings[category]:
                    findings[category].remove(label)
        status_mismatches = findings['9_dev_status_mismatches']
        deferred.update(recheck_late_closures(api, fixed, status_mismatches))
        if status_mismatches:
            print('Unresolved Project status: ' + ' '.join(status_mismatches), flush=True)
        print(f"New issues after planning: {len(new)}", flush=True)
        if deferred:
            print("Deferred source changes: " + " ".join(sorted(deferred, key=int)), flush=True)
    gaps = schema_gaps(state)
    for name, count in gaps.items():
        if count:
            findings["10_progress_value_mismatches" if name == "schema.progress.table" else "8_pm_field_mismatches"].append(name)
    return findings
