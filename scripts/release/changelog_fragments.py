"""Unreleased changelog entries, one file per pull request, merged at release time.

Decision (coordinator t1rd, 2026-12-22; decisions.md d-changelog-next): pull
requests that each added a line under ``## [Next]`` conflicted with one another
and reran CI only for that. Each now adds ``docs/changelog/next/<name>.<type>.md``.

* A fragment holds the bullets as they will read in CHANGELOG.md. ``<type>`` is
  added, changed, fixed or removed.
* Reading is lenient, because one odd file must not stop other pull requests: any
  name before the type, upper case, ``*`` bullets and plain text without a bullet
  are accepted; README.md and hidden files are skipped. Only an unknown type, an
  empty file or a heading is refused, by ``assemble`` and ``preview`` alone.
* ``preview`` prints ``## [Next]`` with every fragment merged in and writes nothing.
* ``assemble VERSION`` renames ``## [Next]`` to the version, merges the fragments
  into it and deletes them. An existing section of that version is extended, so
  a second run picks up fragments that landed after the first.
* ``remind`` compares with a base commit and prints warnings for a line added
  under ``## [Next]`` and for a badly named or empty fragment. It never fails on
  a finding: both ways of writing an entry are valid while older pull requests
  are open.
* The folder is under docs/ because CI already treats Markdown there as prose.
"""

from __future__ import annotations

import argparse
import datetime
import re
import subprocess
import sys
from pathlib import Path

FRAGMENTS = "docs/changelog/next"
CHANGELOG = "CHANGELOG.md"
KINDS = ("Added", "Changed", "Fixed", "Removed")
NAME = re.compile(r"[^/]+\.(added|changed|fixed|removed)\.md", re.IGNORECASE)
VERSION = re.compile(r"\d+(?:\.\d+){2,}")
NEXT = "## [Next]"


def problem(name: str, text: str) -> str | None:
    """Why one fragment cannot be merged, or None."""
    if not NAME.fullmatch(name):
        return "name must be <name>.<added|changed|fixed|removed>.md"
    if not bullets_of(text).strip("- \n"):
        return "the file has no entry"
    if re.search(r"(?m)^#{1,6} ", text):
        return "headings are not allowed; the type in the file name chooses the section"
    return None


def bullets_of(text: str) -> str:
    """The entry as ``- `` bullets; text without a bullet becomes one."""
    lines = [re.sub(r"^[*+] ", "- ", line.rstrip()) for line in text.lstrip("\ufeff").splitlines() if line.strip()]
    if lines and not lines[0].startswith("- "):
        lines[0] = f"- {lines[0].strip()}"
    return "\n".join(line if line.startswith(("- ", "  ")) else f"  {line.strip()}" for line in lines)


def read_fragments(root: Path) -> list[tuple[Path, str, str]]:
    """(path, kind, bullets) by file name; every invalid file is reported at once."""
    found, bad = [], []
    folder = root / FRAGMENTS
    for path in sorted(folder.iterdir()) if folder.is_dir() else []:
        if path.name.startswith(".") or path.name.lower() == "readme.md":
            continue
        text = path.read_text(encoding="utf-8")
        reason = problem(path.name, text)
        if reason:
            bad.append(f"{FRAGMENTS}/{path.name}: {reason}")
        else:
            found.append((path, path.name.split(".")[-2].capitalize(), bullets_of(text)))
    if bad:
        raise ValueError("\n".join(bad))
    return found


def add_bullets(section: str, kind: str, bullets: str) -> str:
    """``section`` with ``bullets`` at the end of its ``### kind`` part."""
    parts = re.split(r"(?m)^(?=### )", section)
    for index, part in enumerate(parts):
        if part.splitlines()[0].strip() == f"### {kind}":
            body = part.partition("\n")[2]
            parts[index] = f"{part.rstrip()}\n{bullets}\n\n" if body.strip() else f"### {kind}\n\n{bullets}\n\n"
            return "".join(parts)
    later = KINDS[KINDS.index(kind) + 1:]
    at = next(
        (i for i, part in enumerate(parts) if part.splitlines()[0].strip()[4:] in later and part.startswith("### ")),
        len(parts),
    )
    parts[at - 1] = parts[at - 1].rstrip() + "\n\n"
    parts.insert(at, f"### {kind}\n\n{bullets}\n\n")
    return "".join(parts)


def merge(changelog: str, fragments: list[tuple[Path, str, str]], heading: str) -> tuple[str, str]:
    """(whole changelog, merged section) with [Next] and the fragments under ``heading``."""
    sections = re.split(r"(?m)^(?=## )", changelog)
    preamble, sections = sections[0], sections[1:]
    title = heading.split(" - ")[0]

    def titled(section: str, wanted: str) -> bool:
        return section.splitlines()[0].split(" - ")[0].strip() == wanted

    own = [s for s in sections if titled(s, title)]
    pending = [s for s in sections if titled(s, NEXT)] if title != NEXT else []
    if len(own) > 1 or len(pending) > 1:
        raise ValueError(f"{CHANGELOG} has a repeated {title} or {NEXT} section")
    if own and pending and pending[0].partition("\n")[2].strip():
        raise ValueError(f"{CHANGELOG} holds both {title} and entries under {NEXT}; move those entries first")
    body = "".join(section.partition("\n")[2] for section in own or pending).strip()
    merged = f"{heading}\n\n{body}".rstrip() + "\n\n"
    for _, kind, bullets in fragments:
        merged = add_bullets(merged, kind, bullets)
    rest = [s for s in sections if s not in own and s not in pending]
    return f"{preamble}{merged}{''.join(rest)}".rstrip() + "\n", merged


def git(root: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(root), *args], capture_output=True, text=True, check=True, timeout=60
    ).stdout


def next_bullets(changelog: str) -> set[str]:
    match = re.search(r"(?ms)^## \[Next\].*?(?=^## |\Z)", changelog)
    return {line for line in match.group().splitlines() if line.startswith(("- ", "* ", "+ "))} if match else set()


def reminders(root: Path, base: str) -> list[str]:
    fork = git(root, "merge-base", base, "HEAD").strip()
    changed = git(root, "diff", "--name-only", "--diff-filter=AM", fork, "HEAD").splitlines()
    found = []
    if CHANGELOG in changed:
        new = next_bullets(git(root, "show", f"HEAD:{CHANGELOG}")) - next_bullets(git(root, "show", f"{fork}:{CHANGELOG}"))
        if new:
            found.append(
                f"{CHANGELOG} 的 [Next] 新增了 {len(new)} 行，容易与其他 PR 冲突；"
                f"建议移到 {FRAGMENTS}/<名称>.<类型>.md。"
            )
    for path in changed:
        if path.startswith(f"{FRAGMENTS}/"):
            reason = problem(path[len(FRAGMENTS) + 1:], git(root, "show", f"HEAD:{path}"))
            if reason:
                found.append(f"{path}: {reason}")
    return found


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Preview or merge unreleased changelog fragments.")
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[2])
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("preview")
    assemble = commands.add_parser("assemble")
    assemble.add_argument("version")
    assemble.add_argument("--date", default=datetime.date.today().isoformat())
    remind = commands.add_parser("remind")
    remind.add_argument("--base", required=True)
    args = parser.parse_args(argv)
    try:
        if args.command == "remind":
            found = reminders(args.root, args.base)
            print("\n".join(f"changelog reminder: {line}" for line in found) or "changelog: no reminder")
            return 0
        fragments = read_fragments(args.root)
        path = args.root / CHANGELOG
        text = path.read_text(encoding="utf-8")
        if args.command == "preview":
            print(merge(text, fragments, NEXT)[1].rstrip())
            return 0
        if not VERSION.fullmatch(args.version):
            raise ValueError(f"not a release version: {args.version}")
        datetime.date.fromisoformat(args.date)
        path.write_text(merge(text, fragments, f"## [{args.version}] - {args.date}")[0], encoding="utf-8")
        for fragment, _, _ in fragments:
            fragment.unlink()
        print(f"{CHANGELOG}: [{args.version}] now holds {len(fragments)} fragment(s)")
        return 0
    except (ValueError, OSError, subprocess.SubprocessError) as error:
        print(f"changelog fragments: FAIL {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
