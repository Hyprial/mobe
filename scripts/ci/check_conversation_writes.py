#!/usr/bin/env python3
# A conversation is one Yjs (CRDT) file that its members write together. Every feature reads and writes it through the
# conversation module. Sending means writing the message into the local file; the sender does not choose a device and
# keeps no copy per recipient. Owner, 2026-12-24:
# 「发送信息的本质是在自己本地的crdt文件中写下消息，具体是被哪个设备先读取、更新，并不需要发送方去处理」 and
# 「所有对话要不要统一用同一种做法: 对，都用CRDT同步的做法，而且理论上应该调用conversation 的接口而不是自己去写」.
#
# Owner, 2026-12-24, on the interface: 「所有使用对话的功能，应该调用conversation的接口（例如conversation.new, conversation.mention
# 之类的），conversation module统一封装yjs，各功能模块不应该自己去实现conversation功能的调用」.
#
# Rules, all by AST over src/mobe. COPY only reminds; IMPORT, BODY, SEND, ENTRY, CHANNEL, READ and QUEUE have a ledger;
# OPEN, SURFACE and SQL have none and always block.
# - IMPORT: outside CONVERSATIONS a file imports only the names in the __all__ of INTERFACE, which this check reads.
#   Names that FACADE passes on from CONVERSATIONS count where they are imported, and so does passing them on.
# - OPEN: only COMPOSITION creates the module, with OPENER.
# - SURFACE: the public methods of INTERFACE_CLASS are the verbs of the interface table in the design (VERBS), no others.
# pycrdt itself is refused by check_crdt_access.py (R1).
# - BODY: outside CONVERSATIONS nobody calls the block writers (WRITERS) or writes text to a conversation path. A path
#   is a conversation path when it holds block_path(...), GROUPS_ROOT or a literal under conversations/ or ending in
#   .blocks. Only the argument that names the file is read, not the content.
# - SEND: outside the old modules nobody uses the old one-by-one delivery (OLD_NAMES, PEER_NAMES, OLD_IMPORTS),
#   addresses a message to a device with `reply_device`, or builds a UserDeliveryRequest. Only the reminders in NOTICES,
#   which are never shown in a conversation, may build one; a new kind of reminder is added there.
#   PEER_NAMES are common words, so they count only when they come from the peer module. A bare name counts only when the
#   file imports it, so a local variable of the same name is not a use.
# - Imports: importing a name without renaming it does not count, because the use is counted. An import under another
#   name, any import of OLD_IMPORTS, and a star import from an old module or CONVERSATIONS count at the import.
# - ENTRY: the public functions, classes and methods of the old modules. A new one is a new entry of the old kind.
#   Private helpers are free, so that a defect in the old code can still be fixed.
# - CHANNEL: the encrypted device channel stays, because conversation records are replicated over it. Only the files that
#   use it outside CHANNEL_HOME are counted, one per file, whatever they do with it. Looking up which devices exist
#   (routes_for) does not count: record replication needs it, and a message cannot be sent without the channel.
# - READ: outside CONVERSATIONS nobody decodes conversation blocks (READERS) or reads text from a conversation path.
# - QUEUE: outside QUEUE_HOMES nobody takes messages from the delivery queue (QUEUE_READS). Counts and delivery states
#   are not listed: after the switch the queue only says who has something new. The recorder, which copies the queue
#   into the conversation file, is counted too, because it goes away with the switch.
# - SQL (blocks, no ledger): only QUEUE_HOMES name the queue's tables in a statement. Upper-case keywords count in any
#   string; other cases only when the string starts as a statement, because "into inbox" is also ordinary English.
# - COPY (reminder): a table with a message text column, or a class named like a delivery queue, that is new against
#   the base. Adapters and workflows have good reasons for both, so it never fails the run.
#
# The old modules are everything in OLD_PACKAGE except KEPT_MODULES, plus OLD_MODULES. The lists came from the author of
# the conversation log design. The old path keeps running until the switch, so the ledger shrinks and need not be empty.
#
# Ledger rows are path, function, rule and count (function is * for CHANNEL); stale rows fail. A rule absent from the
# base check's literal LEDGER_RULES may list its first rows. Once declared, its total never grows, even from zero rows.
# A row of an established rule may grow only when other rows of the rule lost as much, so that moving code passes;
# each gain is printed.
# Known gaps: removing one use and adding another elsewhere looks like a move; an entry fetched by a computed name, a
# path built by a helper, and a `**` argument that is not a dict literal of the same function are not seen (a
# UserDeliveryRequest built from such an argument counts). A PR that renames a rule here can list its uses as first rows.
# After this file moves, the next PR stops with "has a ledger but cannot read": set `path` in _base_ledger_rules to the
# new place in that PR; its base already holds the new file. Each run first checks its own controls.
# Exit codes: 0 pass, 1 violation, 2 bad input, 3 control failure.
"""Keep conversation content behind the conversation module, and new code off the old one-by-one delivery.

    check_conversation_writes.py [--base-ref <full SHA>]
    check_conversation_writes.py --write-pruned-baseline --base-ref <full SHA>
"""

from __future__ import annotations

import argparse
import ast
import codecs
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass
import json
from pathlib import Path
import re
import subprocess
import sys
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
SCAN_ROOT = "src/mobe"
BASELINE_RELATIVE_PATH = "scripts/ci/conversation-writes-baseline.json"
DESIGN = "docs/design/conversation-files-2026-12-24.md"
FULL_SHA = re.compile(r"[0-9a-f]{40}")

CONVERSATIONS = "src/mobe/core/domain/messaging/conversations"
MESSAGING = "src/mobe/core/app/application/messaging"
INTERFACE = f"{CONVERSATIONS}/interface"
INTERFACE_CLASS = "Conversations"
OPENER = "open_conversations"
COMPOSITION = "src/mobe/core/app/composition/conversations/"
FACADE = "src/mobe/core/domain/messaging/interface"
VERBS = frozenset({
    "new", "change", "info", "send", "edit", "recall", "mark", "recap", "publish", "history", "recent", "find", "published",
    "updates", "done", "watch",
})
OLD_PACKAGE = f"{MESSAGING}/direct_users"
KEPT_MODULES = frozenset({f"{OLD_PACKAGE}/{name}.py" for name in ("__init__", "owner", "owner_channel")})
CHANNEL_HOME = f"{MESSAGING}/inbox_surface/groups/remote"
OLD_MODULES = frozenset({f"{CHANNEL_HOME}/{name}.py" for name in ("exchange", "authority")})

WRITERS = frozenset({"update_blocks", "append_blocks"})
READERS = frozenset({"read_blocks", "decode_blocks"})
TEXT_READERS = frozenset({"read_text", "read_text_snapshot"})
QUEUE_HOMES = ("src/mobe/core/domain/messaging/inbox/", "src/mobe/core/domain/messaging/delivery/")
QUEUE_READS = frozenset({
    "conversation_messages", "conversation_groups", "interaction_rows_after", "interaction_row_at", "retained_body",
    "fetched_between", "pending_all", "pending_messages", "dispatchable_messages", "fetch_pending", "admitted_pending",
    "admitted_dispatchable", "batch_snapshot", "workflow_replies", "earlier_in_conversation", "harness_failure_original",
    "direct_origin", "owner_returns", "correlated_request", "correlated_reply", "lookup_send", "key_lookup_send",
    "outbox_items", "outbox_item", "outbox_item_for_message",
})
_QUEUE_TABLE = r"\b(?:FROM|JOIN|INTO|UPDATE)\s+(?:\w+\.)?[\"`\[]?(?i:(inbox|outbox|sender_copies))\b"
QUEUE_TABLES = re.compile(_QUEUE_TABLE)
QUEUE_TABLES_ANY_CASE = re.compile(_QUEUE_TABLE, re.IGNORECASE)
STATEMENT = re.compile(r"\s*(?:SELECT|INSERT|UPDATE|DELETE|REPLACE|WITH)\b", re.IGNORECASE)
TEXT_WRITERS = frozenset({"write_text", "write_text_stored"})
PATH_NAMES = frozenset({"block_path", "GROUPS_ROOT"})
OLD_NAMES = frozenset({
    "recipient_pin", "reply_pin", "user_delivery_request",
    "DirectMessages", "GroupExchange", "SharedLog", "_direct_messages",
})
PEER = f"{OLD_PACKAGE}/peer"
PEER_NAMES = frozenset({"agent_author", "verify_size", "body_bytes"})
OLD_IMPORTS = frozenset({f"{OLD_PACKAGE}/owner_history", f"{CHANNEL_HOME}/authority"})
CHANNEL_NAMES = frozenset({"dm_seal", "dm_open", "GroupChannel"})
CHANNEL_METHODS = frozenset({"dm-seal", "dm-open"})
DEVICE_FIELD = "reply_device"
USER_REQUEST = "UserDeliveryRequest"
NOTICES = ("quota-watchdog", "inbox-watchdog", "daemon-", "_ORGFS_NOTICE_NAMESPACE")
QUEUE_CLASS = re.compile(r"(Outbox|Mailbox|Courier|PerDevice|PerRecipient)")
TABLE = re.compile(r"CREATE TABLE(?: IF NOT EXISTS)?\s+(\w+)\s*\((.*)", re.IGNORECASE | re.DOTALL)
TEXT_COLUMN = re.compile(r"(?:^|,)\s*(body|message|message_text|text|content)\s+(?:TEXT|BLOB)\b", re.IGNORECASE)

EXCEPTION = "if an exception is needed, explain it in an issue first; do not add a ledger row"
LEDGER_RULES = ("IMPORT", "BODY", "SEND", "ENTRY", "CHANNEL", "READ", "QUEUE")
HARD_RULES = ("OPEN", "SURFACE", "SQL")
ADVICE = {
    "IMPORT": "use a method of Conversations from mobe.core.domain.messaging.conversations.interface; if the interface "
              "table has none for it, ask for one there instead of reaching inside the module",
    "OPEN": f"only {COMPOSITION} creates the module; take the instance that it passes in",
    "SURFACE": "the interface table in the design lists the methods; change the table first",
    "BODY": "write conversation content only through mobe.core.domain.messaging.conversations.interface; "
            "do not write its files or keep a second copy",
    "SEND": "write the message into the local conversation record and let replication carry it; "
            "do not choose a device, seal per device or call the old delivery",
    "ENTRY": "the old per-device delivery gets no new entry; add the behaviour to the conversation module, "
             "or keep a repair private to the old module",
    "CHANNEL": "the device channel carries conversation records between devices and is used from "
               f"{CHANNEL_HOME}; to replicate records, add it there; to send a message, write it into the local "
               "record; looking up devices with routes_for is free",
    "READ": "read conversation content, lists and recent messages only through "
            "mobe.core.domain.messaging.conversations.interface; do not open or decode its files",
    "QUEUE": "read the message from the conversation, not from the delivery queue; "
             "the queue may only say who has something new",
    "SQL": "do not query the delivery queue's tables; read the conversation through its module",
    "COPY": "if this holds conversation text, keep it in the conversation record instead of a queue or a table",
}

Key = tuple[str, str, str]


@dataclass(frozen=True, order=True)
class Finding:
    path: str
    line: int
    rule: str
    function: str
    detail: str


@dataclass(frozen=True)
class Surface:
    """What the conversation module offers, and the module names that FACADE passes on."""

    public: frozenset[str] = frozenset()
    forwarded: frozenset[str] = frozenset()


def _is_old(path: str) -> bool:
    return path in OLD_MODULES or (path.startswith(OLD_PACKAGE + "/") and path not in KEPT_MODULES)


def _module_path(name: str) -> str:
    return "/".join(["src", *name.split(".")])


def _imported_module(path: str, node: ast.ImportFrom) -> str:
    """The repository path, without a suffix, of the module that ``node`` imports from."""

    parts = [*(node.module or "").split(".")] if node.module else []
    if not node.level:
        return _module_path(node.module or "")
    return "/".join([*path.split("/")[:-node.level], *parts])


def _last_name(node: ast.AST) -> str:
    if isinstance(node, ast.Attribute):
        return node.attr
    if isinstance(node, ast.Name):
        return node.id
    return ""


def _is_conversation_path(node: ast.AST) -> bool:
    for item in ast.walk(node):
        if _last_name(item) in PATH_NAMES:
            return True
        if isinstance(item, ast.Constant) and isinstance(item.value, str):
            if item.value.lstrip("/").startswith("conversations/") or item.value.endswith(".blocks"):
                return True
    return False


def _is_encoding(node: ast.AST) -> bool:
    """Whether a literal names a codec, as in ``path.write_text(data, "utf-8")``."""

    if not isinstance(node, ast.Constant) or not isinstance(node.value, str):
        return False
    try:
        codecs.lookup(node.value)
    except (LookupError, ValueError):
        return False
    return True


def _file_argument(call: ast.Call) -> list[ast.AST]:
    """What names the file: (space, node, content), (path, content), or the object of a pathlib call."""

    named = [keyword.value for keyword in call.keywords if keyword.arg in ("node", "path")]
    if named:
        return named
    given = len(call.args) + sum(keyword.arg == "content" for keyword in call.keywords)
    if given >= 3 and len(call.args) > 1:
        return [call.args[1]]
    if given == 2 and call.args and not _is_encoding(call.args[-1]):
        return [call.args[0]]
    return [call.func.value] if isinstance(call.func, ast.Attribute) else []


def _is_notice(node: ast.AST) -> bool:
    if isinstance(node, ast.JoinedStr) and node.values:
        first = node.values[0]
        node = first.value if isinstance(first, ast.FormattedValue) else first
    text = node.value if isinstance(node, ast.Constant) else _last_name(node)
    return isinstance(text, str) and text.startswith(NOTICES)


def _local_dicts(function: ast.AST) -> dict[str, ast.Dict]:
    """Names bound exactly once in ``function``, to a dict literal."""

    bound = Counter(
        node.id for node in ast.walk(function) if isinstance(node, ast.Name) and not isinstance(node.ctx, ast.Load)
    )
    found: dict[str, ast.Dict] = {}
    for node in ast.walk(function):
        targets = node.targets if isinstance(node, ast.Assign) else [node.target] if isinstance(node, ast.AnnAssign) else []
        if len(targets) == 1 and isinstance(targets[0], ast.Name) and isinstance(node.value, ast.Dict):
            if bound[targets[0].id] == 1:
                found[targets[0].id] = node.value
    return found


def _read_argument(call: ast.Call) -> list[ast.AST]:
    """What names the file: (space, node), (path), or the object of a pathlib call."""

    named = [keyword.value for keyword in call.keywords if keyword.arg in ("node", "path")]
    if named:
        return named
    given = [item for item in call.args if not _is_encoding(item)]
    if given:
        return [given[min(len(given), 2) - 1]]
    return [call.func.value] if isinstance(call.func, ast.Attribute) else []


def _inside(module: str) -> bool:
    return f"{module}/".startswith(CONVERSATIONS + "/")


class _Scanner(ast.NodeVisitor):
    def __init__(self, path: str, tree: ast.AST, surface: Surface) -> None:
        self.surface = surface
        self.path = path
        self.found: list[Finding] = []
        self.scopes: list[tuple[str, bool]] = []
        self.old = _is_old(path)
        self.owner = path.startswith(CONVERSATIONS + "/")
        self.queue_home = path.startswith(QUEUE_HOMES)
        self.channel_home = path.startswith(CHANNEL_HOME + "/")
        self.dicts: list[dict[str, ast.Dict]] = [{}]
        self.imported: set[str] = set()
        self.from_peer: set[str] = set()
        self.peers = {"peer"}
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom):
                module = _imported_module(path, node)
                self.imported.update(alias.asname or alias.name for alias in node.names)
                if module == PEER:
                    self.from_peer.update(alias.asname or alias.name for alias in node.names)
                self.peers.update(alias.asname or alias.name for alias in node.names if f"{module}/{alias.name}" == PEER)
            elif isinstance(node, ast.Import):
                self.peers.update(alias.asname for alias in node.names if alias.asname and _module_path(alias.name) == PEER)

    def _hit(self, node: ast.AST, rule: str, detail: str) -> None:
        function = ".".join(name for name, _is_class in self.scopes) or "<module>"
        self.found.append(Finding(self.path, getattr(node, "lineno", 0), rule, function, detail))

    def _use(self, node: ast.AST, name: str, from_peer: bool = False) -> None:
        if name in (OLD_NAMES | PEER_NAMES if from_peer else OLD_NAMES) and not self.old:
            self._hit(node, "SEND", f"uses {name}")
        if name in CHANNEL_NAMES:
            self._channel(node, name)
        if name in READERS and not self.owner:
            self._hit(node, "READ", f"uses {name}")
        if name in QUEUE_READS and not self.queue_home:
            self._hit(node, "QUEUE", f"uses {name}")
        if name in WRITERS and not self.owner:
            self._hit(node, "BODY", f"uses {name}")

    def _channel(self, node: ast.AST, name: str) -> None:
        if not self.channel_home and not any(item.rule == "CHANNEL" for item in self.found):
            self.found.append(Finding(self.path, getattr(node, "lineno", 0), "CHANNEL", "*", f"uses {name}"))

    def _scope(self, node: Any, is_class: bool) -> None:
        if self.owner and self.scopes == [(INTERFACE_CLASS, True)] and not node.name.startswith("_"):
            if node.name not in VERBS:
                self._hit(node, "SURFACE", f"{INTERFACE_CLASS}.{node.name} is not in the interface table")
        public = not node.name.startswith("_") and all(
            is_outer and not name.startswith("_") for name, is_outer in self.scopes
        )
        self.scopes.append((node.name, is_class))
        if self.old and public:
            self._hit(node, "ENTRY", f"public {'class' if is_class else 'function'} {node.name}")
        if is_class and QUEUE_CLASS.search(node.name):
            self._hit(node, "COPY", f"class {node.name} looks like a delivery queue")
        self.generic_visit(node)
        self.scopes.pop()

    def visit_ClassDef(self, node: ast.ClassDef) -> None:
        self._scope(node, True)

    def visit_FunctionDef(self, node: ast.FunctionDef | ast.AsyncFunctionDef) -> None:
        self.dicts.append({**self.dicts[-1], **_local_dicts(node)})
        self._scope(node, False)
        self.dicts.pop()

    visit_AsyncFunctionDef = visit_FunctionDef

    def visit_Import(self, node: ast.Import) -> None:
        for alias in node.names:
            if not self.old and _module_path(alias.name) in OLD_IMPORTS:
                self._hit(node, "SEND", f"imports {alias.name}")
            module = _module_path(alias.name)
            if not self.owner and _inside(module) and module != INTERFACE:
                self._hit(node, "IMPORT", f"imports {alias.name}")

    def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
        module = _imported_module(self.path, node)
        for alias in node.names:
            if not self.old and OLD_IMPORTS & {module, f"{module}/{alias.name}"}:
                self._hit(node, "SEND", f"imports {alias.name} from the old delivery")
            elif alias.name == "*" and not self.old and _is_old(f"{module}.py"):
                self._hit(node, "SEND", "star import from the old delivery")
            if not self.owner:
                self._conversation_import(node, module, alias.name)
            if alias.asname not in (None, alias.name):
                self._use(node, alias.name, module == PEER)

    def _opener(self, node: ast.AST) -> None:
        if not self.owner and not self.path.startswith(COMPOSITION):
            self._hit(node, "OPEN", f"uses {OPENER}")

    def _conversation_import(self, node: ast.ImportFrom, module: str, name: str) -> None:
        if name == OPENER and _inside(module):
            if not self.path.startswith(COMPOSITION):
                self._hit(node, "OPEN", f"imports {OPENER}")
            return
        if module == INTERFACE:
            inside = name not in self.surface.public or self.path == f"{FACADE}.py"
        elif module == FACADE:
            inside = name in self.surface.forwarded or (name == "*" and bool(self.surface.forwarded))
        else:
            inside = _inside(module) and f"{module}/{name}" != INTERFACE or f"{module}/{name}" == CONVERSATIONS
        if inside:
            self._hit(node, "IMPORT", f"imports {name} from {module.removeprefix('src/').replace('/', '.')}")

    def visit_Name(self, node: ast.Name) -> None:
        if isinstance(node.ctx, ast.Load) and node.id in self.imported:
            self._use(node, node.id, node.id in self.from_peer)

    def visit_Attribute(self, node: ast.Attribute) -> None:
        if isinstance(node.ctx, ast.Load):
            if node.attr == OPENER:
                self._opener(node)
            self._use(node, node.attr, _last_name(node.value) in self.peers)
        self.generic_visit(node)

    def _statement(self, node: ast.expr, text: str) -> None:
        pattern = QUEUE_TABLES_ANY_CASE if STATEMENT.match(text) else QUEUE_TABLES
        queue = None if self.queue_home else pattern.search(text)
        if queue and not any(item.rule == "SQL" and item.line == node.lineno for item in self.found):
            self._hit(node, "SQL", f"queries the table {queue.group(1)}")

    def visit_JoinedStr(self, node: ast.JoinedStr) -> None:
        self._statement(node, "".join(
            part.value if isinstance(part, ast.Constant) and isinstance(part.value, str) else "x" for part in node.values
        ))
        self.generic_visit(node)

    def visit_Constant(self, node: ast.Constant) -> None:
        if not isinstance(node.value, str):
            return
        if node.value in CHANNEL_METHODS:
            self._channel(node, node.value)
        self._statement(node, node.value)
        table = TABLE.search(node.value)
        if table and TEXT_COLUMN.search(table.group(2)):
            self._hit(node, "COPY", f"table {table.group(1)} holds message text")

    def _keywords(self, call: ast.Call) -> list[tuple[object, ast.expr]]:
        """The call's keywords, with ``**`` read from a dict literal given there or bound in the same function."""

        found: list[tuple[object, ast.expr]] = []
        for keyword in call.keywords:
            if keyword.arg is not None:
                found.append((keyword.arg, keyword.value))
                continue
            literal = self.dicts[-1].get(keyword.value.id) if isinstance(keyword.value, ast.Name) else keyword.value
            if isinstance(literal, ast.Dict):
                found.extend((key.value, value) for key, value in zip(literal.keys, literal.values, strict=True)
                             if isinstance(key, ast.Constant))
        return found

    def visit_Call(self, node: ast.Call) -> None:
        name = _last_name(node.func)
        if name == "getattr" and len(node.args) > 1 and isinstance(node.args[1], ast.Constant):
            if node.args[1].value == OPENER:
                self._opener(node)
            self._use(node, str(node.args[1].value), _last_name(node.args[0]) in self.peers)
        if name in TEXT_WRITERS and not self.owner and any(map(_is_conversation_path, _file_argument(node))):
            self._hit(node, "BODY", f"{name} to a conversation path")
        if name in TEXT_READERS and not self.owner and any(map(_is_conversation_path, _read_argument(node))):
            self._hit(node, "READ", f"{name} from a conversation path")
        if not self.old:
            keywords = self._keywords(node)
            for key, value in keywords:
                if key == DEVICE_FIELD and not (isinstance(value, ast.Constant) and value.value is None):
                    self._hit(node, "SEND", f"sets {DEVICE_FIELD}")
            if name == USER_REQUEST and not any(key == "conversation_id" and _is_notice(value) for key, value in keywords):
                self._hit(node, "SEND", f"builds a {USER_REQUEST} that is not a known reminder")
        self.generic_visit(node)


def scan_source(source: str, relative: str, surface: Surface = Surface()) -> list[Finding]:
    tree = ast.parse(source, filename=relative)
    scanner = _Scanner(relative, tree, surface)
    scanner.visit(tree)
    return scanner.found


def read_surface(root: Path) -> Surface:
    """The names INTERFACE lists in ``__all__`` and the names FACADE imports from the module; empty without the files."""

    public: frozenset[str] = frozenset()
    interface = next((path for path in (root / INTERFACE / "__init__.py", root / f"{INTERFACE}.py") if path.is_file()), None)
    if interface is not None:
        lists = [node.value for node in ast.parse(interface.read_text(encoding="utf-8")).body
                 if isinstance(node, ast.Assign) and [_last_name(target) for target in node.targets] == ["__all__"]]
        if len(lists) != 1:
            raise ValueError(f"{INTERFACE} must assign __all__ once, as a literal")
        public = frozenset(ast.literal_eval(lists[0]))
    facade = root / f"{FACADE}.py"
    forwarded = frozenset(
        alias.asname or alias.name
        for node in (ast.walk(ast.parse(facade.read_text(encoding="utf-8"))) if facade.is_file() else ())
        if isinstance(node, ast.ImportFrom) and _inside(_imported_module(f"{FACADE}.py", node)) for alias in node.names
    )
    return Surface(public, forwarded)


def scan(root: Path) -> list[Finding]:
    surface = read_surface(root)
    files = sorted((root / SCAN_ROOT).rglob("*.py"))
    if not files:
        raise ValueError(f"{SCAN_ROOT} holds no Python files")
    found: list[Finding] = []
    for path in files:
        found.extend(scan_source(path.read_text(encoding="utf-8"), path.relative_to(root).as_posix(), surface))
    return sorted(found)


OUTSIDE = f"{MESSAGING}/control.py"
OLD_FILE = f"{OLD_PACKAGE}/control.py"
REMOTE_FILE = f"{CHANNEL_HOME}/control.py"
QUEUE_FILE = f"{QUEUE_HOMES[0]}control.py"
OWNER_FILE = f"{CONVERSATIONS}/control.py"
CREATOR = f"{COMPOSITION}control.py"
CONTROL_SURFACE = Surface(frozenset({INTERFACE_CLASS, OPENER, "Message"}), frozenset({"read_blocks", "GroupLog"}))
IN = "mobe.core.domain.messaging.conversations"
CONTROLS: dict[str, tuple[str, str, list[str]]] = {
    "choose a device": (OUTSIDE, "from .direct_users.peer import recipient_pin\ndef f(a):\n    recipient_pin(a, 'u')\n", ["SEND"]),
    "choose a device under another name": (OUTSIDE, "from .direct_users.peer import recipient_pin as pick\n", ["SEND"]),
    "choose a device through the module": (OUTSIDE, "def f(a):\n    return peer.recipient_pin(a)\n", ["SEND"]),
    "reach the channel": (OUTSIDE, "def f(self, m):\n    self._direct_messages.deliver(m)\n", ["SEND"]),
    "reach the channel by getattr": (OUTSIDE, "def f(a):\n    return getattr(a, '_direct_messages', None)\n", ["SEND"]),
    "seal for one device": (OUTSIDE, "def f(keys, p):\n    return keys.dm_seal(p) or keys.dm_open(p)\n", ["CHANNEL"]),
    "seal by method name": (OUTSIDE, "def f(rpc, p):\n    return rpc.request('dm-seal', p)\n", ["CHANNEL"]),
    "address a device": (OUTSIDE, "def f(m, pin):\n    return replace(m, reply_device=pin)\n", ["SEND"]),
    "send a conversation message to a user": (
        OUTSIDE, "def f(c):\n    return UserDeliveryRequest(message=text, conversation_id=c)\n", ["SEND"]),
    "send a reminder to a user": (
        OUTSIDE, "def f(k):\n    a = UserDeliveryRequest(message=t, conversation_id='quota-watchdog')\n"
        "    return a, UserDeliveryRequest(message=t, conversation_id=f'daemon-{k}')\n", []),
    "send to a user with a fixed id": (
        OUTSIDE, "def f(c):\n    a = UserDeliveryRequest(message=t, conversation_id='group:fixed')\n"
        "    return a, UserDeliveryRequest(message=t, conversation_id=f'group:{c}')\n", ["SEND", "SEND"]),
    "send to a user from a frame": (
        OUTSIDE, "def f(frame):\n    return UserDeliveryRequest(**frame['request'])\n", ["SEND"]),
    "address a device through a dict": (
        OUTSIDE, "def f(m, pin):\n    more = {'reply_device': pin}\n"
        "    return replace(m, **{'reply_device': pin}), replace(m, **more)\n", ["SEND", "SEND"]),
    "address a device through an annotated dict": (
        OUTSIDE, "def f(m, pin):\n    more: dict[str, object] = {'reply_device': pin}\n    return replace(m, **more)\n",
        ["SEND"]),
    "measure for one device": (
        OUTSIDE, "from .direct_users import peer as p\nfrom .direct_users.peer import verify_size\n"
        "def f(peer, m):\n    return peer.body_bytes(m), p.body_bytes(m), verify_size(m)\n", ["SEND"] * 3),
    "measure something else": (
        OWNER_FILE, "from .validation import body_bytes, verify_size\ndef f(e):\n"
        "    return verify_size(e), body_bytes(e), item.body_bytes\n", []),
    "import an old module by its full name": (
        OUTSIDE, "import mobe.core.app.application.messaging.direct_users.owner_history as h\n"
        "import mobe.core.app.application.messaging.inbox_surface.groups.remote.authority\nimport json\n",
        ["SEND", "SEND"]),
    "star imports": (
        OUTSIDE, f"from {IN} import *\nfrom {IN}.interface import *\nfrom mobe.core.domain.messaging.interface import *\n"
        "from .direct_users.peer import *\nfrom mobe.kernel import *\n", ["IMPORT"] * 3 + ["SEND"]),
    "use the interface": (
        OUTSIDE, f"from {IN}.interface import Conversations, Message\nfrom {IN} import interface\nimport {IN}.interface\n"
        "def f(talk):\n    return talk.history(c)\n", []),
    "reach inside the module": (
        OUTSIDE, f"from {IN}.groups import GroupLog\nfrom {IN} import RecordStore\nimport {IN}.record as r\n"
        f"from mobe.core.domain.messaging import conversations\nfrom {IN}.interface import Hidden\n", ["IMPORT"] * 5),
    "reach inside through the facade": (
        OUTSIDE, "from mobe.core.domain.messaging.interface import GroupLog, Alarm\n", ["IMPORT"]),
    "pass a new name on": (f"{FACADE}.py", "from .conversations.interface import Message\nfrom .alarm import Alarm\n", ["IMPORT"]),
    "create the module elsewhere": (
        OUTSIDE, f"from {IN}.interface import open_conversations\nfrom {IN} import interface\n"
        "def f():\n    return interface.open_conversations(), getattr(interface, 'open_conversations')\n", ["OPEN"] * 3),
    "create the module": (CREATOR, f"from {IN}.interface import open_conversations\nopen_conversations()\n", []),
    "a method outside the table": (
        OWNER_FILE, "class Conversations:\n    def send(self):\n        pass\n    def _lock(self):\n        pass\n"
        "    def raw(self):\n        pass\n", ["SURFACE"]),
    "find the devices to replicate with": (
        OUTSIDE, "from .direct_users.peer import routes_for\ndef f(app):\n    return routes_for(app)\n", []),
    "send to the devices found": (
        OUTSIDE, "def f(app, m):\n    for route in peer.routes_for(app):\n        app.keys.dm_seal(route, m)\n",
        ["CHANNEL"]),
    "mention a conversation path in the content": (
        OUTSIDE, "def f(fs):\n    fs.write_text(s, 'audit.json', 'conversations/a.blocks')\n"
        "    owner.write_text('audit.json', 'conversations/a.blocks')\n    path.write_text('conversations/a.blocks')\n"
        "    path.write_text('conversations/a.blocks', 'utf-8')\n"
        "    path.write_text('conversations/a.blocks', encoding='utf-8')\n", []),
    "write the file in other forms": (
        OUTSIDE, "def f(fs, c):\n    fs.write_text(s, block_path(c), content=t)\n"
        "    fs.write_text(s, node=block_path(c), content=t)\n    owner.write_text(block_path(c), t)\n"
        "    (root / block_path(c)).write_text(t)\n"
        "    (root / block_path(c)).write_text(t, 'utf-8')\n", ["BODY"] * 5),
    "import the old history repair": (OUTSIDE, "from .direct_users import owner_history\n", ["SEND"]),
    "import the old group authority": (OUTSIDE, "from .inbox_surface.groups.remote.authority import handle\n", ["SEND"]),
    "import another authority": (OUTSIDE, "from mobe.core.domain.pac.graphs.authority import handle\n", []),
    "read the roster": (OUTSIDE, "from .direct_users import verified_roster\nverified_roster(app)\n", []),
    "replicate over the channel": (
        REMOTE_FILE, "from .channel import GroupChannel\ndef pull(app):\n    return GroupChannel(app), peer.routes_for(app)\n",
        []),
    "address no device": (OUTSIDE, "def f(m):\n    return replace(m, reply_device=None)\n", []),
    "write blocks elsewhere": (OUTSIDE, "def f(fs):\n    return log.update_blocks(fs, s, c, change)\n", ["BODY"]),
    "write the file": (
        OUTSIDE, "def f(fs, c):\n    fs.write_text(s, block_path(c), body, blocks=True, expect_version=v)\n", ["BODY"]),
    "write the file by literal": (
        OUTSIDE, "def f(fs, c):\n    fs.write_text(s, f'conversations/{c}.blocks', body, blocks=True)\n", ["BODY"]),
    "write another document": (OUTSIDE, "def f(fs):\n    fs.write_text(s, 'members.json', body)\n", []),
    "conversation module writes": (
        OWNER_FILE, "from .record import update_blocks\ndef f(fs):\n    update_blocks(fs)\n"
        "    fs.write_text(s, block_path(c), body)\n", []),
    "read blocks elsewhere": (
        OUTSIDE, "from x import read_blocks\ndef f(fs):\n    return read_blocks(fs, s, c)\n", ["READ"]),
    "read the file": (OUTSIDE, "def f(fs, c):\n    return fs.read_text(s, block_path(c))\n", ["READ"]),
    "read the file in other forms": (
        OUTSIDE, "def f(fs, c):\n    fs.read_text(s, node=block_path(c))\n    owner.read_text(block_path(c))\n"
        "    (root / block_path(c)).read_text('utf-8')\n    fs.read_text(s, block_path(c), 'utf-8')\n", ["READ"] * 4),
    "read another document": (OUTSIDE, "def f(fs):\n    return fs.read_text(s, 'members.json')\n", []),
    "read a message from the queue": (
        OUTSIDE, "def f(self, a):\n    return self._inbox.pending_messages(a)\n", ["QUEUE"]),
    "pass a queue read on": (OUTSIDE, "def f(self):\n    return partial(self._inbox.outbox_items)\n", ["QUEUE"]),
    "count the queue": (OUTSIDE, "def f(self, a):\n    return self._inbox.pending_count(a)\n", []),
    "the recorder reads the queue": (
        OWNER_FILE, "def f(self):\n    return self._feed.interaction_rows_after(0)\n", ["QUEUE"]),
    "the queue reads itself": (QUEUE_FILE, "def f(self, db):\n    db.execute('SELECT * FROM inbox')\n"
                               "    return self.pending_messages(a)\n", []),
    "query the queue": (OUTSIDE, "def f(db):\n    db.execute('SELECT body FROM outbox WHERE id=?')\n", ["SQL"]),
    "query the queue in a format string": (
        OUTSIDE, "def f(db, c):\n    db.execute(f'SELECT {c} FROM sender_copies')\n", ["SQL"]),
    "query the queue in other forms": (
        OUTSIDE, "def f(db, c):\n    db.execute('select body from inbox where id=1')\n"
        "    db.execute('SELECT body FROM INBOX')\n    db.execute('insert or ignore into main.outbox values (1)')\n"
        "    db.execute(f'select {c} from sender_copies')\n    db.execute('SELECT 1 FROM \"inbox\"')\n", ["SQL"] * 5),
    "write English about the queue": (
        OUTSIDE, "def f(log, n):\n    log('put the row into inbox')\n    log(f'{n} rows from outbox')\n", []),
    "query another table": (OUTSIDE, "def f(db):\n    db.execute('SELECT * FROM outbox_state')\n", []),
    "new public function in the old code": (OLD_FILE, "def send_again(app):\n    pass\n", ["ENTRY"]),
    "new public method in the old code": (OLD_FILE, "class A:\n    def push(self):\n        pass\n", ["ENTRY", "ENTRY"]),
    "private repair in the old code": (
        OLD_FILE, "def _repair(app):\n    def inner():\n        pass\n    return recipient_pin(app)\n"
        "class _Hidden:\n    def run(self):\n        pass\n", []),
    "local variable of the same name": (OUTSIDE, "def f():\n    user_targets = []\n    return user_targets\n", []),
    "plain import": (OUTSIDE, "from .direct_users.peer import recipient_pin\n", []),
    "prose": (OUTSIDE, '"""recipient_pin and dm-seal and conversations/x.blocks."""\n', []),
    "queue class": (OUTSIDE, "class GroupOutbox:\n    pass\n", ["COPY"]),
    "text table": (OUTSIDE, "S = 'CREATE TABLE IF NOT EXISTS later (id TEXT PRIMARY KEY, body TEXT NOT NULL)'\n", ["COPY"]),
    "state table": (OUTSIDE, "S = 'CREATE TABLE later (id TEXT PRIMARY KEY, state TEXT NOT NULL)'\n", []),
}


def control_failures() -> list[str]:
    failures = []
    for name, (path, source, expected) in CONTROLS.items():
        rules = sorted(finding.rule for finding in scan_source(source, path, CONTROL_SURFACE))
        if rules != expected:
            failures.append(f"control {name!r}: expected {expected}, got {rules}")
    return failures


def ledger_counts(found: Iterable[Finding]) -> Counter[Key]:
    return Counter((item.path, item.function, item.rule) for item in found if item.rule in LEDGER_RULES)


def _ledger(document: Any) -> Counter[Key]:
    if not isinstance(document, dict) or type(document.get("schema")) is not int or document["schema"] != 1:
        raise ValueError("ledger must be an object with schema 1")
    counts: Counter[Key] = Counter()
    for row in document["entries"]:
        key = (row["path"], row["function"], row["rule"])
        if key in counts or row["rule"] not in LEDGER_RULES:
            raise ValueError(f"invalid ledger row: {row}")
        if type(row["count"]) is not int or row["count"] < 1:
            raise ValueError(f"invalid ledger count: {row}")
        counts[key] = row["count"]
    return counts


def _git(root: Path, *args: str) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(["git", "--no-replace-objects", "-C", str(root), *args], capture_output=True, check=False)


def _base_ledger_rules(root: Path, ref: str) -> frozenset[str]:
    path = "scripts/ci/check_conversation_writes.py"
    blob = _git(root, "show", f"{ref}:{path}")
    if blob.returncode:
        raise ValueError(f"base commit {ref} has a ledger but cannot read {path}")
    error = f"{path} at base commit {ref} must declare LEDGER_RULES once as a literal tuple of strings"
    try:
        tree = ast.parse(blob.stdout, filename=path)
    except SyntaxError as exc:
        raise ValueError(error) from exc
    bindings = [node for node in ast.walk(tree)
                if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store) and node.id == "LEDGER_RULES"]
    for statement in tree.body:
        match statement:
            case ast.Assign(targets=[target], value=value) | ast.AnnAssign(target=target, value=value):
                if bindings == [target] and isinstance(value, ast.Tuple):
                    if all(isinstance(item, ast.Constant) and isinstance(item.value, str) for item in value.elts):
                        return frozenset(ast.literal_eval(value))
    raise ValueError(error)


def load_base_ledger(root: Path, ref: str) -> tuple[Counter[Key], frozenset[str]] | None:
    """The ledger and declared rules at ``ref``, or ``None`` when the base has no ledger."""

    if not FULL_SHA.fullmatch(ref):
        raise ValueError(f"--base-ref must be a full 40-character SHA, got {ref!r}")
    if _git(root, "cat-file", "-e", f"{ref}^{{commit}}").returncode:
        raise ValueError(f"base commit {ref} is not available")
    blob = _git(root, "show", f"{ref}:{BASELINE_RELATIVE_PATH}")
    if blob.returncode:
        return None
    return _ledger(json.loads(blob.stdout.decode("utf-8"))), _base_ledger_rules(root, ref)


def split_gains(base: Counter[Key], ledger: Counter[Key], base_rules: frozenset[str]) -> tuple[list[Key], list[Key]]:
    """Gains of established rules, split into moves covered by losses and rows that grow the ledger."""

    moved: list[Key] = []
    grown: list[Key] = []
    for rule in LEDGER_RULES:
        if rule not in base_rules:
            continue
        keys = sorted(key for key in base.keys() | ledger.keys() if key[2] == rule)
        gains = [key for key in keys if ledger[key] > base[key]]
        covered = sum(ledger[key] for key in keys) <= sum(base[key] for key in keys)
        (moved if covered else grown).extend(gains)
    return moved, grown


def new_reminders(root: Path, ref: str, found: list[Finding]) -> list[Finding]:
    """COPY findings above the count the same file had at ``ref`` for the same detail."""

    rows = [item for item in found if item.rule == "COPY"]
    base: Counter[tuple[str, str]] = Counter()
    for path in {item.path for item in rows}:
        blob = _git(root, "show", f"{ref}:{path}")
        if blob.returncode == 0:
            base.update((item.path, item.detail) for item in scan_source(blob.stdout.decode("utf-8"), path)
                        if item.rule == "COPY")
    fresh = []
    for item in rows:
        if base[item.path, item.detail] > 0:
            base[item.path, item.detail] -= 1
        else:
            fresh.append(item)
    return fresh


def render(counts: Counter[Key]) -> str:
    rows = [{"path": path, "function": function, "rule": rule, "count": count}
            for (path, function, rule), count in sorted(counts.items())]
    body = ",\n".join("    " + json.dumps(row, ensure_ascii=False, separators=(",", ":")) for row in rows)
    return '{\n  "schema": 1,\n  "entries": [\n' + body + ("\n" if rows else "") + "  ]\n}\n"


def _row(key: Key, **fields: Any) -> dict[str, Any]:
    path, function, rule = key
    return {"rule": rule, "path": path, "function": function, **fields}


def check(root: Path, base_ref: str | None) -> dict[str, Any]:
    found = scan(root)
    current = ledger_counts(found)
    allowed = _ledger(json.loads((root / BASELINE_RELATIVE_PATH).read_text(encoding="utf-8")))
    violations: list[dict[str, Any]] = [
        _row((item.path, item.function, item.rule), kind="new", count=1, allowed=0,
             sites=[f"{item.line}: {item.detail}"], fix=f"{ADVICE[item.rule]}; see {DESIGN}")
        for item in found if item.rule in HARD_RULES
    ]
    for key in sorted(current.keys() | allowed.keys()):
        if current[key] > allowed[key]:
            sites = [f"{item.line}: {item.detail}" for item in found if (item.path, item.function, item.rule) == key]
            violations.append(_row(key, kind="new", count=current[key], allowed=allowed[key], sites=sites,
                                   fix=f"{ADVICE[key[2]]}; see {DESIGN}; {EXCEPTION}"))
        elif current[key] < allowed[key]:
            violations.append(_row(key, kind="stale-ledger-row", count=current[key], allowed=allowed[key],
                                   fix="run this check with --write-pruned-baseline --base-ref <full SHA of the PR base>"))
    moved: list[Key] = []
    reminders: list[Finding] = []
    first_listed: list[str] = []
    if base_ref is not None:
        baseline = load_base_ledger(root, base_ref)
        if baseline is not None:
            base, base_rules = baseline
            first_listed = [rule for rule in LEDGER_RULES if rule not in base_rules]
            moved, grown = split_gains(base, allowed, base_rules)
            violations.extend(_row(key, kind="ledger-growth", count=allowed[key], base=base[key],
                                   fix=f"the ledger only shrinks; {ADVICE[key[2]]}; see {DESIGN}; {EXCEPTION}")
                              for key in grown)
        reminders = new_reminders(root, base_ref, found)
    return {
        "status": "FAIL" if violations else "PASS",
        "ledger": {rule: sum(n for key, n in allowed.items() if key[2] == rule) for rule in LEDGER_RULES},
        "firstListed": first_listed,
        "violations": violations,
        "moved": [_row(key, count=allowed[key]) for key in moved],
        "reminders": [{"path": item.path, "line": item.line, "detail": item.detail} for item in reminders],
    }


def write_pruned(root: Path, base_ref: str) -> int:
    """Write the scan as the ledger if no established rule grows."""

    baseline = load_base_ledger(root, base_ref)
    current = ledger_counts(scan(root))
    if baseline is not None:
        base, base_rules = baseline
        _, grown = split_gains(base, current, base_rules)
        if grown:
            print(json.dumps({"status": "FAIL", "grown": [_row(key, count=current[key]) for key in grown]}, indent=2))
            return 1
    (root / BASELINE_RELATIVE_PATH).write_text(render(current), encoding="utf-8")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="conversation write gate")
    parser.add_argument("--root", type=Path, default=ROOT)
    parser.add_argument("--base-ref", help="full 40-character SHA of the PR base")
    parser.add_argument("--write-pruned-baseline", action="store_true")
    args = parser.parse_args(argv)
    if args.write_pruned_baseline and not args.base_ref:
        parser.error("--write-pruned-baseline needs --base-ref")
    failures = control_failures()
    if failures:
        print("\n".join(f"check_conversation_writes: {line}" for line in failures), file=sys.stderr)
        return 3
    root = args.root.resolve()
    try:
        if args.write_pruned_baseline:
            return write_pruned(root, args.base_ref)
        report = check(root, args.base_ref)
    except (OSError, ValueError, KeyError, TypeError, SyntaxError) as error:
        print(json.dumps({"status": "ERROR", "error": str(error)}), file=sys.stderr)
        return 2
    for item in report["moved"]:
        print(f"::notice file={item['path']},title=Conversation write ledger::{item['rule']} rows moved to "
              f"{item['function']}, now {item['count']}; check that this is moved code and not a new use")
    for item in report["reminders"]:
        print(f"::warning file={item['path']},line={item['line']},title=Conversation copy::{item['detail']}; "
              f"{ADVICE['COPY']}; see {DESIGN}")
    print(json.dumps(report, indent=2, ensure_ascii=False) if report["violations"] else json.dumps(
        {"status": "PASS", "ledger": report["ledger"], "firstListed": report["firstListed"],
         "controls": len(CONTROLS), "reminders": len(report["reminders"])}))
    return 1 if report["violations"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
