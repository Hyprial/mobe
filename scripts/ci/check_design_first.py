"""Check the design PR and discussion issue against the live GitHub PR and file list."""

import argparse
import fnmatch
import json
import os
import re
import subprocess
import sys
from collections.abc import Callable
from datetime import datetime
from pathlib import Path

if __package__:
    from .check_pr_hygiene import dependabot_body_exempt
else:
    from check_pr_hygiene import dependabot_body_exempt

FLOW = json.loads((Path(__file__).resolve().parents[2] / ".github/git-flow.json").read_text())
DEV = FLOW["integration"]["branch"]
RELEASE = FLOW["release"]
PRODUCT = ("src/", "gui/src/", "sidecar/", "clients/", "contract/")
TYPE = re.compile(r"([a-z-]+)(?:\([^)]+\))?!?:", re.IGNORECASE)
TRAILER = re.compile(r" {0,3}(Issue|Design-PR|Part-of|Closes):[ \t]*#([1-9][0-9]*)[ \t]*")
DECLARATION = re.compile(r" {0,3}(Issue|Design-PR|Part-of|Closes)\s*:", re.IGNORECASE)
OTHER_ACTION = re.compile(
    r"\b(?:part-of|close[sd]?|fix(?:es|ed)?|resolve[sd]?):?\s+"
    r"(?:(?:[\w.-]+/[\w.-]+)?#|https://github\.com/[\w.-]+/[\w.-]+/issues/)\d+", re.I,
)
ROLES = {"design", "impl"}
FENCE = re.compile(r" {0,3}(`{3,}|~{3,})(.*)")
EXAMPLE = """请在 PR 正文末尾逐行填写本仓库的实际编号，编辑后会自动重查。例如：

Design-PR: #123
Issue: #456
Part-of: #456

最后一片把 Part-of 换成 Closes；无需设计的 PR 可省略 Design-PR。详见 CONTRIBUTING.md「设计先行」。"""


DELIVERY_RULE_PR = 1320
DELIVERY_LINE = "intg/057-delivery"
DELIVERY_ANCHOR = "5fcb7136c98062f93937beb51e89a64ff8a55561"


class DeliveryError(ValueError):
    """Only requirements introduced by the sub-issue rule can be grandfathered."""


def parse_trailers(body: str | None, *, legacy: bool = False) -> dict[str, int]:
    """Ignore quoted text, fenced examples and HTML comments in the PR template."""
    result = {}
    fence = ""
    comment = False
    for line in (body or "").splitlines():
        if comment:
            comment = "-->" not in line
            continue
        marker = FENCE.fullmatch(line)
        if fence:
            if marker and marker[1].startswith(fence) and not marker[2].strip():
                fence = ""
            continue
        if marker:
            fence = marker[1]
            continue
        if "<!--" in line:
            comment = "-->" not in line.rsplit("<!--", 1)[1]
            line = line.partition("<!--")[0] + "<!--"
        if match := TRAILER.fullmatch(line):
            key = match[1]
            if legacy and key in {"Part-of", "Closes"}:
                continue
            if key in result:
                error = DeliveryError if key in {"Part-of", "Closes"} else ValueError
                raise error(f"请只填写一行 {key}。")
            result[key] = int(match[2])
        elif legacy:
            continue
        elif invalid := DECLARATION.match(line):
            raise DeliveryError(f"{invalid[1]} 声明格式错误。")
        elif not line.lstrip().startswith(">") and OTHER_ACTION.search(line):
            raise DeliveryError("请勿另写关闭关键字，只能单独声明 Part-of 或 Closes。")
    return result


def changed_paths(files: list[dict]) -> list[str]:
    return [row[key] for row in files for key in ("filename", "previous_filename") if key in row]


def documents_only(files: list[dict]) -> bool:
    return all(path.startswith("docs/") or path.endswith(".md") for path in changed_paths(files))


def changes_design(files: list[dict]) -> bool:
    return any(row["filename"].startswith("docs/design/") and row.get("status") != "removed" for row in files)


def needs_design(title: str, files: list[dict]) -> bool:
    match = TYPE.match(title.strip())
    kind = match[1].lower() if match else ""
    if kind in {"fix", "test", "ci", "chore"}:
        return False
    if documents_only(files):
        return False
    return kind in {"feat", "refactor", "design-implementation"} or any(
        path.startswith(PRODUCT) for path in changed_paths(files)
    )


def local_issue(issue: dict, number: int, repo: str) -> None:
    url = f"{os.environ.get('GITHUB_API_URL', 'https://api.github.com')}/repos/{repo}"
    if (issue.get("number") != number or "pull_request" in issue
            or issue.get("repository_url", "").casefold() != url.casefold()):
        raise ValueError(f"Issue #{number} 必须是本仓库的讨论 Issue，不能填写 PR 编号。")


def parent_number(issue: dict) -> int | None:
    url = issue.get("parent_issue_url")
    if not url:
        return None
    match = re.fullmatch(re.escape(issue["repository_url"]) + r"/issues/([1-9][0-9]*)", url, re.I)
    if not match or int(match[1]) == issue["number"]:
        raise DeliveryError("子议题必须有本仓库的父议题。")
    return int(match[1])


def roles(issue: dict) -> set[str]:
    return ROLES.intersection(label["name"] for label in issue["labels"])


def check_delivery_event(pr: dict, event: dict) -> None:
    expected = event["pull_request"]
    if any(pr[side][key] != expected[side][key] for side in ("base", "head") for key in ("sha", "ref")):
        raise ValueError("交付 PR 的分支或提交已变动，请在最新提交上重跑检查。")


def check_delivery_history(pr: dict) -> None:
    base, head = pr["base"]["sha"], pr["head"]["sha"]
    if pr["head"]["ref"] in {DEV, "main"} or not all(re.fullmatch("[0-9a-f]{40}", sha) for sha in (base, head)):
        raise ValueError("交付 PR 必须从独立修复分支提交有效的完整 SHA。")
    try:
        for older, newer in ((DELIVERY_ANCHOR, base), (base, head)):
            subprocess.run(["git", "merge-base", "--is-ancestor", older, newer], check=True, timeout=30)
        merges = subprocess.check_output(["git", "rev-list", "--merges", "-1", f"{base}..{head}"], timeout=30)
    except (OSError, subprocess.SubprocessError) as error:
        raise ValueError("无法确认交付基线和最新分支，请在完整仓库中核对历史并变基。") from error
    if merges:
        raise ValueError("交付 PR 含合并提交，请从交付分支重新挑选获准的修复。")


def check_delivery_issue(issue: dict, files: list[dict]) -> None:
    milestone = issue.get("milestone") or {}
    if (milestone.get("number"), milestone.get("title"), milestone.get("state")) != (1, "0.5.7", "open"):
        raise ValueError("交付 PR 必须关联 0.5.7 里程碑中的任务，里程碑须仍开放。")
    if issue["number"] == 3139:
        raise ValueError("请引用具体交付任务，不能引用发版总表。")
    if issue["number"] == 3153 and any(path.startswith(PRODUCT) for path in changed_paths(files)):
        raise ValueError("产品改动须引用具体产品任务，不能引用交付 CI 任务。")


def check(pr: dict, files: list[dict], repo: str, api: Callable) -> dict | None:
    """Return the validated issue only when this PR declares its final delivery."""
    base = pr["base"]["ref"]
    if base == DELIVERY_LINE:
        if not files or len(files) != pr["changed_files"]:
            raise ValueError("PR 文件列表不完整。")
        check_delivery_history(pr)
        check_references(pr, files, repo, api, legacy=False)
        return None
    if base != DEV:
        return
    head = pr["head"]
    if (base == RELEASE["preparationTarget"]
            and fnmatch.fnmatchcase(head["ref"], RELEASE["preparationBranches"])
            and (head["repo"] or {}).get("full_name") == repo):
        return
    if not files or len(files) != pr["changed_files"]:
        raise ValueError("PR 文件列表不完整。")
    if dependabot_body_exempt(pr, files, repo):
        return None
    try:
        return check_references(pr, files, repo, api, legacy=False)
    except DeliveryError as error:
        if not pr.get("created_at"):
            raise
        cutoff = api(f"pulls/{DELIVERY_RULE_PR}")["merged_at"]
        if not cutoff or datetime.fromisoformat(pr["created_at"]) > datetime.fromisoformat(cutoff):
            raise
        check_references(pr, files, repo, api, legacy=True)
        print(f"::warning::PR 创建不晚于 #{DELIVERY_RULE_PR} 合入时间，保留旧引用规则，不自动关闭：{error}")
        return None


def check_references(pr: dict, files: list[dict], repo: str, api: Callable, *, legacy: bool) -> dict | None:
    refs = parse_trailers(pr["body"], legacy=legacy)
    if "Issue" not in refs:
        raise ValueError("缺少有效的 Issue 引用。")
    if needs_design(pr["title"], files) and "Design-PR" not in refs:
        raise ValueError("开发 PR 缺少有效的 Design-PR 引用。")

    number = refs["Issue"]
    if not legacy and [refs[key] for key in ("Part-of", "Closes") if key in refs] != [number]:
        raise DeliveryError("Part-of 和 Closes 必须且只能填写一项，编号与 Issue 相同。")
    issue = api(f"issues/{number}")
    local_issue(issue, number, repo)
    if pr["base"]["ref"] == DELIVERY_LINE:
        check_delivery_issue(issue, files)
    if "Design-PR" in refs:
        check_design(refs["Design-PR"], api)
    if legacy:
        return None
    if issue["sub_issues_summary"]["total"] != 0:
        raise DeliveryError("请引用具体子议题，不能填写父议题。")
    role = "design" if documents_only(files) and changes_design(files) else "impl"
    parent = parent_number(issue)
    labels = roles(issue)
    plain = not parent and not labels and role == "impl" and "Design-PR" not in refs
    if not plain and (not parent or labels != {role}):
        raise DeliveryError(f"Issue #{number} 必须是有父议题且角色标签为 {role} 的子议题。")
    return issue if "Closes" in refs else None


def check_design(number: int, api: Callable) -> None:
    design = api(f"pulls/{number}")
    if design.get("merged") is not True or design["base"]["ref"] != DEV:
        raise ValueError(f"Design-PR #{number} 必须已合入 {DEV}。")
    pages = api(f"pulls/{number}/files?per_page=100")
    changes = [row for page in pages for row in page]
    if len(changes) != design["changed_files"]:
        raise ValueError(f"Design-PR #{number} 文件列表不完整。")
    if not changes_design(changes):
        raise ValueError(f"Design-PR #{number} 必须在 docs/design/ 下新增或更新设计文档。")


def github(repo: str, path: str):
    args = ["gh", "api"]
    if "?per_page=" in path:
        args.extend(["--paginate", "--slurp"])
    try:
        result = subprocess.run(
            [*args, f"repos/{repo}/{path}"], check=True, capture_output=True, timeout=60,
        )
        return json.loads(result.stdout)
    except (subprocess.SubprocessError, OSError, ValueError) as error:
        key = "Issue" if path.startswith("issues/") else "Design-PR"
        raise ValueError(f"无法核实 {key} #{path.split('/')[1]}，请检查编号、API 权限及可用性。") from error


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("pr", type=Path)
    parser.add_argument("files", type=Path)
    args = parser.parse_args(argv)
    try:
        repo = os.environ["GITHUB_REPOSITORY"]
        pr = json.loads(args.pr.read_text(encoding="utf-8"))
        files = json.loads(args.files.read_text(encoding="utf-8"))
        if pr["base"]["ref"] == DELIVERY_LINE:
            check_delivery_event(pr, json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_text(encoding="utf-8")))
        check(pr, files, repo, lambda path: github(repo, path))
    except ValueError as error:
        print(f"design-first: {error}\n{EXAMPLE}", file=sys.stderr)
        return 1
    except (OSError, KeyError, TypeError, AttributeError):
        print(f"design-first: 无法读取完整的 GitHub 数据。\n{EXAMPLE}", file=sys.stderr)
        return 1
    print("design-first: 设计 PR 与讨论 Issue 检查通过。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
