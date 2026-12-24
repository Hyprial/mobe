#!/usr/bin/env python3
# A conversation has one record that its members read and write. Sending means writing the message into the local
# record; the sender does not choose a device and keeps no copy per recipient. Owner, 2026-12-24:
# 「发送信息的本质是在自己本地的crdt文件中写下消息，具体是被哪个设备先读取、更新，并不需要发送方去处理」.
# The storage form of the record is decided in the design, not here.
#
# Rules, all by AST over src/mobe. COPY only reminds, the others have a ledger.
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
# - PURPOSE: a dm-seal purpose other than the two that carry conversations (CONVERSATION_PURPOSES) is an error unless
#   PURPOSES registers that purpose, file and function. Seen are: the name of a registered purpose as a string, the names
#   that stand for it (PURPOSE_NAMES: its constant and the methods that wrap the seal), and in a file that uses the
#   channel every value given as `purpose`, also a computed one, and the purpose passed to _seal and _open, and
#   to params in the old modules. The old modules hand their two purposes on as a variable, so only a literal counts
#   there. It has no ledger: a new purpose needs a row in PURPOSES, which a reader sees in the diff of this file.
# - COPY (reminder): a table with a message text column, or a class named like a delivery queue, that is new against
#   the base. Adapters and workflows have good reasons for both, so it never fails the run.
#
# The old modules are everything in OLD_PACKAGE except KEPT_MODULES, plus OLD_MODULES. The lists came from the author of
# the conversation log design. The old path keeps running until the switch, so the ledger shrinks and need not be empty.
#
# Ledger rows are path, function, rule and count (function is * for CHANNEL); stale rows fail. Against the PR base a
# rule's total never grows. A row may grow only when other rows of the rule lost as much, so that moving code passes;
# each gain is printed.
# Known gaps: removing one use and adding another elsewhere looks like a move; an entry fetched by a computed name, a
# path built by a helper, and a `**` argument that is not a dict literal of the same function are not seen (a
# UserDeliveryRequest built from such an argument counts). A purpose that is chosen in a file without any use of the
# channel, and handed on from there as a variable, is not seen either. Each run first checks its own controls.
# Exit codes: 0 pass, 1 violation, 2 bad input, 3 control failure.
"""Keep new code off the old one-by-one message delivery.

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
DESIGN = "docs/design/group-equal-replicas-2026-12-21.md"
FULL_SHA = re.compile(r"[0-9a-f]{40}")

CONVERSATIONS = "src/mobe/core/domain/messaging/conversations"
MESSAGING = "src/mobe/core/app/application/messaging"
OLD_PACKAGE = f"{MESSAGING}/direct_users"
KEPT_MODULES = frozenset({f"{OLD_PACKAGE}/{name}.py" for name in ("__init__", "owner", "owner_channel")})
CHANNEL_HOME = f"{MESSAGING}/inbox_surface/groups/remote"
OLD_MODULES = frozenset({f"{CHANNEL_HOME}/{name}.py" for name in ("exchange", "authority")})

WRITERS = frozenset({"update_blocks", "append_blocks"})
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
CONVERSATION_PURPOSES = frozenset({"body", "receipt"})
PURPOSE_NAMES = {"DEVICE_MOVE": "device-move", "seal_move_key": "device-move", "open_move_key": "device-move"}
PURPOSES = {
    "device-move": frozenset({
        ("src/mobe/core/edge/services/forwarding/membership/wire.py", "<module>"),
        ("src/mobe/core/edge/services/tailnet/sidecar/keys.py", "DeviceKeys.seal_move_key"),
        ("src/mobe/core/edge/services/tailnet/sidecar/keys.py", "DeviceKeys.open_move_key"),
        ("src/mobe/core/edge/adapters/teleport/devices.py", "DeviceMoves._seal_new_key"),
        ("src/mobe/core/edge/adapters/teleport/devices.py", "DeviceMoves._open_key"),
    }),
}
COMPUTED = "<computed>"
DEVICE_FIELD = "reply_device"
USER_REQUEST = "UserDeliveryRequest"
NOTICES = ("quota-watchdog", "inbox-watchdog", "daemon-", "_ORGFS_NOTICE_NAMESPACE")
QUEUE_CLASS = re.compile(r"(Outbox|Mailbox|Courier|PerDevice|PerRecipient)")
TABLE = re.compile(r"CREATE TABLE(?: IF NOT EXISTS)?\s+(\w+)\s*\((.*)", re.IGNORECASE | re.DOTALL)
TEXT_COLUMN = re.compile(r"(?:^|,)\s*(body|message|message_text|text|content)\s+(?:TEXT|BLOB)\b", re.IGNORECASE)

EXCEPTION = "if an exception is needed, explain it in an issue first; do not add a ledger row"
LEDGER_RULES = ("BODY", "SEND", "ENTRY", "CHANNEL")
ADVICE = {
    "BODY": "write conversation content only through mobe.core.domain.messaging.conversations "
            "(GroupLog.append, ConversationRecorder); do not write its files or keep a second copy",
    "SEND": "write the message into the local conversation record and let replication carry it; "
            "do not choose a device, seal per device or call the old delivery",
    "ENTRY": "the old per-device delivery gets no new entry; add the behaviour to the conversation module, "
             "or keep a repair private to the old module",
    "CHANNEL": "the device channel carries conversation records between devices and is used from "
               f"{CHANNEL_HOME}; to replicate records, add it there; to send a message, write it into the local "
               "record; looking up devices with routes_for is free",
    "COPY": "if this holds conversation text, keep it in the conversation record instead of a queue or a table",
}

PURPOSE_ADVICE = ("a dm-seal purpose is registered by its exact name, file and function in PURPOSES of this check; "
                  "a message goes into the local conversation record and needs no purpose of its own")

Key = tuple[str, str, str]


@dataclass(frozen=True, order=True)
class Finding:
    path: str
    line: int
    rule: str
    function: str
    detail: str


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


class _Scanner(ast.NodeVisitor):
    def __init__(self, path: str, tree: ast.AST) -> None:
        self.path = path
        self.found: list[Finding] = []
        self.scopes: list[tuple[str, bool]] = []
        self.old = _is_old(path)
        self.owner = path.startswith(CONVERSATIONS + "/")
        self.channel_home = path.startswith(CHANNEL_HOME + "/")
        self.dicts: list[dict[str, ast.Dict]] = [{}]
        self.imported: set[str] = set()
        self.from_peer: set[str] = set()
        self.peers = {"peer"}
        self.uses_channel = any(
            _last_name(node) in CHANNEL_NAMES or (isinstance(node, ast.Constant) and node.value in CHANNEL_METHODS)
            for node in ast.walk(tree)
        )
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

    def _purpose(self, node: ast.AST, purpose: str) -> None:
        function = ".".join(name for name, _is_class in self.scopes) or "<module>"
        if not any((item.rule, item.function, item.detail) == ("PURPOSE", function, purpose) for item in self.found):
            self._hit(node, "PURPOSE", purpose)

    def _purpose_value(self, value: ast.expr, computed: bool = True) -> None:
        if isinstance(value, ast.Constant):
            if value.value not in CONVERSATION_PURPOSES:
                self._purpose(value, str(value.value))
        elif computed and not self.old:
            self._purpose(value, COMPUTED)

    def _use(self, node: ast.AST, name: str, from_peer: bool = False) -> None:
        if name in PURPOSE_NAMES:
            self._purpose(node, PURPOSE_NAMES[name])
        if name in (OLD_NAMES | PEER_NAMES if from_peer else OLD_NAMES) and not self.old:
            self._hit(node, "SEND", f"uses {name}")
        if name in CHANNEL_NAMES:
            self._channel(node, name)
        if name in WRITERS and not self.owner:
            self._hit(node, "BODY", f"uses {name}")

    def _channel(self, node: ast.AST, name: str) -> None:
        if not self.channel_home and not any(item.rule == "CHANNEL" for item in self.found):
            self.found.append(Finding(self.path, getattr(node, "lineno", 0), "CHANNEL", "*", f"uses {name}"))

    def _scope(self, node: Any, is_class: bool) -> None:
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

    def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
        module = _imported_module(self.path, node)
        for alias in node.names:
            if not self.old and OLD_IMPORTS & {module, f"{module}/{alias.name}"}:
                self._hit(node, "SEND", f"imports {alias.name} from the old delivery")
            elif alias.name == "*" and not self.old and _is_old(f"{module}.py"):
                self._hit(node, "SEND", "star import from the old delivery")
            if alias.name == "*" and not self.owner and f"{module}/".startswith(CONVERSATIONS + "/"):
                self._hit(node, "BODY", "star import from the conversation module")
            if alias.asname not in (None, alias.name):
                self._use(node, alias.name, module == PEER)

    def visit_Name(self, node: ast.Name) -> None:
        if isinstance(node.ctx, ast.Load) and node.id in self.imported:
            self._use(node, node.id, node.id in self.from_peer)

    def visit_Attribute(self, node: ast.Attribute) -> None:
        if isinstance(node.ctx, ast.Load):
            self._use(node, node.attr, _last_name(node.value) in self.peers)
        self.generic_visit(node)

    def visit_Dict(self, node: ast.Dict) -> None:
        if self.uses_channel:
            for key, value in zip(node.keys, node.values, strict=True):
                if isinstance(key, ast.Constant) and key.value == "purpose":
                    self._purpose_value(value)
        self.generic_visit(node)

    def visit_Assign(self, node: ast.Assign) -> None:
        if self.uses_channel and any(
            isinstance(target, ast.Subscript) and isinstance(target.slice, ast.Constant) and target.slice.value == "purpose"
            for target in node.targets
        ):
            self._purpose_value(node.value)
        self.generic_visit(node)

    def visit_Constant(self, node: ast.Constant) -> None:
        if not isinstance(node.value, str):
            return
        if node.value in PURPOSES:
            self._purpose(node, node.value)
        if node.value in CHANNEL_METHODS:
            self._channel(node, node.value)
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
            self._use(node, str(node.args[1].value), _last_name(node.args[0]) in self.peers)
        if name in ("_seal", "_open") and len(node.args) > 1:
            self._purpose_value(node.args[1], computed=False)
        if name == "params" and self.old and node.args:
            self._purpose_value(node.args[0], computed=False)
        if self.uses_channel:
            for keyword in node.keywords:
                if keyword.arg == "purpose":
                    self._purpose_value(keyword.value)
        if name in TEXT_WRITERS and not self.owner and any(map(_is_conversation_path, _file_argument(node))):
            self._hit(node, "BODY", f"{name} to a conversation path")
        if not self.old:
            keywords = self._keywords(node)
            for key, value in keywords:
                if key == DEVICE_FIELD and not (isinstance(value, ast.Constant) and value.value is None):
                    self._hit(node, "SEND", f"sets {DEVICE_FIELD}")
            if name == USER_REQUEST and not any(key == "conversation_id" and _is_notice(value) for key, value in keywords):
                self._hit(node, "SEND", f"builds a {USER_REQUEST} that is not a known reminder")
        self.generic_visit(node)


def scan_source(source: str, relative: str) -> list[Finding]:
    tree = ast.parse(source, filename=relative)
    scanner = _Scanner(relative, tree)
    scanner.visit(tree)
    return scanner.found


def scan(root: Path) -> list[Finding]:
    files = sorted((root / SCAN_ROOT).rglob("*.py"))
    if not files:
        raise ValueError(f"{SCAN_ROOT} holds no Python files")
    found: list[Finding] = []
    for path in files:
        found.extend(scan_source(path.read_text(encoding="utf-8"), path.relative_to(root).as_posix()))
    return sorted(found)


OUTSIDE = f"{MESSAGING}/control.py"
OLD_FILE = f"{OLD_PACKAGE}/control.py"
REMOTE_FILE = f"{CHANNEL_HOME}/control.py"
OWNER_FILE = f"{CONVERSATIONS}/control.py"
CONTROLS: dict[str, tuple[str, str, list[str]]] = {
    "choose a device": (OUTSIDE, "from .direct_users.peer import recipient_pin\ndef f(a):\n    recipient_pin(a, 'u')\n", ["SEND"]),
    "choose a device under another name": (OUTSIDE, "from .direct_users.peer import recipient_pin as pick\n", ["SEND"]),
    "choose a device through the module": (OUTSIDE, "def f(a):\n    return peer.recipient_pin(a)\n", ["SEND"]),
    "reach the channel": (OUTSIDE, "def f(self, m):\n    self._direct_messages.deliver(m)\n", ["SEND"]),
    "reach the channel by getattr": (OUTSIDE, "def f(a):\n    return getattr(a, '_direct_messages', None)\n", ["SEND"]),
    "seal for one device": (OUTSIDE, "def f(keys, p):\n    return keys.dm_seal(p) or keys.dm_open(p)\n", ["CHANNEL"]),
    "seal by method name": (OUTSIDE, "def f(rpc, p):\n    return rpc.request('dm-seal', p)\n", ["CHANNEL"]),
    "seal for a new purpose": (
        OUTSIDE, "def f(keys, p):\n    return keys.dm_seal({**p, 'purpose': 'device-copy'})\n", ["CHANNEL", "PURPOSE"]),
    "seal for a purpose set later": (
        OUTSIDE, "def f(keys, p):\n    p['purpose'] = 'device-copy'\n    return keys.dm_seal(p)\n", ["CHANNEL", "PURPOSE"]),
    "seal for a computed purpose": (
        OUTSIDE, "def f(keys, p, x):\n    return keys.dm_seal({**p, 'purpose': x}), keys.dm_open(dict(p, purpose=x + 'y'))\n",
        ["CHANNEL", "PURPOSE"]),
    "a new purpose in the old code": (
        OLD_FILE, "class _A:\n    def _f(self, r, x):\n        return self._seal(r, 'device-copy', x, b'')\n", ["PURPOSE"]),
    "a new purpose for the parameters of the old route": (
        OLD_FILE, "def _f(route):\n    return route.params('device-copy'), route.params('body')\n", ["PURPOSE"]),
    "the purposes of a conversation": (
        OLD_FILE, "class _A:\n    def _f(self, r, purpose):\n        self.keys.dm_seal({'purpose': purpose})\n"
        "        return self._seal(r, 'body', 1, b''), self._open(r, 'receipt', 2)\n", ["CHANNEL"]),
    "use the wrapped seal": (
        OUTSIDE, "def f(keys, p):\n    return keys.seal_move_key(p)\ndef g(keys):\n    return getattr(keys, 'open_move_key')\n",
        ["PURPOSE", "PURPOSE"]),
    "name a registered purpose": (OUTSIDE, "KIND = 'device-move'\n", ["PURPOSE"]),
    "import the name of a purpose": (
        OUTSIDE, "from .wire import DEVICE_MOVE\nfrom .wire import DEVICE_MOVE as kind\ndef f():\n    return DEVICE_MOVE\n",
        ["PURPOSE", "PURPOSE"]),
    "a purpose of something else": (
        OUTSIDE, "def f(sign, x):\n    return sign({'purpose': 'history-offer'}), sign(purpose=x)\n", []),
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
        OUTSIDE, "from mobe.core.domain.messaging.conversations import *\nfrom .direct_users.peer import *\n"
        "from mobe.kernel import *\n", ["BODY", "SEND"]),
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
        rules = sorted(finding.rule for finding in scan_source(source, path))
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


def load_base_ledger(root: Path, ref: str) -> Counter[Key] | None:
    """The ledger at ``ref``; ``None`` when the base predates this check."""

    if not FULL_SHA.fullmatch(ref):
        raise ValueError(f"--base-ref must be a full 40-character SHA, got {ref!r}")
    if _git(root, "cat-file", "-e", f"{ref}^{{commit}}").returncode:
        raise ValueError(f"base commit {ref} is not available")
    blob = _git(root, "show", f"{ref}:{BASELINE_RELATIVE_PATH}")
    return None if blob.returncode else _ledger(json.loads(blob.stdout.decode("utf-8")))


def split_gains(base: Counter[Key], ledger: Counter[Key]) -> tuple[list[Key], list[Key]]:
    """Rows above their base count: those that losses of the same rule cover (moved), and the rest (grown)."""

    moved: list[Key] = []
    grown: list[Key] = []
    for rule in LEDGER_RULES:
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
    violations: list[dict[str, Any]] = []
    for key in sorted(current.keys() | allowed.keys()):
        if current[key] > allowed[key]:
            sites = [f"{item.line}: {item.detail}" for item in found if (item.path, item.function, item.rule) == key]
            violations.append(_row(key, kind="new", count=current[key], allowed=allowed[key], sites=sites,
                                   fix=f"{ADVICE[key[2]]}; see {DESIGN}; {EXCEPTION}"))
        elif current[key] < allowed[key]:
            violations.append(_row(key, kind="stale-ledger-row", count=current[key], allowed=allowed[key],
                                   fix="run this check with --write-pruned-baseline --base-ref <full SHA of the PR base>"))
    for item in found:
        if item.rule == "PURPOSE" and (item.path, item.function) not in PURPOSES.get(item.detail, ()):
            violations.append({"rule": item.rule, "path": item.path, "function": item.function, "kind": "unregistered-purpose",
                               "purpose": item.detail, "sites": [f"{item.line}: dm-seal purpose {item.detail}"],
                               "fix": f"{PURPOSE_ADVICE}; explain a new one in an issue first"})
    moved: list[Key] = []
    reminders: list[Finding] = []
    if base_ref is not None:
        base = load_base_ledger(root, base_ref)
        if base is not None:
            moved, grown = split_gains(base, allowed)
            violations.extend(_row(key, kind="ledger-growth", count=allowed[key], base=base[key],
                                   fix=f"the ledger only shrinks; {ADVICE[key[2]]}; see {DESIGN}; {EXCEPTION}")
                              for key in grown)
        reminders = new_reminders(root, base_ref, found)
    return {
        "status": "FAIL" if violations else "PASS",
        "ledger": {rule: sum(n for key, n in allowed.items() if key[2] == rule) for rule in LEDGER_RULES},
        "violations": violations,
        "moved": [_row(key, count=allowed[key]) for key in moved],
        "reminders": [{"path": item.path, "line": item.line, "detail": item.detail} for item in reminders],
    }


def write_pruned(root: Path, base_ref: str) -> int:
    """Write the scan as the ledger; refuse when a rule's total exceeds the base ledger."""

    base = load_base_ledger(root, base_ref)
    current = ledger_counts(scan(root))
    grown = [] if base is None else split_gains(base, current)[1]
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
        {"status": "PASS", "ledger": report["ledger"], "controls": len(CONTROLS), "reminders": len(report["reminders"])}))
    return 1 if report["violations"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
