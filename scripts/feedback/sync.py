"""One serialized pass over the mobe feedback table."""

import hashlib
import json
import os
import re
import sys
import time
from datetime import datetime, timezone
from enum import Enum, auto
from http.client import IncompleteRead
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import HTTPRedirectHandler, Request, build_opener

from .http_transport import feishu_error_code, fetch, make_request, operation, public_context

REPOSITORY_ID = 1362119863
PUBLIC_REPO = os.environ.get("GITHUB_REPOSITORY", "")
OWNER = PUBLIC_REPO.partition("/")[0]
REPO = f"{OWNER}/mobe-feedback"
LINK = f"https://github.com/{REPO}/issues/"
DEST = f"https://github.com/{PUBLIC_REPO}/issues/"
PROJECT_QUERY = f'organization(login:"{OWNER}"){{projectV2(number:1)'
ISSUE_URL_PATTERN = rf"https://github\.com/{re.escape(OWNER)}/(mobe(?:-feedback)?)/issues/"
PUBLIC = [
    "遇到了什么问题？",
    "问题出现在哪一步？",
    "当时做了什么？发生了什么？",
    "原本希望发生什么？",
    "操作系统",
    "mobe 版本",
    "是否影响继续使用？",
]
KEY, STATUS, URL, NUM, ITEM, ERROR = [
    "反馈编号",
    "同步状态",
    "GitHub Issue 链接",
    "GitHub Issue ID",
    "看板条目 ID",
    "最近同步错误",
]
GH_STATE = "GitHub 状态"
FIELDS = PUBLIC + [GH_STATE, KEY, STATUS, URL, NUM, ITEM, ERROR, "问题类别", "优先级"]
GH_PREFIX = "GH-"
COMMENTS, LATEST = "GitHub 评论数", "GitHub 最新评论"
OPTIONAL = [COMMENTS, LATEST]
PM_FIELDS = ["处理状态", "优先级", "负责人", "解决版本"]
LABEL_MAP = {"bug": "故障", "enhancement": "体验优化"}


class FailureCode(Enum):
    """Fixed diagnostics permitted in public feedback workflow logs."""

    FEEDBACK_MODE_INVALID = auto()
    FEEDBACK_WRITES_DISABLED = auto()
    FEEDBACK_CONFIG_INVALID = auto()
    FEEDBACK_HTTP_ERROR = auto()
    FEEDBACK_AUDIT_SCHEMA_ERROR = auto()
    FEEDBACK_CONSISTENCY_REGRESSION = auto()
    FEEDBACK_REVIEW_FIELD_INVALID = auto()
    FEEDBACK_REVIEW_READBACK_MISMATCH = auto()
    FEISHU_APP_CONFIG_MISSING = auto()
    FEISHU_WIKI_TARGET_INVALID = auto()
    FEISHU_API_ERROR = auto()
    FEISHU_TRANSPORT_ERROR = auto()
    FEISHU_RESPONSE_SHAPE_INVALID = auto()
    FEISHU_TABLE_INVALID = auto()
    FEISHU_METADATA_PAGINATION_INCOMPLETE = auto()
    FEISHU_FIELD_NAMES_INVALID = auto()
    FEISHU_RECORD_FIELDS_INVALID = auto()
    FEISHU_RECORD_ID_INVALID = auto()
    FEISHU_RECORD_PAGINATION_INCOMPLETE = auto()
    FEISHU_RECORD_LIST_CHANGED = auto()
    FEISHU_OWNER_FIELD_INVALID = auto()
    FEISHU_PM_SCHEMA_INVALID = auto()
    FEISHU_PM_VALUE_INVALID = auto()
    FEISHU_OWNER_VALUE_INVALID = auto()
    FEISHU_PROGRESS_TABLE_INVALID = auto()
    FEISHU_PROGRESS_SCHEMA_INVALID = auto()
    GITHUB_REPOSITORY_ACCESS_MISSING = auto()
    GITHUB_PROJECT_ACCESS_MISSING = auto()
    GITHUB_GRAPHQL_ERROR = auto()
    GITHUB_TRANSPORT_ERROR = auto()
    GITHUB_ISSUE_LIST_INVALID = auto()
    GITHUB_PR_LIST_INVALID = auto()
    GITHUB_PR_PAGINATION_INCOMPLETE = auto()
    GITHUB_PR_FILES_INCOMPLETE = auto()
    GITHUB_PROJECT_PAGINATION_INCOMPLETE = auto()
    GITHUB_PROJECT_SCHEMA_INVALID = auto()
    GITHUB_PROJECT_ITEM_DUPLICATE = auto()
    GITHUB_PROJECT_STATUS_HISTORY_INCOMPLETE = auto()
    GITHUB_ISSUE_OR_PR_STATE_INVALID = auto()


class Failure(Exception):
    public_context = ''

    def __init__(self, reason, detail=None):
        self.public_code = None
        if isinstance(reason, FailureCode):
            self.public_code = reason
            reason = detail or reason.name
        super().__init__(reason)


class FeishuFailure(Failure):
    def __init__(self, code):
        super().__init__(FailureCode.FEISHU_API_ERROR, f"FEISHU_API_ERROR {code}")
        self.code = code


class HttpFailure(Failure):
    def __init__(self, service, status, extra="", *, code=None):
        super().__init__(FailureCode.FEEDBACK_HTTP_ERROR, f"{service} HTTP {status}{extra}")
        self.status = status
        self.code = code


def require_public_repository():
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9-]{0,38}/mobe", PUBLIC_REPO):
        raise Failure(FailureCode.GITHUB_REPOSITORY_ACCESS_MISSING)


def issue_ref(url):
    match = re.fullmatch(ISSUE_URL_PATTERN + r"([1-9][0-9]*)", str(url or "").strip())
    return (match[1], int(match[2])) if match else None


def state_value(state, reason):
    state, reason = (state or "").upper(), (reason or "").upper()
    if state == "OPEN":
        return "已重新打开" if reason == "REOPENED" else "打开"
    if state == "CLOSED":
        return {
            "COMPLETED": "已关闭（完成）",
            "NOT_PLANNED": "已关闭（不计划处理）",
            "DUPLICATE": "已关闭（重复）",
        }.get(reason, "已关闭")
    return None


def feishu_credentials():
    app_id = os.environ.get("FEISHU_SYNC_APP_ID", "").strip()
    app_secret = os.environ.get("FEISHU_SYNC_APP_SECRET", "")
    if not app_id or not app_secret.strip():
        raise Failure(FailureCode.FEISHU_APP_CONFIG_MISSING)
    return app_id, app_secret


def feedback_config():
    try:
        config = json.loads(os.environ.get("FEEDBACK_CONFIG", ""))
    except ValueError:
        raise Failure(FailureCode.FEEDBACK_CONFIG_INVALID) from None
    keys = ("wiki_node_token", "feedback_table_id", "members_table_id")
    if not isinstance(config, dict) or any(
        not isinstance(config.get(name), str)
        or not re.fullmatch(r"[A-Za-z0-9]{1,100}", config[name])
        for name in keys
    ):
        raise Failure(FailureCode.FEEDBACK_CONFIG_INVALID)
    wiki, feedback, members = (config[name] for name in keys)
    if not feedback.startswith("tbl") or not members.startswith("tbl") or feedback == members:
        raise Failure(FailureCode.FEEDBACK_CONFIG_INVALID)
    return wiki, feedback, members


def rows(page, wanted=None):
    wanted = FIELDS if wanted is None else wanted
    names = page["fields"]
    if set(names) != set(wanted) or len(names) != len(wanted):
        missing = "/".join(sorted(set(wanted) - set(names))) or "none"
        unexpected = len(set(names) - set(wanted))
        raise Failure(
            FailureCode.FEISHU_RECORD_FIELDS_INVALID,
            f"Feishu field mismatch (missing requested fields: {missing}; "
            f"unexpected count: {unexpected}; returned: {len(names)})",
        )
    if len(set(page["record_id_list"])) != len(page["record_id_list"]):
        raise Failure(FailureCode.FEISHU_RECORD_LIST_CHANGED, "Repeated Feishu row")
    for rid, data in zip(page["record_id_list"], page["data"], strict=True):
        if not re.fullmatch("rec[A-Za-z0-9]+", rid):
            raise Failure(FailureCode.FEISHU_RECORD_ID_INVALID, "Invalid record ID")
        yield rid, dict(zip(names, data, strict=True))


def cell(value):
    if isinstance(value, list):
        return " ".join(cell(v) for v in value)
    if isinstance(value, dict):
        return cell(
            value.get("link")
            or value.get("url")
            or value.get("text")
            or value.get("name")
        )
    text = str(value or "").strip()
    match = re.fullmatch(
        rf"\[[^\[\]\n]*\]\(({ISSUE_URL_PATTERN}[0-9]+)\)",
        text,
    )
    return match[1] if match else text


RISK = re.compile(
    r"@|//|www\.|(?:\d[ -]?){9}|(?:sk-|gh[pousr]_|github_pat_|xox[baprs]-)|"
    r"password|密码|密钥|验证码|bearer\s|private key|[a-z0-9_=-]{28,}|"
    r"(?:token|secret|api[_ -]?key|authorization)\s*[:= ]\s*\S+|"
    r"微信|手机号|邮箱|身份证|/Users/|/home/|\b(?:\d{1,3}\.){3}\d{1,3}\b",
    re.IGNORECASE,
)
REVIEW = "请查重并审核脱敏摘要，再关联 mobe 主仓库"
AUTO_REPORT_CLAIM = "自动发布已预约: "
AUTO_REPORT_RISK = "自动发布风险检查未通过，请审核脱敏摘要"


def generated_feedback_key(rid):
    _, table, _ = feedback_config()
    return "FB-" + hashlib.sha256(f"{table}/{rid}".encode()).hexdigest()[:20]


def validate_pending(records, key):
    matches = [(rid, row) for rid, row in records if cell(row.get(KEY)) == key]
    if len(matches) != 1:
        raise Failure("Missing or ambiguous review")
    rid, row = matches[0]
    if (
        key != generated_feedback_key(rid)
        or any(cell(row.get(k)) for k in [URL, NUM, ITEM])
        or cell(row.get(ERROR)) not in (REVIEW, AUTO_REPORT_RISK)
        or cell(row.get(STATUS)) != "需人工检查"
    ):
        raise Failure("Feedback is not waiting for review")
    return rid, row


def route(api, records, plan, check):
    changes = {}
    targets = {}
    found = set()
    tasks = []
    for rid, row in records:
        key = cell(row.get(KEY))
        link = cell(row.get(URL))
        num = cell(row.get(NUM))
        if key not in plan:
            if (
                not (key or link or num or cell(row.get(ITEM)) or cell(row.get(ERROR)))
                and cell(row.get(STATUS)) in ("", "待同步")
                and cell(row.get(PUBLIC[0]))
            ):
                generated = generated_feedback_key(rid)
                changes[rid] = {KEY: generated, STATUS: ["需人工检查"], ERROR: REVIEW}
            continue
        if key in found:
            raise Failure("Duplicate feedback key")
        found.add(key)
        old, old_id, new, new_id = plan[key]
        if (
            not all(type(n) is int and n >= 0 for n in (old, old_id, new, new_id))
            or not new
            or not new_id
        ):
            raise Failure("Invalid mapping")
        if (
            (link, num) == (DEST + str(new), str(new_id))
            and cell(row.get(ITEM))
            and cell(row.get(STATUS)) == "已加入看板"
        ):
            continue
        if old:
            if not old_id or (link, num) != (LINK + str(old), str(old_id)):
                raise Failure(
                    f"Legacy reference mismatch at {old}: url type={type(row.get(URL)).__name__} len={len(link)} contains expected={LINK + str(old) in link} id matches={num == str(old_id)}"
                )
        else:
            if old_id:
                raise Failure("Invalid legacy ID")
            validate_pending(records, key)
        if new not in targets:
            targets[new] = api.target(new)
        issue = targets[new]
        if (
            "pull_request" in issue
            or issue["id"] != new_id
            or issue["html_url"] != DEST + str(new)
        ):
            raise Failure("Target mismatch")
        tasks.append((rid, new, issue))
    if found != set(plan):
        raise Failure("Feedback key missing")
    items = {}
    for rid, new, issue in tasks:
        if check:
            continue
        if new not in items:
            items[new] = api.add(issue)
        if not items[new]:
            raise Failure("Project item missing")
        changes[rid] = {
            URL: issue["html_url"],
            NUM: issue["id"],
            ITEM: items[new],
            STATUS: ["已加入看板"],
            ERROR: None,
        }
    print(
        "Verified mappings:",
        len(found),
        "to link:",
        len(tasks),
        "new reviews:",
        len(changes) - (0 if check else len(tasks)),
    )
    return changes


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def http_failure(service, error, origin, phase):
    with error:
        code = feishu_error_code(error) if service.startswith('Feishu ') else None
    failure = HttpFailure(service, error.code, code=code)
    failure.public_context = public_context(origin, phase, error.code)
    return failure


def request(service, url, token=None, body=None, *, method=None):
    req = make_request(url, token, body, method)
    origin, phase = operation(req)
    try:
        return fetch(build_opener(NoRedirect), req, json.load, phase=phase)
    except HTTPError as e:
        raise http_failure(service, e, origin, phase) from None
    except (OSError, ValueError, IncompleteRead):
        code = FailureCode.FEISHU_TRANSPORT_ERROR if origin == 'feishu' else FailureCode.GITHUB_TRANSPORT_ERROR
        failure = Failure(code, service + " transport error")
        failure.public_context = public_context(origin, phase)
        raise failure from None


class Cloud:
    def feishu(self, path, body=None):
        d = request(
            "Feishu " + path.split("?")[0].split("/")[-1],
            "https://open.feishu.cn/open-apis/" + path,
            self.access,
            body,
        )
        if d.get("code") != 0:
            code = d.get("code")
            raise FeishuFailure(code if type(code) is int else -1)
        return d.get("data", d)

    def gql(self, query, **variables):
        out = request(
            "GitHub project",
            "https://api.github.com/graphql",
            self.project_token,
            {"query": query, "variables": variables},
        )
        if out.get("errors") or not out.get("data"):
            raise Failure(FailureCode.GITHUB_GRAPHQL_ERROR)
        return out["data"]

    def __init__(self, *, check=False):
        self.gh = os.environ["GH_TOKEN"]
        self.project_token = os.environ["PROJECT_TOKEN"]
        self.check = check
        self.access = None
        wiki, feedback, self.members_table = feedback_config()
        require_public_repository()
        app_id, app_secret = feishu_credentials()
        auth = self.feishu("auth/v3/tenant_access_token/internal", {
            "app_id": app_id, "app_secret": app_secret,
        })
        self.access = auth["tenant_access_token"]
        node = self.feishu("wiki/v2/spaces/get_node?" + urlencode({"token": wiki}))["node"]
        if node["obj_type"] != "bitable" or not re.fullmatch("[a-zA-Z0-9]+", node["obj_token"]):
            raise Failure(FailureCode.FEISHU_WIKI_TARGET_INVALID)
        self.path = f"base/v3/bases/{node['obj_token']}/tables/{feedback}/records"
        self.field_names = list(FIELDS)

    def check_board(self):
        project = self.gql(
            "query { " + PROJECT_QUERY + "{id viewerCanUpdate}} "
            f'repository(owner:"{OWNER}",name:"mobe"){{databaseId}} }}'
        )
        if (project.get("repository") or {}).get("databaseId") != REPOSITORY_ID:
            raise Failure(FailureCode.GITHUB_REPOSITORY_ACCESS_MISSING)
        board = (project.get("organization") or {}).get("projectV2")
        if not board or (not self.check and not board["viewerCanUpdate"]):
            raise Failure(FailureCode.GITHUB_PROJECT_ACCESS_MISSING)
        self.board = board["id"]

    def comment_fields(self):
        """Return the optional fields found, or None if the probe is inconclusive."""
        try:
            data = self.feishu(
                self.path.replace("/records", "/fields") + "?page_size=100"
            )
            items = data.get("items", data.get("fields")) if isinstance(data, dict) else None
            if not isinstance(items, list) or any(not isinstance(one, dict) for one in items):
                raise Failure("FEEDBACK_COMMENT_FIELDS_UNAVAILABLE")
            names = [one.get("field_name") or one.get("name") for one in items]
            if any(not isinstance(name, str) or not name for name in names):
                raise Failure("FEEDBACK_COMMENT_FIELDS_UNAVAILABLE")
            present = [name for name in OPTIONAL if name in names]
            if data.get("has_more") and len(present) < len(OPTIONAL):
                raise Failure("FEEDBACK_COMMENT_FIELDS_UNAVAILABLE")
            return present
        except Failure:
            print("FEEDBACK_COMMENT_FIELDS_UNAVAILABLE")
            return None

    def records(self):
        offset = 0
        while True:
            page = self.feishu(
                self.path
                + "?"
                + urlencode(
                    {"field_id": self.field_names, "offset": offset, "limit": 100},
                    doseq=True,
                )
            )
            yield from rows(page, self.field_names)
            if not page["has_more"]:
                return
            if not page["data"]:
                raise Failure(FailureCode.FEISHU_RECORD_PAGINATION_INCOMPLETE, "Empty page")
            offset += len(page["data"])

    def target(self, number):
        return request(
            "Target issue",
            f"https://api.github.com/repos/{PUBLIC_REPO}/issues/{number}",
            self.gh,
        )

    def request_json(self, url):
        return request("GitHub issue", url, self.gh)

    def redirect_location(self, url):
        req = Request(url, headers={"User-Agent": "mobe-feedback-sync"})
        try:
            return fetch(build_opener(NoRedirect), req, lambda _: None, phase='read')
        except HTTPError as e:
            if e.code not in (301, 302, 303, 307, 308):
                raise http_failure('GitHub redirect lookup', e, 'github-rest', 'read') from None
            with e:
                return (e.headers or {}).get("Location")

    def mobe_issues(self):
        out, page = [], 1
        while True:
            batch = request(
                "GitHub issues",
                "https://api.github.com/repos/"
                + PUBLIC_REPO
                + "/issues?state=all&sort=created&direction=asc&per_page=100&page="
                + str(page),
                self.gh,
            )
            if not isinstance(batch, list):
                raise Failure(FailureCode.GITHUB_ISSUE_LIST_INVALID)
            if any(not isinstance(one, dict) or type(one.get("number")) is not int
                   or one["number"] < 1 for one in batch):
                raise Failure(FailureCode.GITHUB_ISSUE_LIST_INVALID)
            out += [one for one in batch if "pull_request" not in one]
            self.issues_truncated = page >= 100 and len(batch) == 100
            if len(batch) < 100 or page >= 100:
                if len({one["number"] for one in out}) != len(out):
                    raise Failure(FailureCode.GITHUB_ISSUE_LIST_INVALID)
                return out
            page += 1

    def latest_comment(self, number):
        last, page = None, 1
        while True:
            batch = request(
                "GitHub comments",
                "https://api.github.com/repos/"
                + PUBLIC_REPO
                + "/issues/"
                + str(number)
                + "/comments?per_page=100&page="
                + str(page),
                self.gh,
            )
            if not isinstance(batch, list):
                raise Failure("GitHub comments listing")
            if batch:
                last = batch[-1]
            if len(batch) < 100 or page >= 10:
                break
            page += 1
        if not last:
            return None
        text = " ".join(str(last.get("body") or "").split())[:120]
        return ((last.get("user") or {}).get("login") or "") + ": " + text

    def board_items(self):
        items, cursor = {}, None
        query = 'query($c:String){' + PROJECT_QUERY + (
            '{items(first:100,after:$c){nodes{id content{... on Issue{url}}}'
            'pageInfo{hasNextPage endCursor}}}}}'
        )
        for _ in range(100):
            data = self.gql(query, c=cursor)
            node = data["organization"]["projectV2"]["items"]
            for one in node["nodes"]:
                content = one.get("content") or {}
                if content.get("url"):
                    items[content["url"]] = one["id"]
            if not node["pageInfo"]["hasNextPage"]:
                return items
            cursor = node["pageInfo"]["endCursor"]
        raise Failure(FailureCode.GITHUB_PROJECT_PAGINATION_INCOMPLETE, "Project items pagination")

    def save_all(self, changes):
        result = self.feishu(self.path + "/batch_update", {"update_records": changes})
        if result and result.get("ignored_fields"):
            raise Failure("Ignored fields")

    def create_all(self, payload):
        result = self.feishu(
            self.path + "/batch_create", {"create_records": payload}
        )
        data = result if isinstance(result, dict) else {}
        rows_out = None
        for key in ("records", "items", "record_id_list"):
            value = data.get(key)
            if isinstance(value, list):
                rows_out = value
                break
        rids = []
        if rows_out and all(isinstance(one, str) for one in rows_out):
            rids = list(rows_out)
        elif rows_out:
            for one in rows_out:
                if isinstance(one, dict):
                    rids.append(one.get("record_id") or one.get("recordId") or one.get("id"))
        rids = [
            one
            for one in rids
            if isinstance(one, str) and re.fullmatch("rec[A-Za-z0-9]+", one)
        ]
        if len(rids) != len(payload):
            raise Failure(
                "Create response mismatch: keys="
                + ",".join(sorted(str(k) for k in data.keys()))
                + f" got={len(rids)} want={len(payload)}"
            )
        return rids

    def add(self, issue):
        data = self.gql(
            "mutation($p:ID!,$i:ID!){addProjectV2ItemById(input:{projectId:$p,contentId:$i}){item{id}}}",
            p=self.board,
            i=issue["node_id"],
        )
        return data["addProjectV2ItemById"]["item"]["id"]


def matches_cell(actual, expected):
    if isinstance(expected, list) and expected and isinstance(expected[0], dict) and 'id' in expected[0]:
        from .phase3 import normalize_people
        return normalize_people(actual) == normalize_people(expected)
    return cell(actual) == cell(expected)


def verify_batch(api, batch, wait=time.sleep):
    for delay in [0, 2, 4, 8, 16]:
        if delay:
            wait(delay)
        rows_now = list(api.records())
        actual = dict(rows_now)
        if len(actual) != len(rows_now):
            raise Failure("Repeated row on readback")
        if all(
            rid in actual
            and all(
                matches_cell(actual[rid].get(name), value)
                for name, value in fields.items()
            )
            for rid, fields in batch.items()
        ):
            print("Readback verified:", len(batch))
            return
    raise Failure("Readback mismatch. Check before retry.")


def verify_board(api, expected):
    data = api.gql(
        "query($ids:[ID!]!){nodes(ids:$ids){... on ProjectV2Item{id project{id} content{... on Issue{url}}}}}",
        ids=list(expected),
    )
    actual = {
        item["id"]: item["content"]["url"]
        for item in data["nodes"]
        if item and item.get("content") and item["project"]["id"] == api.board
    }
    if actual != expected:
        raise Failure("Board issue mismatch")
    print("Board verified:", len(actual))


def read_states(api, records, changes, *, expected=None):
    """Only project items whose issue URL agrees with Feishu may update this column."""
    grouped = {}
    for rid, original in records:
        row = original | changes.get(rid, {})
        item = cell(row.get(ITEM))
        link = cell(row.get(URL))
        if (
            not item
            or cell(row.get(STATUS)) != "已加入看板"
            or not re.fullmatch(re.escape(DEST) + r"[1-9][0-9]*", link)
        ):
            continue
        grouped.setdefault(item, []).append((rid, link, cell(row.get(GH_STATE))))
    updates = {}
    skipped = 0
    for pos in range(0, len(grouped), 70):
        ids = list(grouped)[pos : pos + 70]
        result = api.gql(
            "query($ids:[ID!]!){nodes(ids:$ids){... on ProjectV2Item{id project{id} content{... on Issue{url state stateReason updatedAt}}}}}",
            ids=ids,
        )
        targets = {
            i["id"]: i.get("content")
            for i in result["nodes"]
            if i and i.get("project", {}).get("id") == api.board
        }
        for item in ids:
            issue = targets.get(item) or {}
            value = state_value(issue.get("state"), issue.get("stateReason"))
            if value is None:
                skipped += 1
                continue
            for rid, link, current in grouped[item]:
                if issue.get("url") != link:
                    skipped += 1
                else:
                    if expected is not None:
                        expected[rid] = (value, link, issue.get("updatedAt"))
                    if current != value:
                        updates[rid] = {GH_STATE: value}
    print(
        "GitHub states: items",
        len(grouped),
        "changes",
        len(updates),
        "skipped",
        skipped,
    )
    return updates


def assert_no_pm_fields(changes):
    for rid, fields in changes.items():
        if any(name in fields for name in PM_FIELDS):
            raise Failure("PM fields must never be written: " + rid)


def linked_ids(records, plan):
    ids, numbers = set(), set()
    for _, row in records:
        num = cell(row.get(NUM))
        if num.isdigit():
            ids.add(int(num))
        ref = issue_ref(cell(row.get(URL)))
        if ref and ref[0] == "mobe":
            numbers.add(ref[1])
    for value in plan.values():
        ids.update(one for one in (value[1], value[3]) if one)
    return ids, numbers


def plan_creations(records, issues, plan):
    ids, numbers = linked_ids(records, plan)
    reserved = {cell(row.get(ERROR)).removeprefix(AUTO_REPORT_CLAIM) for _, row in records
                if not cell(row.get(URL)) and cell(row.get(ERROR)).startswith(AUTO_REPORT_CLAIM)}
    todo = [
        issue
        for issue in issues
        if issue["id"] not in ids and issue["number"] not in numbers
        and not reserved.intersection((issue.get("body") or "").splitlines())
    ]
    todo.sort(key=lambda one: one["number"])
    return todo


def label_pick(issue, table):
    names = {one.get("name") for one in issue.get("labels") or []}
    return next((value for label, value in table.items() if label in names), None)


def issue_record(issue, item, comments, latest=None):
    fields = {
        PUBLIC[0]: issue["title"],
        KEY: GH_PREFIX + str(issue["number"]),
        URL: issue["html_url"],
        NUM: issue["id"],
        ITEM: item,
        STATUS: ["已加入看板"],
        GH_STATE: state_value(issue.get("state"), issue.get("state_reason", issue.get("stateReason"))),
    }
    category = label_pick(issue, LABEL_MAP)
    if category:
        fields["问题类别"] = [category]
    if comments:
        fields[COMMENTS] = issue.get("comments") or 0
        if latest:
            fields[LATEST] = latest
    return fields


def create_missing(api, todo, board, comments, check, *, seeds=None):
    if check or not todo:
        return
    seeds = seeds or {}
    owner_name = '负责人'
    if any(owner_name in fields for fields in seeds.values()):
        from .phase3_cloud import PhaseCloud
        owner_name = PhaseCloud(api)._feedback_projection()[0]
    original_fields = api.field_names
    if seeds:
        api.field_names = list(original_fields)
    created = []
    for start in range(0, len(todo), 50):
        payload = []
        for issue in todo[start : start + 50]:
            item = board.get(issue["html_url"]) or api.add(issue)
            if not item:
                raise Failure("Project item missing")
            latest = (
                api.latest_comment(issue["number"])
                if comments and issue.get("comments")
                else None
            )
            fields = issue_record(issue, item, comments, latest)
            seed = seeds.get(issue['number'], {})
            if not seed.keys() <= set(PM_FIELDS):
                raise Failure('Unexpected GH row seed field')
            for name, value in seed.items():
                field = owner_name if name == '负责人' else name
                fields[field] = value
                if field not in api.field_names:
                    api.field_names.append(field)
            payload.append(fields)
        rids = api.create_all(payload)
        created += list(zip(rids, payload))
    for start in range(0, len(created), 100):
        verify_batch(api, dict(created[start : start + 100]))
    items = {fields[ITEM]: fields[URL] for _, fields in created}
    for start in range(0, len(items), 100):
        verify_board(api, dict(list(items.items())[start : start + 100]))
    api.field_names = original_fields
    print("Created records:", len(created))
    return created


def title_updates(records, issues, changes):
    by_number = {issue["number"]: issue for issue in issues}
    updates = {}
    for rid, row in records:
        if not cell(row.get(KEY)).startswith(GH_PREFIX):
            continue
        ref = issue_ref(cell(row.get(URL)))
        issue = by_number.get(ref[1]) if ref and ref[0] == "mobe" else None
        if issue and cell(row.get(PUBLIC[0])) != issue["title"]:
            updates.setdefault(rid, {})[PUBLIC[0]] = issue["title"]
    return updates


def comment_updates(api, records, issues, comments, check, changes):
    if not comments:
        return
    by_url = {issue["html_url"]: issue for issue in issues}
    grouped = {}
    for rid, original in records:
        row = original | changes.get(rid, {})
        link = cell(row.get(URL))
        if (
            not cell(row.get(ITEM))
            or cell(row.get(STATUS)) != "已加入看板"
            or not re.fullmatch(re.escape(DEST) + r"[1-9][0-9]*", link)
        ):
            continue
        issue = by_url.get(link)
        if issue:
            grouped.setdefault(issue["number"], []).append((rid, row, issue))
    fetched = {}
    for number, group in grouped.items():
        rid, row, issue = group[0]
        count = issue.get("comments") or 0
        if cell(row.get(COMMENTS)) == str(count):
            continue
        latest = None
        if count and not check:
            latest = fetched.get(number)
            if latest is None:
                latest = api.latest_comment(number)
                fetched[number] = latest
        for rid, _, _ in group:
            changes.setdefault(rid, {}).update({COMMENTS: count, LATEST: latest})


def find_mobe_rows(records, number, changes):
    """Rows whose URL or history mapping point at one mobe issue number."""
    found = []
    for rid, original in records:
        row = original | changes.get(rid, {})
        ref = issue_ref(cell(row.get(URL)))
        if ref and ref[0] == "mobe" and ref[1] == number:
            found.append((rid, row))
    return found


def resolve_issue(api, number):
    """Fetch one public issue; returns (issue, redirect_url_or_None)."""
    path = "https://api.github.com/repos/" + PUBLIC_REPO + "/issues/" + str(number)
    try:
        return api.request_json(path), None
    except Failure as failure:
        if "HTTP 404" in str(failure) or "HTTP 410" in str(failure):
            return None, None
        if "HTTP 301" in str(failure) or "HTTP 302" in str(failure):
            location = api.redirect_location(path)
            if location and re.fullmatch(r"https://api\.github\.com/(?:repositories/[0-9]+|repos/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)/issues/[1-9][0-9]*", location):
                return api.request_json(location), location
        raise


def missing_issue_updates(api, records, listed):
    resolved, updates = {}, {}
    for rid, row in records:
        ref = issue_ref(cell(row.get(URL)))
        if not ref or ref[0] != "mobe" or ref[1] in listed or cell(row.get(GH_STATE)) == "已删除":
            continue
        number = ref[1]
        if number not in resolved:
            resolved[number] = resolve_issue(api, number)
        issue, redirect = resolved[number]
        if issue is None:
            updates[rid] = {GH_STATE: "已删除"}
        elif redirect and "pull_request" not in issue and cell(row.get(NUM)) == str(issue.get("id")):
            url = issue.get("html_url", "")
            if re.fullmatch(r"https://github\.com/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+/issues/[1-9][0-9]*", url):
                updates[rid] = {URL: url}
    return updates


def dispatch(api):
    """Apply the current state of one issue to its feedback rows."""
    number = int(os.environ["DISPATCH_NUMBER"])
    issue, location = resolve_issue(api, number)
    plan = {}
    present = api.comment_fields()
    comments = set(OPTIONAL).issubset(present or ())
    api.field_names = FIELDS + OPTIONAL if comments else list(FIELDS)
    records = list(api.records())
    if issue is None:
        changes = {}
        for rid, row in find_mobe_rows(records, number, changes):
            if cell(row.get(GH_STATE)) != "已删除":
                changes[rid] = {GH_STATE: "已删除"}
        assert_no_pm_fields(changes)
        if changes:
            api.save_all(changes)
            verify_batch(api, changes)
        print("Dispatch deleted:", number, "rows:", len(changes))
        return
    changes = {}
    if location:
        print("Dispatch transferred:", number)
        for rid, row in find_mobe_rows(records, number, changes):
            if cell(row.get(URL)) != issue["html_url"]:
                changes.setdefault(rid, {})[URL] = issue["html_url"]
    board = api.board_items()
    create_missing(api, plan_creations(records, [issue], plan), board, comments, False)
    for rid, row in find_mobe_rows(records, number, changes):
        if cell(row.get(KEY)).startswith(GH_PREFIX) and cell(
            row.get(PUBLIC[0])
        ) != issue["title"]:
            changes.setdefault(rid, {})[PUBLIC[0]] = issue["title"]
    value = state_value(issue.get("state"), issue.get("stateReason"))
    if value:
        for rid, row in find_mobe_rows(records, number, changes):
            if cell(row.get(GH_STATE)) != value:
                changes.setdefault(rid, {})[GH_STATE] = value
    comment_updates(api, records, [issue], comments, False, changes)
    assert_no_pm_fields(changes)
    if changes:
        current = dict(api.records())
        api.save_all(changes)
        verify_batch(api, changes)
        if any(
            any(
                cell(current.get(rid).get(name)) != cell(row.get(name))
                for name in PM_FIELDS
            )
            for rid, row in find_mobe_rows(records, number, changes)
        ):
            raise Failure("PM fields changed during dispatch")
    print("Dispatch applied:", number, "changes:", len(changes))


def write_step_summary(text):
    if step := os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(step, "a", encoding="utf-8") as handle:
            handle.write(text + "\n")


def main(api=None, *, check=None, phase3=False):
    if check is None:
        check = "--check" in sys.argv
    if api is None:
        api = Cloud()
    present = api.comment_fields()
    comments = set(OPTIONAL).issubset(present or ())
    if present is None:
        status = "read failed"
    elif comments:
        status = "configured"
    else:
        status = "not configured"
        if present:
            print("Comment fields incomplete")
    write_step_summary(f"\n- Comment fields: {status}\n")
    api.field_names = FIELDS + OPTIONAL if comments else list(FIELDS)
    records = list(api.records())
    if len(dict(records)) != len(records):
        raise Failure(FailureCode.FEISHU_RECORD_LIST_CHANGED, "Feishu pagination changed; retry later")
    if not getattr(api, "board", None):
        api.check_board()
    plan = {}
    print(
        "Rows:",
        len(records),
        "primary:",
        sum(cell(r.get(URL)).startswith(DEST) for _, r in records),
        "legacy:",
        sum(cell(r.get(URL)).startswith(LINK) for _, r in records),
    )
    seeds = None
    if phase3:
        from .phase3 import legacy_preflight
        from .phase3_cloud import PhaseCloud
        seeds = legacy_preflight(PhaseCloud(api), plan, check=check)
    changes = route(api, records, plan, check)
    read_started_at = datetime.now(timezone.utc)
    issues = api.mobe_issues()
    board = api.board_items()
    if not getattr(api, "issues_truncated", False):
        listed = {one["number"] for one in issues}
        changes.update(missing_issue_updates(api, records, listed))
    todo = plan_creations(records, issues, plan)
    print(
        "Issues:",
        len(issues),
        "to create:",
        len(todo),
        "planned:",
        " ".join(str(one["number"]) for one in todo),
    )
    created = create_missing(api, todo, board, comments, check, seeds=seeds) or []
    changes.update(title_updates(records, issues, changes))
    versions = {one["html_url"]: one.get("updated_at") for one in todo}
    expected_states = {rid: (fields[GH_STATE], fields[URL], versions[fields[URL]]) for rid, fields in created}
    for rid, fields in read_states(api, records, changes, expected=expected_states).items():
        changes.setdefault(rid, {}).update(fields)
    comment_updates(api, records, issues, comments, check, changes)
    assert_no_pm_fields(changes)
    if check:
        print("Planned row updates:", len(changes))
        return issues, expected_states, read_started_at
    before = dict(records)
    for start in range(0, len(changes), 100):
        batch = dict(list(changes.items())[start : start + 100])
        current = dict(api.records())
        if any(current.get(rid) != before[rid] for rid in batch):
            raise Failure("Rows changed. Retry after checking edits.")
        api.save_all(batch)
        verify_batch(api, batch)
        verify_board_items = {
            fields[ITEM]: fields[URL] for fields in batch.values() if ITEM in fields
        }
        if verify_board_items:
            verify_board(api, verify_board_items)
    return issues, expected_states, read_started_at
