"""GitHub Project and Feishu Base transport for feedback reconciliation."""

import json
import os
import re
import time
import unicodedata
from copy import copy
from datetime import datetime, timedelta, timezone
from functools import cached_property
from http.client import IncompleteRead
from urllib.parse import urlencode

from . import phase3 as p
from . import priority_approval as approval
from . import sync as s
from .sync import FailureCode

PROJECT = s.PROJECT_QUERY
GITHUB = "https://api.github.com/"
PROGRESS = "开发进度"
TIMESTAMP = "最后更新时间"
FEEDBACK_FIELDS = (s.PUBLIC[0], s.KEY, s.STATUS, s.URL, s.NUM, s.ITEM, s.ERROR, s.GH_STATE, *p.PM, p.OWNER)
MEMBER_FIELDS = ("真实姓名", "飞书人员", "GitHub 登录名")
PROJECT_FIELDS = (p.STATUS, *p.PM)
OPTION = {"color": "GRAY", "description": ""}


def field_name(field):
    return field.get("name") or field.get("field_name")


def field_type(field):
    kind = field.get("type")
    return {1: "text", 2: "number", 3: "select", 11: "user", 15: "text", 1002: "updated_at"}.get(kind, kind)


def field_options(field):
    return (field.get("options") or (field.get("property") or {}).get("options") or [])


def progress_schema():
    fields = [{"name": name, "type": "text"} for name in p.PROGRESS_FIELDS]
    for field in fields:
        name = field["name"]
        if name == p.NUMBER:
            field["type"] = "number"
        elif name == p.LINK:
            field["style"] = {"type": "url"}
        elif name == p.DEV_STATUS:
            field.update(type="select", multiple=False, options=[{"name": name} for name in p.DEV.values()])
        elif name == p.OWNER:
            field.update(type="user", multiple=True)
    return fields + [{"name": TIMESTAMP, "type": "updated_at"}]


def _array(data, *keys):
    if isinstance(data, list):
        return data
    if isinstance(data, dict):
        for key in keys:
            if isinstance(data.get(key), list):
                return data[key]
    raise s.Failure(FailureCode.FEISHU_RESPONSE_SHAPE_INVALID, "Unexpected Feishu response shape")


def _record_page(data, wanted):
    if isinstance(data, dict) and {"fields", "record_id_list", "data"} <= data.keys():
        if data["record_id_list"] == [] and data["data"] == []:
            return []
        return list(s.rows(data, wanted))
    result = []
    for record in _array(data, "records", "items", "data"):
        rid = record.get("record_id") or record.get("id")
        if not isinstance(rid, str) or not re.fullmatch(r"rec[A-Za-z0-9]+", rid):
            raise s.Failure(FailureCode.FEISHU_RECORD_ID_INVALID, "Invalid Feishu record ID")
        fields = record.get("fields")
        if not isinstance(fields, dict) or not fields.keys() <= set(wanted):
            raise s.Failure(FailureCode.FEISHU_RECORD_FIELDS_INVALID, "Unexpected Feishu record fields")
        result.append((rid, fields))
    return result


def _project(connection):
    return connection["organization"]["projectV2"]


class PhaseCloud:
    def __init__(self, cloud):
        self.cloud = cloud
        if not getattr(cloud, "board", None):
            cloud.check_board()
        self.base = cloud.path.split("/tables/", 1)[0]
        self.feedback = cloud.path.removesuffix("/records")

    def _table(self, table):
        if not isinstance(table, str) or not re.fullmatch(r"tbl[A-Za-z0-9]+", table):
            raise s.Failure(FailureCode.FEISHU_TABLE_INVALID, "Invalid Feishu table ID")
        return self.base + "/tables/" + table

    def _collection(self, path, keys, limit):
        offset = 0
        while True:
            page = self.cloud.feishu(path + "?" + urlencode({"limit": limit, "offset": offset}))
            batch = _array(page, *keys)
            yield from batch
            more = page.get("has_more", len(batch) == limit) if isinstance(page, dict) else len(batch) == limit
            if not more:
                return
            if not batch or offset >= 10000:
                raise s.Failure(FailureCode.FEISHU_METADATA_PAGINATION_INCOMPLETE, "Feishu metadata pagination incomplete")
            offset += len(batch)

    def _fields(self, table_path):
        fields = {}
        for field in self._collection(table_path + "/fields", ("items", "fields", "data"), 100):
            name = field_name(field)
            if not name or name in fields:
                raise s.Failure(FailureCode.FEISHU_FIELD_NAMES_INVALID, "Repeated or missing Feishu field name")
            fields[name] = field
        return fields

    def _records(self, path, wanted, *, query_fields=None):
        records, offset = [], 0
        while True:
            page = self.cloud.feishu(path + "?" + urlencode({
                "field_id": query_fields or wanted, "offset": offset, "limit": 100,
            }, doseq=True))
            batch = _record_page(page, wanted)
            records.extend(batch)
            if not page.get("has_more"):
                break
            if not batch or offset >= 20000:
                raise s.Failure(FailureCode.FEISHU_RECORD_PAGINATION_INCOMPLETE, "Feishu record pagination incomplete")
            offset += len(batch)
        if len(dict(records)) != len(records):
            raise s.Failure(FailureCode.FEISHU_RECORD_LIST_CHANGED, "Feishu record listing changed while paging")
        return records

    @cached_property
    def source_fields(self):
        return self._fields(self.feedback)

    def _feedback_projection(self):
        owner_names = [name for name, field in self.source_fields.items() if field_type(field) == "user"
                       and unicodedata.normalize("NFKC", name).replace(" ", "") in
                       (p.OWNER, p.OWNER + "(人员)")]
        if len(owner_names) != 1:
            raise s.Failure(FailureCode.FEISHU_OWNER_FIELD_INVALID,
                            f"Expected one Feishu people field for {p.OWNER}; found {len(owner_names)}")
        owner_name = owner_names[0]
        owner = self.source_fields[owner_name]
        owner_id = owner.get("id") or owner.get("field_id") or owner_name
        wanted = tuple(owner_name if name == p.OWNER else name for name in FEEDBACK_FIELDS)
        query = tuple(owner_id if name == owner_name else name for name in wanted)
        return owner_name, wanted, query

    def feedback_schema(self):
        fields = self.source_fields
        schema = {}
        for name in p.PM:
            field = fields.get(name) or {}
            kind = field_type(field)
            if kind == "text" and name == p.VERSION:
                schema[name] = None
                continue
            if kind != "select" or field.get("multiple") or field.get("type") == 4:
                raise s.Failure(FailureCode.FEISHU_PM_SCHEMA_INVALID, "Unexpected Feishu PM field type: " + name)
            options = tuple(one["name"] for one in field_options(field))
            if name == p.PRIORITY:
                if not set(p.PRIORITIES) <= set(options):
                    raise s.Failure(FailureCode.FEISHU_PM_SCHEMA_INVALID, "Expected P0/P1/P2 in the Feishu priority field")
                options = p.PRIORITIES
            if not options or len(options) != len(set(options)):
                raise s.Failure(FailureCode.FEISHU_PM_SCHEMA_INVALID, "Invalid Feishu options: " + name)
            schema[name] = options
        return schema

    @staticmethod
    def _canonical_feedback(record, owner_name):
        rid, row = record
        if owner_name in row:
            row[p.OWNER] = row.pop(owner_name)
        return rid, row

    def feedback_records(self):
        owner_name, wanted, query = self._feedback_projection()
        records = self._records(self.feedback + "/records", wanted, query_fields=query)
        return [self._canonical_feedback(record, owner_name) for record in records]

    def feedback_record(self, rid):
        owner_name, wanted, query = self._feedback_projection()
        data = self.cloud.feishu(self.feedback + "/records/batch_get", {
            "record_id_list": [rid], "select_fields": list(query),
        })
        found = _record_page(data, wanted)
        if not found:
            return None
        if len(found) != 1 or found[0][0] != rid:
            raise s.Failure("Unexpected Feishu record lookup result")
        return self._canonical_feedback(found[0], owner_name)

    def save_candidate_reviews(self, candidates):
        field = "待审核反馈"
        if field_type(self.source_fields.get(field) or {}) != "text":
            raise s.Failure(FailureCode.FEEDBACK_REVIEW_FIELD_INVALID)
        path = self.feedback + "/records"
        wanted = (s.PUBLIC[0], field)
        current = dict(self._records(path, wanted))
        desired = {
            candidate["record_id"]: json.dumps(
                {key: value for key, value in candidate.items() if key != "record_id"},
                ensure_ascii=False,
            )
            for candidate in candidates
        }
        if not desired.keys() <= current.keys():
            raise s.Failure(FailureCode.FEEDBACK_REVIEW_READBACK_MISMATCH)
        updates = [
            (rid, {field: desired.get(rid)})
            for rid, row in current.items()
            if s.cell(row.get(field)) != (desired.get(rid) or "")
        ]
        for start in range(0, len(updates), 100):
            self.cloud.save_all(dict(updates[start:start + 100]))
        if updates:
            for delay in (0, 1, 2, 4):
                if delay:
                    time.sleep(delay)
                actual = dict(self._records(path, wanted))
                if all(rid in actual and s.cell(actual[rid].get(field)) == (value[field] or "")
                       for rid, value in updates):
                    break
            else:
                raise s.Failure(FailureCode.FEEDBACK_REVIEW_READBACK_MISMATCH)
        return len(updates)

    def _publication_row(self, rid):
        found = self.feedback_record(rid)
        if found is None:
            raise s.Failure("Feedback row unavailable during priority approval: " + rid)
        return found[1]

    def _save_publication(self, rid, fields):
        batch = {rid: fields}
        s.assert_no_pm_fields(batch)
        self.cloud.save_all(batch)
        mismatches = list(fields)
        for delay in (0, 1, 2, 4):
            if delay:
                time.sleep(delay)
            actual = self._publication_row(rid)
            mismatches = [key for key, value in fields.items() if s.cell(actual.get(key)) != s.cell(value)]
            if not mismatches:
                return actual
        raise s.Failure(f"Feedback write readback mismatch for {rid}: " + ", ".join(mismatches))

    def repair_link_metadata(self, rid, row, issue, item):
        if self._publication_row(rid) != row:
            raise s.Failure("Feedback changed before link metadata repair: " + rid)
        reason = issue.get("state_reason") or issue.get("stateReason") or ""
        return self._save_publication(rid, {s.NUM: issue["id"], s.ITEM: item, s.STATUS: ["已加入看板"],
                                            s.GH_STATE: s.state_value(issue["state"].upper(), reason.upper())})

    def flag_publication_risk(self, rid):
        row = self._publication_row(rid)
        fresh = approval.plan([(rid, row)], [])
        if fresh.flags.get(rid) != "risk_check" or s.cell(row.get(s.ERROR)) == s.AUTO_REPORT_RISK:
            return False
        self._save_publication(rid, {s.KEY: s.cell(row.get(s.KEY)) or s.generated_feedback_key(rid),
                                     s.STATUS: ["需人工检查"], s.ERROR: s.AUTO_REPORT_RISK})
        return True

    def reserve_publication(self, job):
        row = self._publication_row(job.rid)
        fresh = approval.plan([(job.rid, row)], [])
        if fresh.jobs != [job]:
            raise s.Failure("Feedback changed before priority approval: " + job.rid)
        self._save_publication(job.rid, {s.KEY: job.key, s.STATUS: ["需人工检查"],
                                         s.ERROR: s.AUTO_REPORT_CLAIM + job.marker})
        self._check_publication_claim(job, require_same_copy=True)

    def _check_publication_claim(self, job, *, require_same_copy=False):
        row = self._publication_row(job.rid)
        if (s.cell(row.get(s.KEY)) != job.key or s.cell(row.get(s.ERROR)) != s.AUTO_REPORT_CLAIM + job.marker
                or any(s.cell(row.get(key)) for key in (s.URL, s.NUM, s.ITEM))
                or (require_same_copy and (s.cell(row.get(approval.PRIORITY)) != job.priority
                                          or s.cell(row.get(approval.DESCRIPTION)) != job.description))):
            raise s.Failure("Feedback reservation changed during priority approval: " + job.rid)

    @cached_property
    def issue_token(self):
        token = os.environ.get("PUBLIC_ISSUE_TOKEN", "").strip()
        if not token:
            raise s.Failure("PUBLIC_ISSUE_TOKEN is required for public issue writes")
        return token

    def approval_author(self):
        token = self.issue_token
        slug = os.environ.get("SYNC_APP_SLUG", "").strip()
        if slug:
            return slug if slug.endswith("[bot]") else f"{slug}[bot]"
        viewer = s.request("GitHub approval author", GITHUB + "user", token)
        author = viewer.get("login")
        if not isinstance(author, str) or not author:
            raise s.Failure("Could not verify the GitHub approval author")
        return author

    def submit_publication(self, payload):
        return s.request("GitHub priority approval", GITHUB + "repos/" + s.PUBLIC_REPO + "/issues",
                         self.issue_token, payload)

    def release_denied_publication(self, job):
        self._check_publication_claim(job, require_same_copy=True)
        self._save_publication(job.rid, {s.ERROR: s.REVIEW})

    def link_publication(self, job, issue):
        self._check_publication_claim(job)
        ids, numbers = s.linked_ids(self.feedback_records(), {})
        if issue["id"] in ids or issue["number"] in numbers:
            raise s.Failure("Automatically approved issue is already linked to another row: " + job.rid)
        item = self._verified_project_item(issue)
        self._check_publication_claim(job)
        self._save_issue_link(job.rid, job.key, issue, item)

    def link_reviewed_feedback(self, rid, row, issue):
        if self._publication_row(rid) != row:
            raise s.Failure("Feedback changed before reviewed link: " + rid)
        item = self._verified_project_item(issue)
        if self._publication_row(rid) != row:
            raise s.Failure("Feedback changed before reviewed link: " + rid)
        key = s.cell(row.get(s.KEY)) or s.generated_feedback_key(rid)
        self._save_issue_link(rid, key, issue, item)

    def _verified_project_item(self, issue):
        url = issue["html_url"]
        item = self.ensure_project_items([issue], self.project_items())[url]["id"]
        s.verify_board(self.cloud, {item: url})
        return item

    def _save_issue_link(self, rid, key, issue, item):
        self._save_publication(rid, {s.KEY: key, s.URL: issue["html_url"], s.NUM: issue["id"],
                                     s.ITEM: item, s.STATUS: ["已加入看板"], s.ERROR: None,
                                     s.GH_STATE: s.state_value(issue.get("state", "").upper(),
                                                               (issue.get("state_reason") or "").upper())})

    def member_records(self):
        return self._records(self._table(self.cloud.members_table) + "/records", MEMBER_FIELDS)

    def issues(self):
        issues = self.cloud.mobe_issues()
        if self.cloud.issues_truncated or any(
            one.get("html_url") != s.DEST + str(one.get("number")) or "pull_request" in one
            for one in issues
        ) or len({one["number"] for one in issues}) != len(issues):
            raise s.Failure(FailureCode.GITHUB_ISSUE_LIST_INVALID, "Incomplete or inconsistent GitHub issue listing")
        return issues

    def read_issue(self, number):
        issue, redirect = s.resolve_issue(self.cloud, number)
        if (not isinstance(issue, dict) or redirect or issue.get("number") != number
                or issue.get("html_url") != s.DEST + str(number)
                or issue.get("state") not in ("open", "closed") or "pull_request" in issue):
            raise s.Failure(FailureCode.GITHUB_ISSUE_LIST_INVALID)
        return issue

    def _same_repository(self, pr):
        head = pr.get("head")
        if not isinstance(head, dict):
            return None
        repo = head.get("repo")
        if not isinstance(repo, dict):
            return None
        name = repo.get("full_name")
        if not isinstance(name, str) or "/" not in name:
            return None
        return name == s.PUBLIC_REPO

    @staticmethod
    def _author_type(pr):
        user = pr.get("user")
        if not isinstance(user, dict):
            return None
        kind = user.get("type")
        return kind if isinstance(kind, str) else None

    def pulls(self):
        out, seen = [], set()
        for page in range(1, 101):
            batch = s.request("GitHub pull requests", GITHUB + "repos/" + s.PUBLIC_REPO + "/pulls?" +
                              urlencode({"state": "all", "sort": "created", "direction": "asc",
                                         "per_page": 100, "page": page}), self.cloud.gh)
            if not isinstance(batch, list):
                raise s.Failure(FailureCode.GITHUB_PR_LIST_INVALID, "Unexpected GitHub PR listing")
            for pr in batch:
                number = pr["number"]
                if type(number) is not int or number < 1:
                    raise s.Failure(FailureCode.GITHUB_PR_LIST_INVALID, f"Invalid GitHub PR number on listing page {page}")
                if number in seen:
                    raise s.Failure(FailureCode.GITHUB_PR_LIST_INVALID, f"Repeated GitHub PR #{number} on listing page {page}")
                if ("merged_at" not in pr or
                        pr.get("html_url") != "https://github.com/" + s.PUBLIC_REPO + "/pull/" + str(number)):
                    raise s.Failure(FailureCode.GITHUB_PR_LIST_INVALID, f"Unexpected GitHub listing entry for PR #{number}")
                pr["same_repository"] = self._same_repository(pr)
                pr["author_type"] = self._author_type(pr)
                seen.add(number)
                out.append(pr)
            if len(batch) < 100:
                return out
        raise s.Failure(FailureCode.GITHUB_PR_PAGINATION_INCOMPLETE, "GitHub PR pagination limit reached")

    def open_pulls(self):
        """Fresh open-PR overlay; closed and merged history still comes from pulls()."""
        owner, _, repo = s.PUBLIC_REPO.partition("/")
        query = """query($owner:String!,$repo:String!,$cursor:String){repository(owner:$owner,name:$repo){
            pullRequests(first:100,after:$cursor,states:OPEN,orderBy:{field:CREATED_AT,direction:ASC}){
              totalCount pageInfo{hasNextPage endCursor}
              nodes{id number body state mergedAt createdAt updatedAt authorAssociation isDraft isCrossRepository url title headRefName
                author{__typename}}
            }
        }}"""
        out, seen, cursors = [], set(), set()
        cursor, expected = None, None
        for _ in range(100):
            data = self.cloud.gql(query, owner=owner, repo=repo, cursor=cursor)
            repository = data.get("repository") if isinstance(data, dict) else None
            page = repository.get("pullRequests") if isinstance(repository, dict) else None
            if not isinstance(page, dict) or type(page.get("totalCount")) is not int or not isinstance(page.get("nodes"), list):
                raise s.Failure(FailureCode.GITHUB_PR_LIST_INVALID)
            if expected is None:
                expected = page["totalCount"]
            if page["totalCount"] != expected or expected < 0:
                raise s.Failure(FailureCode.GITHUB_PR_PAGINATION_INCOMPLETE)
            for node in page["nodes"]:
                if (not isinstance(node, dict) or type(node.get("number")) is not int or node["number"] < 1
                        or node.get("state") != "OPEN" or node.get("mergedAt") is not None
                        or node.get("url") != f"https://github.com/{s.PUBLIC_REPO}/pull/{node['number']}"
                        or not isinstance(node.get("id"), str) or not isinstance(node.get("title"), str)
                        or not isinstance(node.get("headRefName"), str)
                        or not isinstance(node.get("createdAt"), str) or not isinstance(node.get("updatedAt"), str)
                        or not isinstance(node.get("authorAssociation"), str) or type(node.get("isDraft")) is not bool
                        or (node.get("body") is not None and not isinstance(node.get("body"), str))
                        or type(node.get("isCrossRepository")) is not bool):
                    raise s.Failure(FailureCode.GITHUB_PR_LIST_INVALID)
                number = node["number"]
                if number in seen:
                    raise s.Failure(FailureCode.GITHUB_PR_LIST_INVALID)
                seen.add(number)
                author = node.get("author")
                kind = author.get("__typename") if isinstance(author, dict) else None
                out.append({
                    "number": number, "node_id": node["id"], "body": node["body"], "state": "open",
                    "merged_at": None, "created_at": node["createdAt"], "updated_at": node["updatedAt"],
                    "author_association": node["authorAssociation"], "draft": node["isDraft"],
                    "html_url": node["url"], "title": node["title"], "head": {"ref": node["headRefName"]},
                    "same_repository": not node["isCrossRepository"],
                    "author_type": kind if isinstance(kind, str) else None,
                })
            info = page.get("pageInfo")
            if not isinstance(info, dict) or type(info.get("hasNextPage")) is not bool:
                raise s.Failure(FailureCode.GITHUB_PR_LIST_INVALID)
            if not info["hasNextPage"]:
                if len(out) != expected:
                    raise s.Failure(FailureCode.GITHUB_PR_PAGINATION_INCOMPLETE)
                return out
            cursor = info.get("endCursor")
            if not isinstance(cursor, str) or not cursor or cursor in cursors:
                raise s.Failure(FailureCode.GITHUB_PR_PAGINATION_INCOMPLETE)
            cursors.add(cursor)
        raise s.Failure(FailureCode.GITHUB_PR_PAGINATION_INCOMPLETE)

    def _project_pages(self, name, nodes):
        paging = "(first:100,after:$c){nodes{" + nodes + "} pageInfo{hasNextPage endCursor}}"
        query = "query($c:String){" + PROJECT + "{" + name + paging + "}}}"
        cursor = None
        for _ in range(25):
            data = _project(self.cloud.gql(query, c=cursor))[name]
            yield from data["nodes"]
            if not data["pageInfo"]["hasNextPage"]:
                return
            next_cursor = data["pageInfo"]["endCursor"]
            if not next_cursor or next_cursor == cursor:
                break
            cursor = next_cursor
        raise s.Failure(FailureCode.GITHUB_PROJECT_PAGINATION_INCOMPLETE, "GitHub Project pagination incomplete")

    def project_fields(self):
        fields = {}
        for item in self._project_pages("fields", """
            ... on ProjectV2FieldCommon{id name dataType}
            ... on ProjectV2SingleSelectField{options{id name color description}}
        """):
            if not item or item.get("name") not in PROJECT_FIELDS:
                continue
            name = item["name"]
            if name in fields:
                raise s.Failure(FailureCode.GITHUB_PROJECT_SCHEMA_INVALID, "Duplicate Project field: " + name)
            meta = item.get("options") or []
            fields[name] = {"id": item["id"], "type": item["dataType"],
                            "options": {one["name"]: one["id"] for one in meta}, "option_metadata": meta}
            if len(meta) != len(fields[name]["options"]):
                raise s.Failure(FailureCode.GITHUB_PROJECT_SCHEMA_INVALID, "Duplicate Project option: " + name)
        return fields

    def project_items(self):
        out = {}
        value = "{... on ProjectV2ItemFieldSingleSelectValue{name} ... on ProjectV2ItemFieldTextValue{text}}"
        fields = " ".join(f'f{i}:fieldValueByName(name:{_quoted(name)}){value}'
                          for i, name in enumerate(PROJECT_FIELDS))
        selection = "id content{... on Issue{url}} " + fields
        for one in self._project_pages("items", selection):
            url = ((one or {}).get("content") or {}).get("url")
            if not url or not url.startswith(s.DEST):
                continue
            if url in out:
                raise s.Failure(FailureCode.GITHUB_PROJECT_ITEM_DUPLICATE, "Repeated issue on Project")
            values = {}
            for i, name in enumerate(PROJECT_FIELDS):
                field = one[f"f{i}"] or {}
                values[name] = field.get("name") or field.get("text") or None
            out[url] = {"id": one["id"], "values": values}
        return out

    def ensure_project_fields(self, schema):
        fields = self.project_fields()
        for name, options in schema.items():
            if name not in p.PM:
                raise s.Failure("Unexpected Project field write")
            current = fields.get(name)
            kind = "TEXT" if options is None else "SINGLE_SELECT"
            additions = [{"name": option, **OPTION} for option in options or ()
                         if current is None or option not in current["options"]]
            if current is None:
                data = {"projectId": self.cloud.board, "name": name, "dataType": kind}
                if options is not None:
                    data["singleSelectOptions"] = additions
                self.cloud.gql("mutation($x:CreateProjectV2FieldInput!){createProjectV2Field(input:$x){projectV2Field{... on ProjectV2FieldCommon{id}}}}", x=data)
            elif current["type"] != kind:
                raise s.Failure("Incompatible Project field: " + name)
            elif additions:
                existing = [{key: one[key] for key in ("id", "name", "color", "description")}
                            for one in current["option_metadata"]]
                self.cloud.gql("mutation($x:UpdateProjectV2FieldInput!){updateProjectV2Field(input:$x){projectV2Field{... on ProjectV2FieldCommon{id}}}}", x={"fieldId": current["id"], "singleSelectOptions": existing + additions})
        final = self.project_fields()
        for name, options in schema.items():
            if name not in final or (options and not set(options) <= final[name]["options"].keys()):
                raise s.Failure("Project field readback mismatch: " + name)
        return final

    def ensure_project_items(self, issues, items):
        out = dict(items)
        for issue in issues:
            if issue["html_url"] not in out:
                item_id = self.cloud.add(issue)
                if not item_id:
                    raise s.Failure("Project add did not return an item ID")
                out[issue["html_url"]] = {"id": item_id, "values": {}}
        return out

    def recent_status_edits(self, ids, *, now=None):
        cutoff = (now or datetime.now(timezone.utc)) - timedelta(hours=24)
        since = cutoff.strftime('%Y-%m-%dT%H:%M:%SZ')
        held = set()
        for start in range(0, len(ids), 25):
            batch = ids[start:start + 25]
            nodes = self.cloud.gql('''query($ids:[ID!]!, $since:DateTime!){nodes(ids:$ids){
                ...on ProjectV2Item{id content{...on Issue{
                    timelineItems(first:20,since:$since,itemTypes:[PROJECT_V2_ITEM_STATUS_CHANGED_EVENT]){
                        pageInfo{hasNextPage} nodes{...on ProjectV2ItemStatusChangedEvent{
                            actor{__typename} project{...on ProjectV2{id}} wasAutomated
                        }}
                    }
                }}}
            }}''', ids=batch, since=since)['nodes']
            if [(node or {}).get('id') for node in nodes] != batch:
                raise s.Failure(FailureCode.GITHUB_PROJECT_STATUS_HISTORY_INCOMPLETE, 'Incomplete Project status history')
            for node in nodes:
                history = node['content']['timelineItems']
                if history['pageInfo']['hasNextPage'] or any(
                    (event['project'] or {}).get('id') == self.cloud.board and not event['wasAutomated']
                    and (event['actor'] or {}).get('__typename') != 'Bot' for event in history['nodes']
                ):
                    held.add(node['id'])
        return held

    def _done_history(self, ids, before=None):
        nodes = self.cloud.gql('''query($ids:[ID!]!, $before:String){nodes(ids:$ids){
            ...on ProjectV2Item{id content{...on Issue{
                history:timelineItems(last:25,before:$before,itemTypes:[PROJECT_V2_ITEM_STATUS_CHANGED_EVENT]){
                    pageInfo{hasPreviousPage startCursor}
                    nodes{...on ProjectV2ItemStatusChangedEvent{
                        project{id} status previousStatus createdAt wasAutomated actor{__typename}
                    }}
                }
                reopens:timelineItems(last:1,itemTypes:[REOPENED_EVENT]){
                    nodes{...on ReopenedEvent{createdAt}}
                }
            }}}
        }}''', ids=ids, before=before)['nodes']
        return {item: node['content'] for item, node in zip(ids, nodes, strict=True)
                if node is not None and node['id'] == item}

    def _latest_status_change(self, item, history):
        cursors = set()
        for _ in range(100):
            for event in reversed(history['nodes']):
                if event['project']['id'] == self.cloud.board and event['status'] != event['previousStatus']:
                    return event
            info = history['pageInfo']
            if info['hasPreviousPage'] is not True:
                break
            cursor = info['startCursor']
            if not isinstance(cursor, str) or not cursor or cursor in cursors:
                break
            cursors.add(cursor)
            history = self._done_history([item], cursor)[item]['history']
        return None

    def _done_reason(self, item, content):
        event = self._latest_status_change(item, content['history'])
        if event is None or event['status'] != 'Done':
            return 'status-history-unavailable'
        done_at = p._timestamp(event['createdAt'])
        actor = (event['actor'] or {}).get('__typename')
        if event['wasAutomated'] is True or actor == 'Bot':
            return 'automation-done'
        if actor != 'User' or event['wasAutomated'] is not False:
            return 'status-actor-unknown'
        reopens = content['reopens']['nodes']
        if reopens == []:
            return 'human-done'
        reopen, = reopens
        reopened_at = p._timestamp(reopen['createdAt'])
        if reopened_at == done_at:
            return 'status-history-unavailable'
        return 'reopened-after-human-done' if reopened_at > done_at else 'human-done'

    def done_status_history(self, ids):
        reasons = {}
        history_errors = (s.Failure, IncompleteRead, AttributeError, KeyError, TypeError, ValueError)
        for start in range(0, len(ids), 25):
            batch = ids[start:start + 25]
            try:
                by_id = self._done_history(batch)
            except history_errors:
                by_id = {}
            for item in batch:
                try:
                    reasons[item] = self._done_reason(item, by_id[item])
                except history_errors:
                    reasons[item] = 'status-history-unavailable'
        return reasons

    def recheck_closed_statuses(self, item_urls, since):
        """Confirm late closures and their current Project status in the same read."""
        ids, confirmed = list(item_urls), set()
        for start in range(0, len(ids), 25):
            batch = ids[start:start + 25]
            try:
                nodes = self.cloud.gql('''query($ids:[ID!]!){nodes(ids:$ids){...on ProjectV2Item{
                    id project{id} status:fieldValueByName(name:"Status"){...on ProjectV2ItemFieldSingleSelectValue{name}}
                    content{...on Issue{url state closedAt}}
                }}}''', ids=batch)['nodes']
                if len(nodes) != len(batch):
                    continue
            except (s.Failure, IncompleteRead, KeyError, TypeError):
                continue
            for item, node in zip(batch, nodes):
                try:
                    issue = node['content']
                    url = item_urls[item]
                    if (node['id'] == item and node['project']['id'] == self.cloud.board
                            and node['status']['name'] == 'Done' and issue['url'] == url
                            and issue['state'] == 'CLOSED' and p._timestamp(issue['closedAt']) > since):
                        confirmed.add(url)
                except (s.Failure, KeyError, TypeError):
                    continue
        return confirmed

    def _verify_status_writes(self, targets, status_urls):
        ids = list(targets)
        nodes = self.cloud.gql('''query($ids:[ID!]!){nodes(ids:$ids){...on ProjectV2Item{
            id status:fieldValueByName(name:"Status"){...on ProjectV2ItemFieldSingleSelectValue{name}}
            content{...on Issue{number url state}}
        }}}''', ids=ids)['nodes']
        if [(node or {}).get('id') for node in nodes] != ids:
            raise s.Failure(FailureCode.GITHUB_PROJECT_STATUS_HISTORY_INCOMPLETE)
        done = {}
        for node in nodes:
            item = node['id']
            issue = node['content'] or {}
            expected = 'CLOSED' if targets[item] == 'Done' else 'OPEN'
            if (item not in status_urls or issue.get('state') != expected or issue.get('url') != status_urls[item]
                    or type(issue.get('number')) is not int):
                raise s.Failure(FailureCode.GITHUB_ISSUE_OR_PR_STATE_INVALID)
            if expected == 'OPEN' and (node['status'] or {}).get('name') == 'Done':
                done[item] = issue['number']
        history = self.done_status_history(list(done)) if done else {}
        held = {done[item]: reason for item, reason in history.items() if reason not in p.CLEARABLE_DONE}
        if held:
            p.report_preserved_done(held)
            raise s.Failure(FailureCode.GITHUB_PROJECT_STATUS_HISTORY_INCOMPLETE)

    def write_project(self, changes, fields, *, status_urls=None):
        for start in range(0, len(changes), 25):
            batch = changes[start:start + 25]
            done = [item for item, name, value in batch if name == p.STATUS and value == 'Done']
            if done and self.recent_status_edits(done):
                raise s.Failure('Project status changed during sync; retry to honor human override')
            targets = {item: value for item, name, value in batch if name == p.STATUS}
            if targets:
                self._verify_status_writes(targets, status_urls or {})
            args, mutations, types = {}, [], []
            for i, (item, name, value) in enumerate(batch):
                if name not in PROJECT_FIELDS:
                    raise s.Failure("Unexpected Project field write")
                field = fields[name]
                data = {"projectId": self.cloud.board, "itemId": item, "fieldId": field["id"]}
                if value is None:
                    mutation = "clearProjectV2ItemFieldValue"
                    input_type = "ClearProjectV2ItemFieldValueInput"
                else:
                    mutation = "updateProjectV2ItemFieldValue"
                    input_type = "UpdateProjectV2ItemFieldValueInput"
                    data["value"] = ({"text": value} if field["type"] == "TEXT" else
                                     {"singleSelectOptionId": field["options"][value]})
                types.append(f"$x{i}:{input_type}!")
                args[f"x{i}"] = data
                mutations.append(f"m{i}:{mutation}(input:$x{i}){{projectV2Item{{id}}}}")
            result = self.cloud.gql("mutation(" + ",".join(types) + "){" + " ".join(mutations) + "}", **args)
            if any((result.get(f"m{i}") or {}).get("projectV2Item", {}).get("id") != data["itemId"]
                   for i, data in enumerate(args.values())):
                raise s.Failure("Project field mutation readback mismatch")

    def set_assignees(self, number, logins):
        result = s.request("GitHub assignees", GITHUB + "repos/" + s.PUBLIC_REPO + "/issues/" + str(number),
                           self.issue_token, {"assignees": list(logins)}, method="PATCH")
        if {one["login"].lower() for one in result.get("assignees") or []} != set(logins):
            raise s.Failure(f"GitHub did not apply all assignees on issue {number}")

    def progress_table(self):
        ids = [one.get("table_id") or one.get("id") for one in self._collection(
            self.base + "/tables", ("items", "tables", "data"), 50)
            if (one.get("name") or one.get("table_name")) == PROGRESS]
        if len(ids) > 1:
            raise s.Failure(FailureCode.FEISHU_PROGRESS_TABLE_INVALID, "Duplicate 开发进度 table; choose one before syncing")
        if ids:
            self._progress_path(ids[0])
            return ids[0]
        return None

    def _progress_path(self, table):
        path = self._table(table)
        if path == self.feedback or table == self.cloud.members_table:
            raise s.Failure(FailureCode.FEISHU_PROGRESS_TABLE_INVALID, "Refusing to use an input table as 开发进度")
        return path

    def progress_records(self, table_id):
        return self._records(self._progress_path(table_id) + "/records", p.PROGRESS_FIELDS)

    def validate_progress_schema(self, table):
        fields = self._fields(self._progress_path(table))
        found = {}
        for field in progress_schema():
            name = field["name"]
            actual = fields.get(name, {})
            actual_type = field_type(actual)
            if name == p.LINK and actual_type == "url":
                actual_type = "text"
            if actual_type != field["type"] or (field.get("options") and
                    {one["name"] for one in field_options(actual)} != set(p.DEV.values())):
                raise s.Failure(FailureCode.FEISHU_PROGRESS_SCHEMA_INVALID,
                                f"Unexpected 开发进度 schema: {name} (type: {actual_type})")
            if name == p.OWNER and actual.get("multiple") is False:
                raise s.Failure(FailureCode.FEISHU_PROGRESS_SCHEMA_INVALID, "开发进度 负责人 must allow multiple people")
            field_id = actual.get("id") or actual.get("field_id")
            if not isinstance(field_id, str) or not re.fullmatch(r"fld[A-Za-z0-9]+", field_id):
                raise s.Failure(FailureCode.FEISHU_PROGRESS_SCHEMA_INVALID, "Missing development progress field ID: " + name)
            found[name] = field_id
        if len(set(found.values())) != len(found):
            raise s.Failure(FailureCode.FEISHU_PROGRESS_SCHEMA_INVALID, "Duplicate development progress field IDs")
        return found

    def write_progress(self, table_id, creates, updates):
        if any(not row.keys() <= set(p.PROGRESS_FIELDS) for row in [*creates, *updates.values()]):
            raise s.Failure("Unexpected 开发进度 write fields")
        if table_id != self.progress_table():
            raise s.Failure("The 开发进度 table changed before write")
        view = copy(self.cloud)
        view.path = self._progress_path(table_id) + "/records"
        expected = dict(updates)
        for start in range(0, len(creates), 50):
            batch = creates[start:start + 50]
            expected.update(zip(view.create_all(batch), batch, strict=True))
        items = list(updates.items())
        for start in range(0, len(items), 100):
            view.save_all(dict(items[start:start + 100]))
        for delay in (0, 1, 2, 4):
            if delay:
                time.sleep(delay)
            actual = dict(self.progress_records(table_id))
            if all(rid in actual and all(p.progress_value(key, actual[rid].get(key)) ==
                                        p.progress_value(key, value) for key, value in fields.items())
                   for rid, fields in expected.items()):
                print("Development progress readback verified:", len(expected))
                return
        raise s.Failure("Development progress readback mismatch; rerun read-only check")


def _quoted(text):
    return '"' + text + '"'
