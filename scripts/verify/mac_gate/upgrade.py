"""Cases P, B and E: public signed 0.5.6.2 with Agents and data, then an update, or a broken update and its rescue.

P only prepares and writes state.json, so that one prepared machine can be shut down and cloned for B and E (--state FILE).
Without --state, B and E prepare their own machine in the same run.
"""
import json, os, shutil

import records
from machine import Stop, sha256
from product import APP, LABEL, TEAM

OLD = "0.5.6.2"
TALKING, QUIET = ("a1", "a2", "a3"), "q1"
EVERYONE = (*TALKING, QUIET)

SIGNED, RUNNING = "old app is the signed public one", "0.5.6.2 installed by its app and running under launchd"
ANSWERED, NOTICES = "three Agents answered on 0.5.6.2", "the comparison notices damage"
PREPARED, KEPT = [SIGNED, RUNNING, ANSWERED, NOTICES], "the prepared machine still has its data on 0.5.6.2"
COMMAND, SERVED, MOVED = "update command", "the new wheel was served", "daemon moved to the new version by itself"
LOADS = "the signed 0.5.6.2 loads the new build"
REPAIRED, STEADY = "installed Python was repaired by the update", "same daemon after 30 s"
QUIET_BACK, QUIET_ANSWERS = "the Agent that never talked comes back by itself", "the Agent that never talked answers"
MORE, CONTINUED = "one more answered turn", "sessions continued, not started again"
CHANGED, BROKEN = "the changed wheel was installed", "control: 0.5.6.2 is broken by a build without the signing repair"
SCRIPT, RESCUED = "the install script succeeds on the broken Mac", "after the script: the new version runs"


def about(label):
    return [label + t for t in (": one supervised daemon", ": Agents have the same ids and sessions", ": history unchanged")]


def planned(case, quick, prepared):
    start = [KEPT] if prepared else PREPARED
    if case == "P":
        return PREPARED
    if case == "B":
        rounds = [name for n in ((1,) if quick else (1, 2, 3)) for name in about("restart %d" % n)]
        return [*start, COMMAND, SERVED, MOVED, LOADS, REPAIRED, STEADY, *about("after update"), QUIET_BACK, *rounds, MORE, CONTINUED, QUIET_ANSWERS]
    return [*start, CHANGED, BROKEN, SCRIPT, RESCUED, *about("after rescue"), MORE, CONTINUED]


def install(m, dmg, version, check):
    """Copy the app (unless it is there already), set the session variables, open the app, wait for its first start, stop automatic updates."""
    m.offline_index()
    m.session_env({**m.product_env, **m.proxy_env})
    if not APP.exists():
        m.mount_and_copy(dmg)
    daemon = m.open_app()
    if daemon is None:
        m.check(check, False, "the first start did not finish in 420 s; see app-bootstrap.log and after-open.png")
        raise Stop("no installation")
    if m.mobe("config", "set", "autoUpgrade", "false", "--json")[0]:
        raise Stop("automatic updates could not be turned off")
    good = daemon.get("version") == version
    m.check(check, good, "daemon %s, pid %s, expected version %s" % (daemon.get("version"), daemon.get("pid"), version))
    if not good:
        raise Stop("wrong version")
    m.place_claude()


def python_state(m):
    path = m.runtime_python()
    return {"sha256": sha256(path), "team": m.team(path)}


def start_on_old(m):
    """Start the Agents on 0.5.6.2. Where macOS enforces library signatures, its Python cannot load the Claude SDK. Then the installed
    Python is signed ad hoc for the preparation only. Returns the saved original file, or None if nothing had to be changed."""
    python = m.runtime_python()
    for name in EVERYONE:
        m.create_agent(name)
    good, why = m.start_agent(TALKING[0])
    m.fact("first Agent start on the untouched 0.5.6.2", {"started": good, "answer": why})
    keep = None
    if not good:
        if not m.enforced:
            raise Stop("0.5.6.2 could not start an Agent although library signatures are not enforced: " + why)
        keep = m.out / "python3.12.original"
        shutil.copy2(python, keep)
        m.replace_python(python, python, True)
        m.fact("installed Python during the preparation", python_state(m))
    for name in EVERYONE[1:] if good else EVERYONE:
        ready, why = m.start_agent(name)
        if not ready:
            raise Stop("Agent %s did not start on 0.5.6.2: %s" % (name, why))
    return keep


def prepare(m):
    """Public 0.5.6.2 from its app, three Agents with three answered questions each, one Agent that never talked."""
    dmg = m.input("old_dmg")
    m.start_model()
    install(m, dmg, OLD, RUNNING)
    signed = m.run(["/usr/bin/codesign", "--verify", "--deep", "--strict", APP])[0] == 0
    m.check(SIGNED, signed and m.team(APP) == TEAM, "signature valid: %s, team %s" % (signed, m.team(APP)))
    m.quit_app()
    original = python_state(m)
    keep = start_on_old(m)
    problems = [p for number in (1, 2, 3) for p in m.turns(TALKING, number)[1]]
    late = m.wait_idle(EVERYONE)
    before, identities = m.snapshot("before"), m.identities(EVERYONE)
    if keep is not None:
        m.replace_python(keep, m.runtime_python(), False)
    if python_state(m) != original:
        raise Stop("the Python of 0.5.6.2 is not in its original state")
    enough = sum(len(rows) >= 6 for rows in before.values()) >= 3
    good = not problems and not late and enough and all(all(identities[n]) for n in TALKING) and len({identities[n] for n in TALKING}) == 3
    m.check(ANSWERED, "PASS" if good else "BLOCKED", "problems %s, not idle %s, messages %s" % (problems, late, {c: len(r) for c, r in before.items()}))
    if not good:
        raise Stop("no data to compare")
    missed = records.compare_misses(before)
    m.check(NOTICES, not missed, "damages not noticed: %s" % missed if missed else "text, time, sender, order, lost and extra message, lost conversation")
    state = {"before": before, "identities": identities, "python": original, "signedForPreparation": keep is not None}
    (m.out / "state.json").write_text(json.dumps(state, indent=1), encoding="utf-8")
    m.fact("state", {"identities": identities, "python": original, "signedForPreparation": keep is not None})
    return state


def case_p(m):
    prepare(m)


def resume(m, path):
    """A clone of a prepared machine after its start: put the stand-ins and variables back and check that the data is there."""
    state = json.loads(path.read_text(encoding="utf-8"))
    m.offline_index()
    m.start_model()
    m.session_env({**m.product_env, **m.proxy_env})
    if m.run(["/bin/launchctl", "kickstart", "-k", "gui/%d/%s" % (os.getuid(), LABEL)])[0]:
        raise Stop("launchd does not have the service of the prepared machine")
    if m.wait_daemon(300, version=OLD) is None:
        raise Stop("0.5.6.2 did not come back on the prepared machine")
    found = records.compare(state["before"], m.snapshot("resumed"))
    same = python_state(m) == state["python"]
    m.check(KEPT, "PASS" if not found and same else "BLOCKED", "; ".join(found) or "history equal; original Python: %s" % same)
    if found or not same:
        raise Stop("not the prepared state")
    return state


def begin(m):
    state = resume(m, m.state) if m.state else prepare(m)
    identities = {n: tuple(v) for n, v in state["identities"].items()}
    dead = set(m.wait_idle(EVERYONE, 10))
    m.fact("Agents that do not run on 0.5.6.2 just before the update", sorted(dead))
    return state["before"], identities, dead


def examine(m, label, before, identities, by_hand, late_limit=180):
    """Supervision, Agents and data after one step. by_hand: Agents that may be started by hand, because they were dead before."""
    names = about(label)
    late = m.wait_idle(TALKING, late_limit)
    helped = sorted(set(late) & set(by_hand))
    for name in helped:
        m.start_agent(name)
    late, now = m.wait_idle(TALKING, 5) if late else {}, m.identities(TALKING)
    changed = {n: (identities[n], now[n]) for n in TALKING if identities[n] != now[n]}
    m.check(names[0], *m.supervised())
    m.check(names[1], not late and not changed, "not idle: %s; changed: %s; started by hand: %s" % (late, changed, helped))
    found = records.compare(before, m.snapshot(label.replace(" ", "-")))
    m.check(names[2], not found, "; ".join(found) or "%d messages in %d conversations equal in id, sender, recipient, time, order and SHA-256 of the text" % (sum(map(len, before.values())), len(before)))


def last_turn(m, names, before, identities):
    done, problems = m.turns(names, 4)
    found = records.compare(before, m.snapshot("last"), {c: 2 for c in done.values()})
    m.check(MORE, not problems and not found, "; ".join(problems + found) or "%s: one question and one answer more, the rest unchanged" % ", ".join(names))
    wrong = []
    for name in names:
        rows = [r["markers"] for r in m.model_rows() if m.marks[name] in r.get("markers", [])]
        kept = max((len([x for x in r if x.startswith("TURN-%s-" % name)]) for r in rows), default=0)
        starts = m.ready_lines(name)
        if kept != 4 or not starts or starts[-1] != (identities[name][1], "resume"):
            wrong.append("%s: the model saw %d of 4 questions, last worker start %s" % (name, kept, starts[-1:]))
    m.check(CONTINUED, not wrong, "; ".join(wrong) or "the model was given all four questions, and the last worker start resumed the old session id")


def served(m, wheel):
    log = m.out / "site.log"
    return log.exists() and "GET /wheel/stable/%s " % wheel.name in log.read_text()


def update(m):
    """The update command of 0.5.6.2, only if it would take the wheel from this machine. (exit code, answer, output, old pid)"""
    old = m.daemon().get("pid")
    source = m.mobe("daemon", "upgrade", "status", "--json")[1].get("source")
    m.fact("update source", source)
    if not str(source).startswith(m.product_env["MOBE_DL_BASE"]):
        raise Stop("0.5.6.2 would not update from this machine's download site")
    return (*m.mobe("daemon", "upgrade", "--json", limit=480), old)


def case_b(m):
    wheel = m.input("new_wheel")
    target = records.wheel_version(wheel)
    m.fact("new version", target)
    before, identities, dead = begin(m)
    m.serve_wheel(wheel)
    original = python_state(m)
    code, answer, text, old = update(m)
    m.check(COMMAND, code == 0 and answer.get("upgraded") is True, "exit %s, upgraded %s %s" % (code, answer.get("upgraded"), "" if code == 0 else text[-600:]))
    m.check(SERVED, served(m, wheel), "%s, sha256 %s" % (wheel.name, sha256(wheel)))
    daemon = m.wait_daemon(240, old=old, version=target)
    m.check(MOVED, daemon is not None and m.job_pid() == daemon.get("pid"), "daemon %s, launchd pid %s, old pid %s, expected version %s" % ({k: (daemon or m.daemon()).get(k) for k in ("version", "pid")}, m.job_pid(), old, target))
    if daemon is None:
        raise Stop("the new version does not run")
    code, answer, text = m.mobe("version", "--json")
    m.signing(LOADS, code == 0 and answer.get("packageVersion") == target, "mobe version exit %s, %s" % (code, answer.get("packageVersion") or text[-400:]))
    now = python_state(m)
    repaired = original["team"] == TEAM and now["team"] == "not set"
    m.check(REPAIRED, repaired if m.enforced else "VOID", "before %s, now %s%s" % (original, now, "" if m.enforced else " (library validation is not enforced on this Mac)"))
    m.check(STEADY, m.steady(daemon["pid"]), "pid %s, now %s" % (daemon["pid"], m.job_pid()))
    examine(m, "after update", before, identities, dead)
    m.check(QUIET_BACK, not m.wait_idle([QUIET], 30), "state %s; it ran just before the update: %s" % (m.agents().get(QUIET), QUIET not in dead))
    for number in (1,) if m.quick else (1, 2, 3):
        old = m.daemon().get("pid")
        code, _, text = m.mobe("daemon", "restart", "--yes", "--json", limit=300)
        daemon = m.wait_daemon(180, old=old, version=target)
        m.fact("restart %d" % number, "exit %s, pid %s -> %s %s" % (code, old, (daemon or {}).get("pid"), "" if code == 0 else text[-400:]))
        if code or daemon is None:
            raise Stop("restart %d failed: exit %s" % (number, code))
        examine(m, "restart %d" % number, before, identities, ())
    last_turn(m, TALKING[:1] if m.quick else TALKING, before, identities)
    by_hand = m.start_agent(QUIET) if m.wait_idle([QUIET], 5) else None
    problems = m.turns([QUIET], 1)[1]
    m.check(QUIET_ANSWERS, not problems, "%s; started by hand: %s" % ("; ".join(problems) or "answered", by_hand))


def case_e(m):
    wheel, installer = m.input("new_wheel"), m.input("install_sh")
    target = records.wheel_version(wheel)
    broken = m.inputs / "control" / wheel.name
    broken.parent.mkdir(parents=True)
    records.without_repair(wheel, broken)
    m.fact("control wheel", {"made from": sha256(wheel), "sha256": sha256(broken), "removed": "the call ensure_loadable_libraries() in mobe/cli/__init__.py"})
    before, identities, _ = begin(m)

    m.serve_wheel(broken)
    code, answer, text, old = update(m)
    m.fact("update to the control", "exit %s, upgraded %s %s" % (code, answer.get("upgraded"), text[-600:]))
    site = m.home / ".local/share/uv/tools/mobe/lib/python3.12/site-packages"
    versions = sorted(p.name for p in site.glob("mobe-*.dist-info"))
    good = versions == ["mobe-%s.dist-info" % target] and "\nensure_loadable_libraries()\n" not in (site / "mobe/cli/__init__.py").read_text()
    m.check(CHANGED, "PASS" if good and served(m, broken) else "BLOCKED", "installed %s, sha256 of the served wheel %s" % (versions, sha256(broken)))
    if not good:
        raise Stop("the control was not installed")
    code, _, text = m.mobe("version", "--json")
    broke = code != 0 and "different Team IDs" in text
    service = m.run(["/bin/launchctl", "print", "gui/%d/%s" % (os.getuid(), LABEL)])[1]
    lines = [l.strip() for l in service.splitlines() if l.strip().startswith(("runs =", "state =", "last exit code ="))]
    m.check(BROKEN, broke if m.enforced else "VOID", "mobe version exit %s %s; service %s%s" % (code, text.strip()[-400:], lines, "" if m.enforced else " (library validation is not enforced on this Mac)"))
    if m.enforced and not broke:
        raise Stop("nothing was broken, so a rescue proves nothing")

    m.serve_wheel(wheel)
    path = m.env["PATH"]
    if m.kit:
        path += ":" + os.path.dirname(m.python)
        m.fact("Python for the install script", "no network here, so the kit's plain Python 3.12 is on its PATH instead of a download")
    code, out, err = m.run(["/bin/sh", installer], extra={"MOBE_TRACK": "stable", "PATH": path}, limit=600)
    version = m.mobe("version", "--json")
    good = code == 0 and version[0] == 0 and version[1].get("packageVersion") == target
    m.signing(SCRIPT, good, "script exit %s, mobe version exit %s, %s; %s" % (code, version[0], version[1].get("packageVersion"), (out + err).strip()[-300:]))
    if not good:
        raise Stop("the script did not repair the installation")
    first, again = m.mobe("init", "--service", "--json", limit=300)[0], m.mobe("daemon", "restart", "--yes", "--json", limit=300)[0]
    daemon = m.wait_daemon(240, version=target)
    m.signing(RESCUED, daemon is not None and again == 0 and m.steady(daemon["pid"]), "init exit %s, restart exit %s, daemon %s" % (first, again, {k: (daemon or {}).get(k) for k in ("version", "pid")}))
    if daemon is None:
        raise Stop("no daemon after the rescue")
    examine(m, "after rescue", before, identities, TALKING)
    last_turn(m, TALKING[:1], before, identities)
