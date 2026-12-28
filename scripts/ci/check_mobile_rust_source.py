"""Layer 2 mobile regression guard: Rust source static analysis.

Decision record (2026-12-09, mobile regression guard CI):
- Scans all mobile-reachable Rust source files:
  ``clients/native/src-tauri/src/lib.rs`` and its execution-only ``paired_commands.rs``,
  ``clients/native/mobile-bridge/src/**/*.rs``,
  ``crates/mobe-client-core/src/**/*.rs``, and
  ``crates/mobe-tailcat-mobile/src/**/*.rs``.
- Uses a stateful Rust lexer that accurately strips line comments, nested block
  comments, and doc comments while preserving code tokens and string literals
  separately. Comments mentioning process spawning or harness names never trigger
  false positives; real code references and harness binary/installer string
  literals fail closed.
- Recognizes outer ``#[cfg(not(mobile))]``, ``#[cfg(desktop)]``, and
  ``#[cfg(test)]`` attributes so desktop-only items or unit test modules are not
  confused with mobile-reachable production code, while enforcing that
  ``clients/native/src-tauri/src/lib.rs`` keeps ``#[tauri::mobile_entry_point]``
  mobile-reachable and only registers ``mobile_*`` Tauri commands inside
  ``generate_handler!``.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
TAURI_LIB_REL = "clients/native/src-tauri/src/lib.rs"
PAIRED_COMMANDS_REL = "clients/native/src-tauri/src/paired_commands.rs"
MOBILE_RUST_TARGETS = (
    TAURI_LIB_REL,
    PAIRED_COMMANDS_REL,
    "clients/native/mobile-bridge/src",
    "crates/mobe-client-core/src",
    "crates/mobe-tailcat-mobile/src",
)

FORBIDDEN_CODE_PATHS = (
    ("std", "process", "Command"),
    ("process", "Command"),
    ("tokio", "process", "Command"),
    ("async_process", "Command"),
    ("Command", "new"),
    ("Command", "new_in"),
    ("libc", "execv"),
    ("libc", "execve"),
    ("libc", "execvp"),
    ("libc", "execvpe"),
    ("libc", "execl"),
    ("libc", "execlp"),
    ("libc", "execle"),
    ("libc", "posix_spawn"),
    ("libc", "posix_spawnp"),
    ("libc", "system"),
    ("libc", "fork"),
    ("open", "that"),
    ("open", "that_detached"),
    ("open", "with"),
    ("open", "with_detached"),
    ("open", "commands"),
)
FORBIDDEN_CODE_IDENTS = frozenset({"mobe_shell_launcher"})
FORBIDDEN_HARNESS_IDENT_RE = re.compile(
    r"^(?:"
    r"(?:launch|spawn|install|ensure|detect|check|find|resolve|run|exec)_(?:claude|codex|pi|kimi|agy|harness)(?:_.*)?"
    r"|(?:claude|codex|kimi|agy|harness)_(?:bin|binary|cli|path|cmd|command|installer|install|launch|spawn)(?:_.*)?"
    r"|claude_code"
    r"|harness_binary_missing"
    r")$",
    re.IGNORECASE,
)
FORBIDDEN_EXACT_STRINGS = frozenset(
    {
        "claude",
        "codex",
        "pi",
        "kimi",
        "agy",
        "claude-code",
        "mobe-shell-launcher",
        "mobe_shell_launcher",
    }
)
FORBIDDEN_STRING_PATTERNS = (
    re.compile(r"mobe[-_]shell[-_]launcher", re.IGNORECASE),
    re.compile(r"@anthropic-ai/claude-code|@openai/codex|claude\.ai/install", re.IGNORECASE),
    re.compile(
        r"(?:^|[/\\\s~])(?:\.claude|\.codex|\.gemini/antigravity|claude-code)(?:$|[/\\\s])",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:npm|pnpm|uv|brew|curl|sh|bash)\b.*\b(?:claude|codex|kimi|agy|pi-coding-agent)\b",
        re.IGNORECASE,
    ),
    re.compile(r"\bmobe\s+gui\b", re.IGNORECASE),
)
RAW_PREFIX_RE = re.compile(r"^(?:br|cr|rb|r)(#*)")


@dataclass(frozen=True, slots=True)
class RustToken:
    kind: str
    text: str
    line: int


def _is_ident_start(ch: str) -> bool:
    return ch == "_" or ch.isalpha()


def _is_ident_continue(ch: str) -> bool:
    return ch == "_" or ch.isalnum()


def _unquote_rust_string(raw: str) -> str:
    prefix = RAW_PREFIX_RE.match(raw)
    if prefix and raw[prefix.end() : prefix.end() + 1] == '"':
        hashes = len(prefix.group(1))
        start = prefix.end() + 1
        end = len(raw) - 1 - hashes
        return raw[start:end]
    start = raw.find('"')
    if start != -1 and raw.endswith('"') and len(raw) > start + 1:
        return raw[start + 1 : -1]
    return raw


def tokenize_rust(source: str) -> list[RustToken]:
    """Lex Rust source into code, punctuation, and string tokens without comments."""

    tokens: list[RustToken] = []
    n = len(source)
    i = 0
    line = 1
    while i < n:
        ch = source[i]
        if ch == "\n":
            line += 1
            i += 1
            continue
        if ch.isspace():
            i += 1
            continue
        if ch == "/" and i + 1 < n and source[i + 1] == "/":
            i += 2
            while i < n and source[i] != "\n":
                i += 1
            continue
        if ch == "/" and i + 1 < n and source[i + 1] == "*":
            depth = 1
            i += 2
            while i < n and depth > 0:
                if source[i] == "\n":
                    line += 1
                    i += 1
                elif source[i] == "/" and i + 1 < n and source[i + 1] == "*":
                    depth += 1
                    i += 2
                elif source[i] == "*" and i + 1 < n and source[i + 1] == "/":
                    depth -= 1
                    i += 2
                else:
                    i += 1
            continue
        raw_match = RAW_PREFIX_RE.match(source[i : i + 20])
        if raw_match and i + raw_match.end() < n and source[i + raw_match.end()] == '"':
            start_line = line
            hashes = len(raw_match.group(1))
            j = i + raw_match.end() + 1
            closer = '"' + ("#" * hashes)
            while j < n:
                if source.startswith(closer, j):
                    j += len(closer)
                    break
                if source[j] == "\n":
                    line += 1
                j += 1
            tokens.append(RustToken("string", source[i:j], start_line))
            i = j
            continue
        if ch in ("b", "c") and i + 1 < n and source[i + 1] == '"':
            start_line = line
            j = i + 2
            while j < n:
                if source[j] == "\\":
                    if j + 1 < n and source[j + 1] == "\n":
                        line += 1
                    j += 2
                    continue
                if source[j] == '"':
                    j += 1
                    break
                if source[j] == "\n":
                    line += 1
                j += 1
            tokens.append(RustToken("string", source[i:j], start_line))
            i = j
            continue
        if ch == '"':
            start_line = line
            j = i + 1
            while j < n:
                if source[j] == "\\":
                    if j + 1 < n and source[j + 1] == "\n":
                        line += 1
                    j += 2
                    continue
                if source[j] == '"':
                    j += 1
                    break
                if source[j] == "\n":
                    line += 1
                j += 1
            tokens.append(RustToken("string", source[i:j], start_line))
            i = j
            continue
        if ch == "b" and i + 1 < n and source[i + 1] == "'":
            start_line = line
            j = i + 2
            while j < n:
                if source[j] == "\\":
                    j += 2
                    continue
                if source[j] == "'":
                    j += 1
                    break
                if source[j] == "\n":
                    line += 1
                j += 1
            tokens.append(RustToken("char", source[i:j], start_line))
            i = j
            continue
        if ch == "'":
            if i + 2 < n and source[i + 1] == "\\":
                start_line = line
                j = i + 2
                while j < n and source[j] != "'" and source[j] != "\n":
                    j += 1
                if j < n and source[j] == "'":
                    j += 1
                tokens.append(RustToken("char", source[i:j], start_line))
                i = j
                continue
            if i + 2 < n and source[i + 2] == "'" and source[i + 1] != "\n":
                tokens.append(RustToken("char", source[i : i + 3], line))
                i += 3
                continue
            j = i + 1
            while j < n and _is_ident_continue(source[j]):
                j += 1
            tokens.append(RustToken("lifetime", source[i:j], line))
            i = j
            continue
        if _is_ident_start(ch):
            j = i + 1
            while j < n and _is_ident_continue(source[j]):
                j += 1
            tokens.append(RustToken("ident", source[i:j], line))
            i = j
            continue
        if ch == ":" and i + 1 < n and source[i + 1] == ":":
            tokens.append(RustToken("punct", "::", line))
            i += 2
            continue
        if ch == "-" and i + 1 < n and source[i + 1] == ">":
            tokens.append(RustToken("punct", "->", line))
            i += 2
            continue
        tokens.append(RustToken("punct", ch, line))
        i += 1
    return tokens


def _attribute_is_non_mobile(attr_tokens: list[RustToken]) -> bool:
    texts = [tok.text for tok in attr_tokens]
    if len(texts) < 4 or texts[0] != "cfg" or texts[1] != "(":
        return False
    inner = texts[2:-1]
    if inner == ["test"] or inner == ["desktop"]:
        return True
    if inner == ["not", "(", "mobile", ")"]:
        return True
    if inner == [
        "not",
        "(",
        "any",
        "(",
        "target_os",
        "=",
        '"android"',
        ",",
        "target_os",
        "=",
        '"ios"',
        ")",
        ")",
    ]:
        return True
    return False


def _skip_rust_item(tokens: list[RustToken], start: int) -> int:
    n = len(tokens)
    i = start
    while i < n and tokens[i].text == "#" and i + 1 < n and tokens[i + 1].text == "[":
        depth = 0
        i += 1
        while i < n:
            if tokens[i].text == "[":
                depth += 1
            elif tokens[i].text == "]":
                depth -= 1
                if depth == 0:
                    i += 1
                    break
            i += 1
    paren_depth = 0
    bracket_depth = 0
    while i < n:
        text = tokens[i].text
        if text == "(":
            paren_depth += 1
        elif text == ")":
            paren_depth = max(0, paren_depth - 1)
        elif text == "[":
            bracket_depth += 1
        elif text == "]":
            bracket_depth = max(0, bracket_depth - 1)
        elif paren_depth == 0 and bracket_depth == 0:
            if text == ";":
                return i + 1
            if text == "{":
                brace_depth = 1
                i += 1
                while i < n and brace_depth > 0:
                    if tokens[i].text == "{":
                        brace_depth += 1
                    elif tokens[i].text == "}":
                        brace_depth -= 1
                    i += 1
                return i
        i += 1
    return n


def filter_mobile_reachable_tokens(tokens: list[RustToken]) -> list[RustToken]:
    """Drop items annotated with ``#[cfg(not(mobile))]``, ``#[cfg(desktop)]``, or ``#[cfg(test)]``."""

    kept: list[RustToken] = []
    n = len(tokens)
    i = 0
    while i < n:
        if tokens[i].text == "#" and i + 1 < n and tokens[i + 1].text == "[":
            attr_start = i
            j = i + 2
            depth = 1
            while j < n and depth > 0:
                if tokens[j].text == "[":
                    depth += 1
                elif tokens[j].text == "]":
                    depth -= 1
                j += 1
            attr_body = tokens[i + 2 : j - 1]
            if _attribute_is_non_mobile(attr_body):
                i = _skip_rust_item(tokens, j)
                continue
            kept.extend(tokens[attr_start:j])
            i = j
            continue
        kept.append(tokens[i])
        i += 1
    return kept


def _extract_path_at(tokens: list[RustToken], index: int) -> tuple[tuple[str, ...], int]:
    if tokens[index].kind != "ident":
        return (), index
    parts = [tokens[index].text]
    j = index + 1
    while j + 1 < len(tokens) and tokens[j].text == "::" and tokens[j + 1].kind == "ident":
        parts.append(tokens[j + 1].text)
        j += 2
    return tuple(parts), j


def _check_tauri_mobile_lib(tokens: list[RustToken], rel_path: str) -> list[dict[str, object]]:
    violations: list[dict[str, object]] = []
    has_mobile_entry = False
    n = len(tokens)
    for i in range(n - 5):
        if (
            tokens[i].text == "#"
            and tokens[i + 1].text == "["
            and tokens[i + 2].text == "tauri"
            and tokens[i + 3].text == "::"
            and tokens[i + 4].text == "mobile_entry_point"
            and tokens[i + 5].text == "]"
        ):
            has_mobile_entry = True
            break
        if (
            i + 9 < n
            and tokens[i].text == "#"
            and tokens[i + 1].text == "["
            and tokens[i + 2].text == "cfg_attr"
            and tokens[i + 3].text == "("
            and tokens[i + 4].text == "mobile"
            and tokens[i + 5].text == ","
            and tokens[i + 6].text == "tauri"
            and tokens[i + 7].text == "::"
            and tokens[i + 8].text == "mobile_entry_point"
            and tokens[i + 9].text == ")"
        ):
            has_mobile_entry = True
            break
    if not has_mobile_entry:
        violations.append(
            {
                "layer": "rust-source",
                "file": rel_path,
                "line": 1,
                "kind": "missing-mobile-entry-point",
                "detail": "clients/native/src-tauri/src/lib.rs must retain a mobile-reachable #[tauri::mobile_entry_point]",
            }
        )
    i = 0
    while i < n:
        if (
            tokens[i].kind == "ident"
            and tokens[i].text == "generate_handler"
            and i + 2 < n
            and tokens[i + 1].text == "!"
            and tokens[i + 2].text == "["
        ):
            j = i + 3
            depth = 1
            inner: list[RustToken] = []
            while j < n and depth > 0:
                if tokens[j].text == "[":
                    depth += 1
                elif tokens[j].text == "]":
                    depth -= 1
                    if depth == 0:
                        break
                inner.append(tokens[j])
                j += 1
            k = 0
            while k < len(inner):
                if inner[k].kind == "ident":
                    path, next_k = _extract_path_at(inner, k)
                    cmd = path[-1]
                    if not cmd.startswith("mobile_"):
                        violations.append(
                            {
                                "layer": "rust-source",
                                "file": rel_path,
                                "line": inner[k].line,
                                "kind": "non-mobile-tauri-command",
                                "symbol": "::".join(path),
                                "detail": f"mobile generate_handler! must only expose mobile_* commands, found {cmd!r}",
                            }
                        )
                    k = next_k
                else:
                    k += 1
            i = j + 1
            continue
        i += 1
    return violations


def _check_paired_commands(
    tokens: list[RustToken], rel_path: str
) -> list[dict[str, object]]:
    """Keep command declarations and handler registration in the shell entry."""

    violations: list[dict[str, object]] = []
    in_attribute = False
    tauri_groups: list[bool] = []
    for i, tok in enumerate(tokens):
        previous = tokens[i - 1].text if i else ""
        if tok.text == "[" and previous == "#":
            in_attribute = True
        elif tok.text == "]":
            in_attribute = False
        tauri_path = i >= 2 and tokens[i - 2].text == "tauri" and previous == "::"
        if tauri_groups and tauri_groups[-1] and previous in {"{", ","}:
            tauri_path = True
        if tok.text == "{":
            tauri_groups.append(tauri_path)
        elif tok.text == "}" and tauri_groups:
            tauri_groups.pop()
        if tok.kind != "ident":
            continue
        if (
            tok.text in {"generate_handler", "invoke_handler", "mobile_entry_point"}
            or (tok.text == "command" and (in_attribute or tauri_path))
            or (tok.text == "Builder" and tauri_path)
        ):
            violations.append(
                {
                    "layer": "rust-source",
                    "file": rel_path,
                    "line": tok.line,
                    "kind": "paired-command-registration",
                    "symbol": tok.text,
                    "detail": "paired adapters must leave Tauri registration to the shell entry",
                }
            )
    return violations


def scan_rust_source(source: str, rel_path: str) -> list[dict[str, object]]:
    """Scan a single mobile-reachable Rust source string for Layer 2 violations."""

    raw_tokens = tokenize_rust(source)
    tokens = filter_mobile_reachable_tokens(raw_tokens)
    violations: list[dict[str, object]] = []

    i = 0
    n = len(tokens)
    while i < n:
        tok = tokens[i]
        if tok.kind == "ident":
            path, next_i = _extract_path_at(tokens, i)
            for segment_idx, ident in enumerate(path):
                if ident in FORBIDDEN_CODE_IDENTS:
                    violations.append(
                        {
                            "layer": "rust-source",
                            "file": rel_path,
                            "line": tokens[i + segment_idx * 2].line,
                            "kind": "forbidden-launcher-symbol",
                            "symbol": "::".join(path),
                            "detail": f"forbidden desktop launcher symbol {ident!r}",
                        }
                    )
                elif FORBIDDEN_HARNESS_IDENT_RE.match(ident):
                    violations.append(
                        {
                            "layer": "rust-source",
                            "file": rel_path,
                            "line": tokens[i + segment_idx * 2].line,
                            "kind": "forbidden-harness-symbol",
                            "symbol": "::".join(path),
                            "detail": f"forbidden harness launch/install identifier {ident!r}",
                        }
                    )
            for forbidden_path in FORBIDDEN_CODE_PATHS:
                plen = len(forbidden_path)
                if len(path) >= plen:
                    for offset in range(len(path) - plen + 1):
                        if path[offset : offset + plen] == forbidden_path:
                            violations.append(
                                {
                                    "layer": "rust-source",
                                    "file": rel_path,
                                    "line": tok.line,
                                    "kind": "forbidden-process-api",
                                    "symbol": "::".join(forbidden_path),
                                    "detail": f"forbidden process/shell invocation {'::'.join(forbidden_path)!r}",
                                }
                            )
                            break
            i = next_i
            continue
        if tok.kind == "string":
            content = _unquote_rust_string(tok.text)
            normalized = content.strip().lower()
            if normalized in FORBIDDEN_EXACT_STRINGS:
                violations.append(
                    {
                        "layer": "rust-source",
                        "file": rel_path,
                        "line": tok.line,
                        "kind": "forbidden-harness-literal",
                        "literal": content,
                        "detail": f"forbidden harness/launcher string literal {content!r}",
                    }
                )
            else:
                for pattern in FORBIDDEN_STRING_PATTERNS:
                    if pattern.search(content):
                        violations.append(
                            {
                                "layer": "rust-source",
                                "file": rel_path,
                                "line": tok.line,
                                "kind": "forbidden-harness-path",
                                "literal": content,
                                "detail": f"forbidden harness/launcher path literal {content!r}",
                            }
                        )
                        break
        i += 1

    normalized_path = rel_path.replace("\\", "/")
    if normalized_path == TAURI_LIB_REL:
        violations.extend(_check_tauri_mobile_lib(tokens, rel_path))
    elif normalized_path == PAIRED_COMMANDS_REL:
        violations.extend(_check_paired_commands(tokens, rel_path))

    return violations


def collect_mobile_rust_files(root: Path) -> list[Path]:
    """Collect all mobile-reachable Rust source files relative to ``root``."""

    files: list[Path] = []
    for rel in MOBILE_RUST_TARGETS:
        target = root / rel
        if target.is_file():
            files.append(target)
        elif target.is_dir():
            files.extend(sorted(target.rglob("*.rs")))
    return files


def scan_repo(root: Path) -> tuple[list[str], list[dict[str, object]]]:
    """Scan all mobile-reachable Rust files in ``root`` and return (files, violations)."""

    files = collect_mobile_rust_files(root)
    violations: list[dict[str, object]] = []
    rel_files: list[str] = []
    if not files:
        violations.append(
            {
                "layer": "rust-source",
                "file": "",
                "line": 0,
                "kind": "no-files-found",
                "detail": "no mobile-reachable Rust files were found to scan",
            }
        )
        return rel_files, violations
    for path in files:
        rel = path.relative_to(root).as_posix()
        rel_files.append(rel)
        text = path.read_text(encoding="utf-8")
        violations.extend(scan_rust_source(text, rel))
    return rel_files, violations


def main(argv: list[str] | None = None) -> int:
    """CLI entry point for the Layer 2 mobile Rust source guard."""

    parser = argparse.ArgumentParser(description="Check mobile-reachable Rust source isolation.")
    parser.add_argument("--root", type=Path, default=ROOT)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)

    root = args.root.resolve()
    files, violations = scan_repo(root)
    report = {
        "status": "PASS" if not violations else "FAIL",
        "filesScanned": len(files),
        "files": files,
        "violations": violations,
    }
    if args.json:
        print(json.dumps(report, indent=2, sort_keys=True))
    else:
        if violations:
            print(f"mobile-rust-source: FAIL ({len(violations)} violation(s))", file=sys.stderr)
            for item in violations:
                print(
                    f"  - {item['file']}:{item['line']} [{item['kind']}] {item['detail']}",
                    file=sys.stderr,
                )
        else:
            print(f"mobile-rust-source: PASS ({len(files)} file(s) scanned)")
    return 0 if not violations else 1


if __name__ == "__main__":
    raise SystemExit(main())
