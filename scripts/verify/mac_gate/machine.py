"""The disposable Mac: guard, commands, verdicts, inputs and the loopback stand-ins. Standard library only; never imports mobe."""
import hashlib, json, os, platform, re, shutil, subprocess, sys, threading, time, urllib.parse
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent
SYSTEM_PATH = "/usr/bin:/bin:/usr/sbin:/sbin"
MODEL_PORT, SITE_PORT, INDEX_PORT = 18912, 18913, 18911
VALUES = ("PASS", "FAIL", "BLOCKED", "VOID")
SDK_VERSION = "0.2.178"


class Stop(Exception):
    """The case cannot go on. The checks that were not reached become BLOCKED."""


class TimeUp(BaseException):
    """Raised by the alarm; not an Exception, so no broad handler can swallow it."""


def machine_allowed(env, user, hypervisor):
    hosted = env.get("GITHUB_ACTIONS") == "true" and env.get("RUNNER_ENVIRONMENT") == "github-hosted"
    return hosted or (user == "admin" and hypervisor == "1")


def signing_verdict(ok, enforced):
    """A statement about library signatures. Success proves nothing on a Mac that does not enforce them."""
    return "FAIL" if not ok else "PASS" if enforced else "VOID"


def sha256(path):
    digest = hashlib.sha256()
    with open(path, "rb") as stream:
        for part in iter(lambda: stream.read(1 << 20), b""):
            digest.update(part)
    return digest.hexdigest()


class Machine:
    def __init__(self, case, planned, request, out):
        self.case, self.planned, self.request, self.out = case, planned, request, out
        self.home, self.began, self.servers = Path.home(), time.time(), []
        self.bin = self.home / ".local/bin"
        self.kit = Path(request["kit"]) if request.get("kit") else None
        self.data = {"case": case, "facts": {}, "checks": {}, "notes": [], "commands": []}
        self.env = {k: os.environ[k] for k in ("HOME", "USER", "LOGNAME", "TMPDIR", "SHELL") if k in os.environ}
        self.env.update(LANG="en_US.UTF-8", NO_COLOR="1", PATH="%s:%s" % (self.bin, SYSTEM_PATH))
        self.product_env = {
            "MOBE_OWNER": "e2e", "MOBE_USER_ID": "ou_162e362c5b5be5e7898a96804905d786", "MOBE_NODE_ID": "e2e-mac-gate",
            "MOBE_NETWORK_ISOLATED": "1", "MOBE_PEER_DISCOVERY": "0", "MOBE_USAGE_DISABLE": "1",
            "MOBE_SENDER_AUTH_MODE": "observe", "DISABLE_AUTOUPDATER": "1",
            "MOBE_DL_BASE": "http://127.0.0.1:%d" % SITE_PORT, "NO_PROXY": "127.0.0.1,localhost",
        }
        self.proxy_env = {}
        self.enforced, self.quick, self.state = False, False, None
        self.inputs, self.python = out / "inputs", sys.executable

    def save(self):
        self.data["seconds"] = round(time.time() - self.began, 1)
        path = self.out / "results.json"
        path.with_suffix(".tmp").write_text(json.dumps(self.data, indent=1, default=str, ensure_ascii=False), encoding="utf-8")
        os.replace(path.with_suffix(".tmp"), path)

    def note(self, *words):
        line = "+%6.1fs " % (time.time() - self.began) + " ".join(str(w) for w in words)
        print(line, flush=True)
        self.data["notes"].append(line[:1500])
        self.save()

    def fact(self, name, value):
        self.data["facts"][name] = value
        self.note("FACT", name, "=", value)

    def check(self, name, value, why):
        if value is True or value is False:
            value = "PASS" if value else "FAIL"
        if name not in self.planned or value not in VALUES:
            raise ValueError("unplanned check %s=%s" % (name, value))
        self.data["checks"][name] = {"value": value, "why": str(why)[:1500], "idleCpu": self.idle_cpu()}
        self.note("CHECK", value, name, "-", why)
        return value

    def signing(self, name, ok, why):
        return self.check(name, signing_verdict(ok, self.enforced), "%s%s" % (why, "" if self.enforced or not ok else " (library validation is not enforced on this Mac, so this proves nothing)"))

    def idle_cpu(self):
        text = self.run(["/usr/bin/top", "-l", "2", "-n", "0", "-s", "1"], limit=20, record=False)[1]
        found = re.findall(r"([\d.]+)% idle", text)
        return float(found[-1]) if found else None

    def run(self, argv, *, extra=None, limit=120, record=True, stdin=None, drop=()):
        """(exit code, stdout, stderr); the whole output goes to commands.txt."""
        env = {k: v for k, v in {**self.env, **self.product_env, **self.proxy_env, **(extra or {})}.items() if k not in drop}
        begun = time.time()
        try:
            done = subprocess.run([str(a) for a in argv], env=env, input=stdin, stdin=None if stdin is not None else subprocess.DEVNULL,
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, errors="replace", timeout=limit)
            code, out, err = done.returncode, done.stdout, done.stderr
        except subprocess.TimeoutExpired as late:
            code, out, err = 124, (late.stdout or b"").decode(errors="replace") if isinstance(late.stdout, bytes) else str(late.stdout or ""), "timed out after %ss" % limit
        except OSError as error:
            code, out, err = 127, "", repr(error)
        if record:
            with open(self.out / "commands.txt", "a", encoding="utf-8") as log:
                log.write("$ %s   [exit %s, %.1f s]\n%s%s\n" % (" ".join(str(a) for a in argv), code, time.time() - begun, out[-20000:], err[-8000:]))
        return code, out, err

    def wait(self, test, limit, pause=1.0):
        """The first true value of test(), or None after limit seconds."""
        end = time.time() + limit
        while True:
            value = test()
            if value:
                return value
            if time.time() >= end:
                return None
            time.sleep(pause)

    def describe(self):
        self.fact("macOS", self.run(["/usr/bin/sw_vers", "-productVersion"])[1].strip() + " " + platform.machine())
        self.fact("csrutil", self.run(["/usr/bin/csrutil", "status"])[1].strip())
        self.fact("probe", self.library_probe())
        self.enforced = "status: enabled" in self.data["facts"]["csrutil"] and "loaded" not in self.data["facts"]["probe"]
        self.fact("library validation enforced", self.enforced)
        self.fact("idle CPU at start", self.idle_cpu())
        if self.run(["/bin/launchctl", "print", "gui/%d" % os.getuid()], record=False)[0]:
            raise Stop("no login session with launchd")

    def library_probe(self):
        """A program signed with the hardened runtime only, like our Python, loads a library with another signature."""
        if not self.developer_tools():
            return "not possible here (no compiler); csrutil alone decides"
        work = self.out / "probe"
        work.mkdir()
        (work / "l.c").write_text("int f(void){return 7;}\n")
        (work / "m.c").write_text('#include <dlfcn.h>\n#include <stdio.h>\nint main(int c,char**v){puts(dlopen(v[1],2)?"loaded":"refused");return 0;}\n')
        for argv in (["clang", "-dynamiclib", work / "l.c", "-o", work / "l.dylib"], ["clang", work / "m.c", "-o", work / "m"],
                     ["codesign", "-f", "-s", "-", work / "l.dylib"], ["codesign", "-f", "-s", "-", "-o", "runtime", work / "m"]):
            if self.run(argv)[0]:
                return "not possible here (no compiler); csrutil alone decides"
        return self.run([work / "m", work / "l.dylib"])[1].strip() or "no answer"

    def developer_tools(self):
        """Asked first, because the stubs in /usr/bin open an installation window when the tools are missing."""
        return self.run(["/usr/bin/xcode-select", "-p"])[0] == 0

    def input(self, name):
        """A file of the run request, from its path or its URL, with its SHA-256 checked."""
        spec = self.request.get(name) or {}
        digest = spec.get("sha256", "")
        if not re.fullmatch(r"[0-9a-f]{64}", digest) or not (spec.get("path") or spec.get("url")):
            raise Stop("the run request has no usable %s" % name)
        source = spec.get("path") or urllib.parse.unquote(urllib.parse.urlsplit(spec["url"]).path)
        target = self.inputs / name / (spec.get("name") or Path(source).name)
        target.parent.mkdir(parents=True, exist_ok=True)
        if spec.get("path"):
            shutil.copyfile(spec["path"], target)
        else:
            self.fetch(spec["url"], target)
        actual = sha256(target)
        self.fact("input " + name, {"file": target.name, "sha256": actual, "bytes": target.stat().st_size})
        if actual != digest:
            raise Stop("%s has another SHA-256 than the run request" % name)
        return target

    def fetch(self, url, target):
        if not url.startswith("https://"):
            raise Stop("only https downloads: " + url)
        code, _, err = self.run(["/usr/bin/curl", "-q", "-fsSL", "--proto", "=https", "--proto-redir", "=https", "--retry", "3", "--max-time", "400", "-o", target, url], limit=900)
        if code:
            raise Stop("download failed: %s" % err[-300:])

    def session_env(self, names, on=True):
        """The same variables for everything launchd starts in this login session, the app included."""
        for name, value in names.items():
            if self.run(["/bin/launchctl", *(("setenv", name, value) if on else ("unsetenv", name))], record=False)[0]:
                raise Stop("launchctl could not change " + name)

    def start_model(self):
        """The stand-in model, laid out like the kit, because checks/restart-asks.sh expects that layout."""
        base = self.out / "kit"
        for folder in ("scripts", "run", "python/bin"):
            (base / folder).mkdir(parents=True, exist_ok=True)
        shutil.copyfile(HERE / "model.py", base / "scripts/model.py")
        python = base / "python/bin/python3.12"
        python.write_text('#!/bin/sh\nexec "%s" "$@"\n' % sys.executable)
        python.chmod(0o755)
        values = {**self.product_env, **self.proxy_env, "PATH": self.env["PATH"]}
        (base / "scripts/env.sh").write_text("".join("export %s='%s'\n" % pair for pair in values.items()))
        with open(self.out / "model.err", "ab") as err:
            child = subprocess.Popen([sys.executable, "-I", "-B", str(base / "scripts/model.py"), str(MODEL_PORT), str(self.out / "model.log")],
                                     stdin=subprocess.DEVNULL, stdout=err, stderr=err, start_new_session=True)
        (base / "run/model.pid").write_text(str(child.pid))
        if not self.wait(lambda: self.run(["/usr/bin/nc", "-z", "127.0.0.1", MODEL_PORT], record=False)[0] == 0, 20):
            raise Stop("the stand-in model did not start")
        return base

    def model_rows(self):
        path = self.out / "model.log"
        rows = path.read_text(encoding="utf-8").splitlines() if path.exists() else []
        return [json.loads(r) for r in rows if r.startswith("{") and r.endswith("}")]

    def serve_wheel(self, wheel):
        """A download site on loopback with one build on the stable track; a second call replaces the build. site.log shows what was really fetched."""
        folder = self.inputs / "site/wheel/stable"
        shutil.rmtree(folder, ignore_errors=True)
        folder.mkdir(parents=True)
        shutil.copyfile(wheel, folder / wheel.name)
        (folder / "SHA256SUMS").write_text("%s  %s\n" % (sha256(wheel), wheel.name))
        if self.servers:
            return
        log = self.out / "site.log"

        class Site(SimpleHTTPRequestHandler):
            def log_message(self, text, *args):
                with open(log, "a", encoding="utf-8") as out:
                    out.write(urllib.parse.unquote(text % args) + "\n")

        server = ThreadingHTTPServer(("127.0.0.1", SITE_PORT), partial(Site, directory=str(folder.parents[1])))
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.servers.append(server)

    def offline_index(self):
        """Without a network (the virtual machine) the kit's package index stands in for pypi.org.
        Its certificate stays in one place, because the service file may name it and a clone must still find it."""
        if self.kit is None:
            return
        work = self.home / "mac-gate-index"
        if not (work / "tls/cert.pem").is_file():
            work.mkdir(exist_ok=True)
            for name in ("index.py", "make-tls.sh"):
                shutil.copyfile(self.kit / "scripts" / name, work / name)
            if self.run(["/bin/bash", work / "make-tls.sh"])[0]:
                raise Stop("no certificate for the package index")
        with open(self.out / "index.err", "ab") as err:
            subprocess.Popen([sys.executable, "-I", "-B", str(work / "index.py"), str(self.kit / "index-wheels"), str(INDEX_PORT), "60000000", str(self.out / "index.log")],
                             stdin=subprocess.DEVNULL, stdout=err, stderr=err, start_new_session=True)
        self.proxy_env = {"HTTPS_PROXY": "http://127.0.0.1:%d" % INDEX_PORT, "SSL_CERT_FILE": str(work / "tls/ca.pem")}

    def claude_wheel(self):
        """The Agent SDK wheel that carries the claude program, from the kit or from pypi.org with its published digest."""
        if self.kit is not None:
            found = sorted((self.kit / "index-wheels").glob("claude_agent_sdk-*.whl"))
            if not found:
                raise Stop("the kit has no Claude SDK wheel")
            return found[-1]
        listing = self.out / "claude-sdk.json"
        self.fetch("https://pypi.org/pypi/claude-agent-sdk/%s/json" % SDK_VERSION, listing)
        rows = [r for r in json.loads(listing.read_text())["urls"] if re.search(r"macosx_\d+_\d+_arm64\.whl$", r["filename"])]
        if len(rows) != 1:
            raise Stop("expected one Claude SDK wheel for this Mac, found %d" % len(rows))
        target = self.inputs / rows[0]["filename"]
        target.parent.mkdir(parents=True, exist_ok=True)
        self.fetch(rows[0]["url"], target)
        if sha256(target) != rows[0]["digests"]["sha256"]:
            raise Stop("the Claude SDK wheel has another digest than published")
        return target

    def finish(self, reason):
        for name in self.planned:
            self.data["checks"].setdefault(name, {"value": "BLOCKED", "why": "not reached: %s" % reason})
        checks = self.data["checks"]
        facts = self.data["facts"]
        lines = ["## case %s" % self.case, "- %s; %s; library validation enforced: %s" % (facts.get("macOS"), facts.get("csrutil"), facts.get("library validation enforced")), "",
                 "| result | check | detail | idle CPU |", "| --- | --- | --- | --- |"]
        for name in self.planned:
            row = checks[name]
            lines.append("| %s | %s | %s | %s |" % (row["value"], name, re.sub(r"[|\r\n]+", " ", row["why"])[:400], row.get("idleCpu", "")))
        text = "\n".join(lines) + "\n"
        (self.out / "summary.md").write_text(text, encoding="utf-8")
        self.save()
        print(text, flush=True)
        if os.environ.get("GITHUB_STEP_SUMMARY"):
            with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as stream:
                stream.write(text)
        values = {row["value"] for row in checks.values()}
        return 1 if "FAIL" in values else 2 if values != {"PASS"} else 0
