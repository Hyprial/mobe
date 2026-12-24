"""mobe on the disposable Mac, driven through the app and the command line only."""
import json, os, plistlib, re, secrets, shutil, stat, tempfile, zipfile
from pathlib import Path

import records
from machine import MODEL_PORT, Machine, Stop

APP = Path("/Applications/mobe.app")
LABEL = "com.hyprial.mobe.daemon"
INSIDE = str(APP) + "/Contents/MacOS/"
TEAM = "X477ZWLC8H"
DAEMON = re.compile(r"mobe(\.cli)?\s+daemon\s+run(\s|$)")


class Product(Machine):
    actor = None

    def mobe(self, *args, limit=120, **more):
        """(exit code, JSON answer or {}, all output)."""
        code, out, err = self.run([self.bin / "mobe", *args], limit=limit, **more)
        for text in (out.strip(), *reversed(out.splitlines())):
            try:
                value = json.loads(text)
            except ValueError:
                continue
            if isinstance(value, dict):
                return code, value, out + err
        return code, {}, out + err

    # the app

    def mount_and_copy(self, dmg):
        """Copy the app out of the disk image to /Applications, replacing an app that is there, as Replace in Finder does."""
        mount = self.out / "mnt"
        mount.mkdir(exist_ok=True)
        if self.run(["/usr/bin/hdiutil", "attach", "-readonly", "-nobrowse", "-noautoopen", "-mountpoint", mount, dmg], limit=300)[0]:
            raise Stop("the disk image did not open")
        try:
            apps = list(mount.glob("*.app"))
            if len(apps) != 1:
                raise Stop("expected one app in the disk image")
            if APP.exists():
                shutil.rmtree(APP)
            if self.run(["/usr/bin/ditto", apps[0], APP], limit=300)[0]:
                raise Stop("the app could not be copied to /Applications")
        finally:
            self.run(["/usr/bin/hdiutil", "detach", "-force", mount])
        info = plistlib.loads((APP / "Contents/Info.plist").read_bytes())
        self.fact("app version", info.get("CFBundleShortVersionString"))

    def team(self, path):
        text = self.run(["/usr/bin/codesign", "-dv", path])[2]
        found = re.search(r"^TeamIdentifier=(.*)$", text, re.M)
        return found.group(1) if found else "none"

    def open_app(self):
        """Open the app like a user and wait for its own first start: installation, service, daemon and window server."""
        receipt = self.home / ".config/mobe/install.json"
        if self.run(["/usr/bin/open", APP])[0]:
            raise Stop("open refused the app")

        def ready():
            if not receipt.is_file() or not self.job_pid() or not self.gui_pids():
                return None
            daemon = self.daemon()
            return daemon if daemon.get("version") and daemon.get("phase") != "bootstrap" else None

        daemon = self.wait(ready, 420, 2)
        for log in (self.home / "Library/Logs/com.hyprial.mobe").glob("*.log"):
            shutil.copyfile(log, self.out / ("app-" + log.name))
        self.screenshot("after-open")
        if daemon is None:
            self.note("app not ready: receipt", receipt.is_file(), "job", self.job_pid(), "gui", self.gui_pids(), "daemon", self.daemon())
        return daemon

    def gui_pids(self):
        return self.processes(re.compile(r"mobe\.cli gui(\s|$)"))

    def quit_app(self):
        self.run(["/usr/bin/osascript", "-e", 'tell application id "com.hyprial.mobe" to quit'], limit=30)
        gone = lambda: not self.processes(re.compile(re.escape(INSIDE))) and not self.gui_pids()
        if not self.wait(gone, 30):
            self.run(["/usr/bin/pkill", "-f", INSIDE])
            if not self.wait(gone, 30):
                raise Stop("the app does not close")

    def screenshot(self, name):
        path = self.out / (name + ".png")
        self.run(["/usr/sbin/screencapture", "-x", path], limit=30)
        return path.is_file() and path.stat().st_size > 0

    def windows(self):
        text = self.run(["/usr/bin/osascript", "-e", 'tell application "System Events" to count windows of (first process whose bundle identifier is "com.hyprial.mobe")'], limit=30)[1].strip()
        return int(text) if text.isdigit() else None

    # the daemon

    def processes(self, pattern):
        rows = [r.split(None, 1) for r in self.run(["/bin/ps", "-axww", "-o", "pid=,command="], record=False)[1].splitlines()]
        return sorted(int(r[0]) for r in rows if len(r) == 2 and pattern.search(r[1]))

    def job_pid(self):
        text = self.run(["/bin/launchctl", "print", "gui/%d/%s" % (os.getuid(), LABEL)], record=False)[1]
        found = re.search(r"^\s*pid = (\d+)$", text, re.M)
        return int(found.group(1)) if found else None

    def daemon(self):
        value = self.mobe("daemon", "status", "--json", limit=90)[1].get("daemon")
        return value if isinstance(value, dict) else {}

    def wait_daemon(self, limit=180, old=None, version=None):
        def test():
            now = self.daemon()
            good = now.get("version") and now.get("phase") != "bootstrap" and now.get("pid") != old
            return now if good and version in (None, now.get("version")) else None
        return self.wait(test, limit, 2)

    def supervised(self):
        """Checklist item 14: launchd, the daemon and the process list agree on one daemon. (good, facts)"""
        def look():
            own, service = self.daemon().get("pid"), self.mobe("daemon", "service", "status", "--json")[1]
            seen = {"launchd": self.job_pid(), "daemon": own, "processes": self.processes(DAEMON), "supervision": service.get("supervision")}
            good = own and seen["launchd"] == own and seen["processes"] == [own] and seen["supervision"] == "supervised"
            return seen if good else self.seen.update(last=seen)
        self.seen = {}
        good = self.wait(look, 60, 3)
        return good is not None, good or self.seen.get("last")

    def steady(self, pid, seconds=30):
        """The daemon stays the same process for so long."""
        return self.wait(lambda: self.job_pid() != pid, seconds, 2) is None

    # Agents

    def place_claude(self):
        target = self.bin / "claude"
        if target.exists():
            return
        with zipfile.ZipFile(self.claude_wheel()) as z, z.open("claude_agent_sdk/_bundled/claude") as source, open(target, "wb") as out:
            shutil.copyfileobj(source, out)
        target.chmod(0o755)
        self.fact("claude", self.run([target, "--version"])[1].strip())

    def create_agent(self, name):
        """An Agent that talks to the stand-in model; the key is a dummy."""
        steps = [(("agent", "create", "--name", name, "--json"), None)]
        for service, field, value, grant in (("claude", "ANTHROPIC_API_KEY", "dummy-token-for-the-mac-gate", "key"), ("model", "ANTHROPIC_BASE_URL", "http://127.0.0.1:%d" % MODEL_PORT, "url")):
            steps.append((("agent", "secret", "set", "--agent", name, "--service", service, "--field", field, "--no-validate", "--json"), value + "\n"))
            steps.append((("agent", "secret", "grant", name, "--grant-id", grant, "--source", "agent-private", "--entry-id", service, "--field-name", field,
                           "--environment-name", field, "--revision", "1", "--json"), None))
        for args, stdin in steps:
            code, _, text = self.mobe(*args, stdin=stdin)
            if code:
                raise Stop("%s: exit %s %s" % (" ".join(args[:3]), code, text[-400:]))

    def start_agent(self, name, limit=180):
        code, _, text = self.mobe("agent", "start", "claude", "--name", name, "--headless", "--json", limit=limit)
        ready = code == 0 and self.wait(lambda: self.agents().get(name, {}).get("state") == "idle", 60)
        return bool(ready), "exit %s %s" % (code, text.strip()[-600:])

    def agents(self):
        rows = self.mobe("agent", "list", "--json", limit=90)[1].get("agents") or []
        return {r.get("actor"): {"uri": r.get("uri"), "session": r.get("sessionId"), "state": (r.get("runState") or {}).get("state"), "status": r.get("status")} for r in rows}

    def wait_idle(self, names, limit=180):
        """The Agents that are not idle at the end; empty is good."""
        last = {}

        def test():
            last.clear()
            last.update(self.agents())
            return all(last.get(n, {}).get("state") == "idle" for n in names)
        self.wait(test, limit, 3)
        return {n: last.get(n) for n in names if last.get(n, {}).get("state") != "idle"}

    def identities(self, names):
        now = self.agents()
        return {n: (now.get(n, {}).get("uri"), now.get(n, {}).get("session")) for n in names}

    def ready_lines(self, name):
        """(session id, resume or fresh-mint) of each worker start, from the Agent's own log, oldest first."""
        rows = []
        folder = self.home / ".mobe/state/logs/workers"
        for path in list(folder.glob("claude-%s.jsonl" % name)) + list(folder.glob("claude-%s.*.jsonl" % name)):
            for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
                if '"worker.ready"' in line:
                    try:
                        row = json.loads(line)
                    except ValueError:
                        continue
                    rows.append((str(row.get("ts")), row.get("sessionId"), row.get("session_decision")))
        return [r[1:] for r in sorted(rows)]

    # messages

    def conversations(self):
        rows, cursor = [], None
        while True:
            code, page, text = self.mobe("message", "conversation", "list", "--limit", "200", "--json", *(("--cursor", cursor) if cursor else ()))
            if code or "conversations" not in page:
                raise records.Unreadable("conversation list: exit %s %s" % (code, text[-300:]))
            self.actor = page.get("participant")
            rows += page["conversations"]
            cursor = page.get("nextCursor")
            if not cursor:
                return [r["conversationId"] for r in rows]

    def entries(self, conversation):
        """All entries of a conversation, oldest first, through every page."""
        found, cursor = [], None
        while True:
            more = ("--mode", "older", "--cursor", cursor) if cursor else ("--mode", "tail")
            code, page, text = self.mobe("message", "history", "--conversation", conversation, "--limit", "200", "--json", *more)
            if code or "entries" not in page:
                raise records.Unreadable("history: exit %s %s" % (code, text[-300:]))
            if page.get("recordAvailable") is False or page.get("pageCompleteness") not in (None, "complete"):
                raise records.Unreadable("history is not complete: %s" % page.get("pageCompleteness"))
            found = page["entries"] + found
            cursor = page.get("nextOlderCursor")
            if not cursor:
                return found

    def snapshot(self, label, limit=120):
        """Every message the user can see, read twice with the same result."""
        def read():
            try:
                return {c: [records.entry_record(e) for e in self.entries(c)] for c in self.conversations()}
            except records.Unreadable as error:
                self.unreadable = str(error)
                return None
        self.unreadable, last = "", [None]

        def test():
            now, before = read(), last[0]
            last[0] = now
            return now if now is not None and now == before else None
        value = self.wait(test, limit, 2)
        if value is None:
            raise Stop("history could not be read twice with the same result: %s" % self.unreadable)
        (self.out / ("history-%s.json" % label)).write_text(json.dumps(value, indent=1), encoding="utf-8")
        self.note("history", label, {c: len(rows) for c, rows in value.items()})
        return value

    def turns(self, names, number, limit=180):
        """One question to each Agent, sent as the user; answered means that a message from the Agent with the right text is in the history.
        Returns ({agent: conversation}, problems)."""
        if self.actor is None:
            self.conversations()
        known, marks, problems, done = self.agents(), {}, [], {}
        for name in names:
            marks[name] = mark = "TURN-%s-%d-%s" % (name, number, secrets.token_hex(3))
            code, answer, text = self.mobe("message", "send", "--from", self.actor, "--to", known[name]["uri"], "--summary", "question", "--json", "Question %s\nline two, 第二行 %s" % (mark, "x" * number))
            if code:
                problems.append("%s: send exit %s %s" % (name, code, text[-300:]))

        def answered():
            try:
                everything = {c: self.entries(c) for c in self.conversations()}
            except records.Unreadable:
                return False
            for name, mark in marks.items():
                want = "Answer to %s." % mark
                for conversation, rows in everything.items():
                    if any(str(r.get("message", "")).startswith(want) and r.get("from") != self.actor for r in rows):
                        done[name] = conversation
            return len(done) == len(marks)
        self.wait(answered, limit, 2)
        problems += ["%s: no answer to %s in %d s" % (n, m, limit) for n, m in marks.items() if n not in done]
        self.marks = marks
        return done, problems

    # the installed Python

    def runtime_python(self):
        found = list((self.home / ".local/share/uv/python/mobe-runtime").glob("*/bin/python3.12"))
        if len(found) != 1:
            raise Stop("expected one installed Python of the app, found %d" % len(found))
        return found[0]

    def replace_python(self, source, target, sign):
        """Swap the file in one step; processes that already run keep the file they opened."""
        with tempfile.TemporaryDirectory(prefix=".gate.", dir=str(target.parents[2])) as raw:
            fresh = Path(raw) / target.name
            shutil.copy2(source, fresh)
            if sign:
                fresh.chmod(fresh.stat().st_mode | stat.S_IWUSR)
                if self.run(["/usr/bin/codesign", "--force", "--identifier", "python3.12", "--sign", "-", fresh])[0]:
                    raise Stop("the installed Python could not be signed for the preparation")
            os.replace(fresh, target)

    def collect(self):
        state = self.home / ".mobe/state"
        for path in [state / n for n in ("daemon-service.stderr.log", "autoupdate-last.json", "logs/daemon.jsonl")] + list((state / "logs/workers").glob("*.jsonl")):
            if path.is_file():
                (self.out / ("log-" + path.name)).write_bytes(path.read_bytes()[-400000:])
        plist = self.home / "Library/LaunchAgents" / (LABEL + ".plist")
        if plist.is_file():
            shutil.copyfile(plist, self.out / plist.name)
        self.screenshot("end")
