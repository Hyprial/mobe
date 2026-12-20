# Decision 2026-12-20 (#1357, CI replay budget, round 2): conservative byte-level
# statement-shape prefilter for `scripts/refactor/transforms/imports.py`.
# Structured as a strict conjunction with dev's round-1 prefilter: a file is parsed
# with LibCST only if dev's round-1 prefilter passes AND (target is non-ASCII, or the
# file carries a non-UTF-8/ASCII/Latin-1 PEP 263 coding cookie, or the conservative
# statement-shape check passes). `_STAR_IMPORT_RE` and `_REL_FROM_RE` stay verbatim
# (`\\\r?\n`) as on dev; see the file-header decision block of
# `scripts/refactor/transforms/imports.py` for the full derivation, known round-1
# CR-only gap, parse/decode error caveat, and equivalence proof.
"""Conservative statement-shape prefilter for LibCST import rewrites."""

from __future__ import annotations

import codecs
import re

from .common import ModuleIndex

_STAR_IMPORT_RE = re.compile(rb"import(?:[ \t\f]|\\\r?\n)*\*")
_REL_FROM_RE = re.compile(rb"from(?:[ \t\f]|\\\r?\n)*\.")
_LINE_END_RE = re.compile(rb"\r\n|\n|\r")
_CODING_COOKIE_RE = re.compile(rb"^[ \t\f]*#.*?coding[:=][ \t]*([-\w.]+)")
_SAFE_CODECS = frozenset({"utf-8", "utf-8-sig", "ascii", "iso8859-1"})
_IMPORT_STMT_RE = re.compile(
    rb"(?:^|[\r\n;:])[ \t\f]*import(?=[ \t\f]|\\(?:\r\n|\r|\n))"
)
_FROM_STMT_RE = re.compile(
    rb"(?:^|[\r\n;:])[ \t\f]*from(?=[ \t\f.]|\\(?:\r\n|\r|\n))"
)
_FROM_DOTS_RE = re.compile(rb"(?:[ \t\f.]++|\\(?:\r\n|\r|\n))*+")
_KW_IMPORT_RE = re.compile(rb"import(?![A-Za-z0-9_\x80-\xff])")
_FROM_MOD_IMPORT_RE = re.compile(
    rb"(?P<mod>[A-Za-z_\x80-\xff][A-Za-z0-9_\x80-\xff]*+"
    rb"(?:(?:[ \t\f]++|\\(?:\r\n|\r|\n))*+\."
    rb"(?:[ \t\f]++|\\(?:\r\n|\r|\n))*+"
    rb"[A-Za-z_\x80-\xff][A-Za-z0-9_\x80-\xff]*+)*+)"
    rb"(?:[ \t\f]++|\\(?:\r\n|\r|\n))++import(?![A-Za-z0-9_\x80-\xff])"
)
_WS_RUN_RE = re.compile(rb"(?:[ \t\f]++|\\(?:\r\n|\r|\n))*+")
_LOGICAL_LINE_RE = re.compile(
    rb"(?:[^\\\r\n;#]++|\\(?:\r\n|\r|\n)|\\(?![\r\n]))*+"
)
_PAREN_BODY_RE = re.compile(rb"(?:[^)#]++|#[^\r\n]*+)*+\)")
_COMMENT_RE = re.compile(rb"#[^\r\n]*+")
_BS_NEWLINE_RE = re.compile(rb"\\(?:\r\n|\r|\n)")
_MOD_WS_RE = re.compile(rb"(?:[ \t\f]++|\\(?:\r\n|\r|\n))++")
_HWS_RE = re.compile(rb"[ \t\f]++")
_DOTTED_IN_IMPORT_RE = re.compile(
    rb"^[ \t\f]*+"
    rb"([A-Za-z_\x80-\xff][A-Za-z0-9_\x80-\xff]*+"
    rb"(?:[ \t\f]*+\.[ \t\f]*+[A-Za-z_\x80-\xff][A-Za-z0-9_\x80-\xff]*+)*+)"
    rb"(?:[ \t\f]++as[ \t\f]++[A-Za-z_\x80-\xff][A-Za-z0-9_\x80-\xff]*+)?"
    rb"[ \t\f]*+$"
)


def compile_symbol_re(sym_bytes: bytes | None) -> re.Pattern[bytes] | None:
    if sym_bytes is None:
        return None
    return re.compile(
        rb"(?<![A-Za-z0-9_\x80-\xff])"
        + re.escape(sym_bytes)
        + rb"(?![A-Za-z0-9_\x80-\xff])"
    )


def compile_attr_re(sym_bytes: bytes | None) -> re.Pattern[bytes] | None:
    if sym_bytes is None:
        return None
    return re.compile(
        rb"\.(?:[\s\\]++|#[^\r\n]*+)*+"
        + re.escape(sym_bytes)
        + rb"(?![A-Za-z0-9_\x80-\xff])"
    )


class ModuleMatcher:
    """Necessary byte matcher for absolute and relative references to a module."""

    def __init__(self, module: str) -> None:
        self.module = module
        self.module_prefix = f"{module}."
        self.parts = tuple(module.split("."))
        self.is_ascii = all(part.isascii() for part in self.parts)
        self.seg_bytes = (
            tuple(part.encode("ascii") for part in self.parts) if self.is_ascii else ()
        )
        self.exact_bytes = b".".join(self.seg_bytes) if self.is_ascii else b""
        self.prefix_bytes = self.exact_bytes + b"." if self.is_ascii else b""
        self._exact: tuple[bytes, ...] = (
            tuple(b".".join(self.seg_bytes[i:]) for i in range(len(self.seg_bytes)))
            if self.is_ascii
            else ()
        )
        self._rev_segs: tuple[tuple[bytes, ...], ...] = (
            tuple(tuple(reversed(self.seg_bytes[i:])) for i in range(len(self.seg_bytes)))
            if self.is_ascii
            else ()
        )
        self._regex: tuple[re.Pattern[bytes] | None, ...] = (
            tuple(
                re.compile(
                    rb"(?:\s|\\)*\.(?:\s|\\)*".join(
                        re.escape(seg) for seg in self.seg_bytes[i:]
                    )
                )
                if len(self.seg_bytes) - i > 1
                else None
                for i in range(len(self.seg_bytes))
            )
            if self.is_ascii
            else ()
        )

    def matches_suffix(self, data: bytes, start: int) -> bool:
        if not self.is_ascii or start >= len(self.seg_bytes):
            return True
        if self._exact[start] in data:
            return True
        pattern = self._regex[start]
        if pattern is None:
            return False
        for seg in self._rev_segs[start]:
            if seg not in data:
                return False
        return pattern.search(data) is not None

    def can_reference_relative(self, data: bytes, package: str) -> bool:
        if not self.is_ascii:
            return True
        if not package or b"from" not in data or b"." not in data:
            return False
        pkg_parts = package.split(".")
        if pkg_parts[0] != self.parts[0]:
            return False
        if _REL_FROM_RE.search(data) is None:
            return False
        common = 1
        for left, right in zip(pkg_parts[1:], self.parts[1:]):
            if left != right:
                break
            common += 1
        if common >= len(self.parts):
            return True
        return self.matches_suffix(data, common)

    def can_reference(self, data: bytes, package: str) -> bool:
        if not self.is_ascii:
            return True
        if self.matches_suffix(data, 0):
            return True
        return self.can_reference_relative(data, package)


def _strip_bom(data: bytes) -> bytes:
    if data.startswith(b"\xef\xbb\xbf"):
        return data[3:]
    return data


def _first_two_lines(buf: bytes) -> tuple[bytes, ...]:
    first = _LINE_END_RE.search(buf)
    if first is None:
        return (buf,)
    line1 = buf[: first.start()]
    rest_start = first.end()
    second = _LINE_END_RE.search(buf, rest_start)
    line2 = buf[rest_start:] if second is None else buf[rest_start : second.start()]
    return (line1, line2)


def _has_non_safe_coding_cookie(buf: bytes) -> bool:
    for line in _first_two_lines(buf):
        if b"coding" not in line:
            continue
        match = _CODING_COOKIE_RE.match(line)
        if match is None:
            continue
        try:
            codec_name = codecs.lookup(match.group(1).decode("ascii")).name
        except (LookupError, UnicodeDecodeError):
            return True
        return codec_name not in _SAFE_CODECS
    return False


def _has_import_stmt(buf: bytes, matcher: ModuleMatcher, *, exact: bool) -> bool:
    for match in _IMPORT_STMT_RE.finditer(buf):
        ws_match = _WS_RUN_RE.match(buf, match.end())
        start = ws_match.end() if ws_match is not None else match.end()
        line_match = _LOGICAL_LINE_RE.match(buf, start)
        if line_match is None:
            continue
        body = line_match.group(0)
        if b"\\" in body:
            body = _BS_NEWLINE_RE.sub(b" ", body)
        for item in body.split(b","):
            parsed = _DOTTED_IN_IMPORT_RE.match(item)
            if parsed is None:
                continue
            raw_mod = parsed.group(1)
            if b" " in raw_mod or b"\t" in raw_mod or b"\f" in raw_mod:
                raw_mod = _HWS_RE.sub(b"", raw_mod)
            if raw_mod == matcher.exact_bytes:
                return True
            if not exact and raw_mod.startswith(matcher.prefix_bytes):
                return True
    return False


def _has_from_stmt(
    buf: bytes,
    package: str,
    index: ModuleIndex,
    matcher: ModuleMatcher,
    *,
    exact: bool,
    sym_re: re.Pattern[bytes] | None,
    allow_star: bool,
) -> bool:
    for match in _FROM_STMT_RE.finditer(buf):
        dots_match = _FROM_DOTS_RE.match(buf, match.end())
        if dots_match is None:
            continue
        dots_raw = dots_match.group(0)
        level = dots_raw.count(b".")
        cur = dots_match.end()
        if level > 0 and _KW_IMPORT_RE.match(buf, cur) is not None:
            mod_str: str | None = None
            after_import = cur + 6
        else:
            mod_match = _FROM_MOD_IMPORT_RE.match(buf, cur)
            if mod_match is None:
                continue
            mod_raw = mod_match.group("mod")
            if (
                b" " in mod_raw
                or b"\t" in mod_raw
                or b"\f" in mod_raw
                or b"\\" in mod_raw
            ):
                mod_raw = _MOD_WS_RE.sub(b"", mod_raw)
            mod_str = mod_raw.decode("latin-1")
            after_import = mod_match.end()

        base = index.resolve_relative(package, level, mod_str)
        if base is None:
            continue
        if exact:
            if base != matcher.module:
                continue
        elif base != matcher.module and not base.startswith(matcher.module_prefix):
            continue

        ws_match = _WS_RUN_RE.match(buf, after_import)
        tpos = ws_match.end() if ws_match is not None else after_import
        ch = buf[tpos : tpos + 1]
        if ch == b"*":
            if allow_star:
                return True
            continue
        if sym_re is None:
            return True
        if ch == b"(":
            paren_match = _PAREN_BODY_RE.match(buf, tpos + 1)
            if paren_match is None:
                return True
            body = _COMMENT_RE.sub(b" ", paren_match.group(0)[:-1])
            if sym_re.search(body) is not None:
                return True
        else:
            line_match = _LOGICAL_LINE_RE.match(buf, tpos)
            if line_match is not None and sym_re.search(line_match.group(0)) is not None:
                return True
    return False


def may_match_old(
    data: bytes,
    package: str,
    index: ModuleIndex,
    old_matcher: ModuleMatcher,
    symbol_mode: bool,
    old_sym_bytes: bytes | None,
    old_sym_re: re.Pattern[bytes] | None,
    old_attr_re: re.Pattern[bytes] | None = None,
) -> bool:
    if b"import" not in data:
        return False
    has_sym = not symbol_mode or old_sym_bytes is None or old_sym_bytes in data
    has_star = (
        symbol_mode
        and not has_sym
        and b"*" in data
        and b"from" in data
        and _STAR_IMPORT_RE.search(data) is not None
    )
    if symbol_mode and not has_sym and not has_star:
        return False
    has_abs = old_matcher.matches_suffix(data, 0)
    if not has_abs and not old_matcher.can_reference_relative(data, package):
        return False
    if not old_matcher.is_ascii:
        return True
    buf = _strip_bom(data)
    if _has_non_safe_coding_cookie(buf):
        return True
    exact = symbol_mode
    if b"from" in buf and _has_from_stmt(
        buf,
        package,
        index,
        old_matcher,
        exact=exact,
        sym_re=old_sym_re if symbol_mode else None,
        allow_star=True,
    ):
        return True
    if has_sym and has_abs:
        if symbol_mode and old_attr_re is not None and old_attr_re.search(buf) is None:
            return False
        return _has_import_stmt(buf, old_matcher, exact=exact)
    return False


def may_have_new_form(
    data: bytes,
    package: str,
    index: ModuleIndex,
    new_matcher: ModuleMatcher,
    symbol_mode: bool,
    new_sym_bytes: bytes | None,
    new_sym_re: re.Pattern[bytes] | None,
) -> bool:
    if b"import" not in data:
        return False
    has_abs = new_matcher.matches_suffix(data, 0)
    if not has_abs:
        if symbol_mode and new_sym_bytes is not None and new_sym_bytes not in data:
            return False
        if not new_matcher.can_reference_relative(data, package):
            return False
    if not new_matcher.is_ascii:
        return True
    buf = _strip_bom(data)
    if _has_non_safe_coding_cookie(buf):
        return True
    if has_abs:
        if _has_import_stmt(buf, new_matcher, exact=True):
            return True
        if symbol_mode and new_sym_bytes is not None and new_sym_bytes not in buf:
            return False
        return b"from" in buf and _has_from_stmt(
            buf,
            package,
            index,
            new_matcher,
            exact=True,
            sym_re=new_sym_re if symbol_mode else None,
            allow_star=False,
        )
    return _has_from_stmt(
        buf,
        package,
        index,
        new_matcher,
        exact=True,
        sym_re=new_sym_re if symbol_mode else None,
        allow_star=False,
    )


__all__ = [
    "ModuleMatcher",
    "compile_attr_re",
    "compile_symbol_re",
    "may_have_new_form",
    "may_match_old",
]
