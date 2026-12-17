"""Check the design PR and discussion issue against the live GitHub PR and file list."""

import argparse
import fnmatch
import json
import os
import re
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path

FLOW = json.loads((Path(__file__).resolve().parents[2] / ".github/git-flow.json").read_text())
DEV = FLOW["integration"]["branch"]
RELEASE = FLOW["release"]
PRODUCT = ("src/", "gui/src/", "sidecar/", "clients/", "contract/")
TYPE = re.compile(r"([a-z-]+)(?:\([^)]+\))?!?:", re.IGNORECASE)
TRAILER = re.compile(r" {0,3}(Issue|Design-PR):[ \t]*#([1-9][0-9]*)[ \t]*")
FENCE = re.compile(r" {0,3}(`{3,}|~{3,})(.*)")
EXAMPLE = """请在 PR 正文末尾逐行填写本仓库的实际编号，编辑后会自动重查。例如：

Design-PR: #123
Issue: #456

只要求 Issue 的 PR 可省略 Design-PR。详见 CONTRIBUTING.md「设计先行」。"""


def parse_trailers(body: str | None) -> dict[str, int]:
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
        elif "<!--" in line:
            comment = "-->" not in line.rsplit("<!--", 1)[1]
        elif match := TRAILER.fullmatch(line):
            key = match[1]
            if key in result:
                raise ValueError(f"请只填写一行 {key}。")
            result[key] = int(match[2])
    return result


def needs_design(title: str, files: list[dict]) -> bool:
    paths = [row["filename"] for row in files]
    paths.extend(row["previous_filename"] for row in files if "previous_filename" in row)
    match = TYPE.match(title.strip())
    kind = match[1].lower() if match else ""
    if kind in {"fix", "test", "ci", "chore"}:
        return False
    if all(path.startswith("docs/") or path.endswith(".md") for path in paths):
        return False
    return kind in {"feat", "refactor", "design-implementation"} or any(
        path.startswith(PRODUCT) for path in paths
    )


def check(pr: dict, files: list[dict], repo: str, api: Callable) -> None:
    base = pr["base"]["ref"]
    if base != DEV:
        return
    head = pr["head"]
    if (base == RELEASE["preparationTarget"]
            and fnmatch.fnmatchcase(head["ref"], RELEASE["preparationBranches"])
            and (head["repo"] or {}).get("full_name") == repo):
        return
    if not files or len(files) != pr["changed_files"]:
        raise ValueError("PR 文件列表不完整。")
    refs = parse_trailers(pr["body"])
    if "Issue" not in refs:
        raise ValueError("缺少有效的 Issue 引用。")
    if needs_design(pr["title"], files) and "Design-PR" not in refs:
        raise ValueError("开发 PR 缺少有效的 Design-PR 引用。")

    number = refs["Issue"]
    issue = api(f"issues/{number}")
    repository_url = f"{os.environ.get('GITHUB_API_URL', 'https://api.github.com')}/repos/{repo}"
    if (issue.get("number") != number or "pull_request" in issue
            or issue.get("repository_url", "").casefold() != repository_url.casefold()):
        raise ValueError(f"Issue #{number} 必须是本仓库的讨论 Issue，不能填写 PR 编号。")
    if "Design-PR" not in refs:
        return

    number = refs["Design-PR"]
    design = api(f"pulls/{number}")
    if design.get("merged") is not True or design["base"]["ref"] != DEV:
        raise ValueError(f"Design-PR #{number} 必须已合入 {DEV}。")
    pages = api(f"pulls/{number}/files?per_page=100")
    changes = [row for page in pages for row in page]
    if len(changes) != design["changed_files"]:
        raise ValueError(f"Design-PR #{number} 文件列表不完整。")
    if not any(row["filename"].startswith("docs/design/") and row["status"] != "removed" for row in changes):
        raise ValueError(f"Design-PR #{number} 必须在 docs/design/ 下新增或更新设计文档。")


def github(repo: str, path: str):
    args = ["gh", "api"]
    if "/files?" in path:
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
