"""The Mac checks before a release, one case per fresh machine. The same call works on a GitHub-hosted Mac and in the test VM:

    python3 -I -B scripts/verify/mac_gate/gate.py CASE --request FILE --out NEW_DIR [--state STATE] [--quick] [--minutes N]

CASE: P  prepare only: public signed 0.5.6.2 with Agents and data; writes NEW_DIR/state.json. Shut the machine down and clone it
      B  update that 0.5.6.2 to the new build with its own update command (list items 1-5, 9, 11, 14)
      E  break that 0.5.6.2 with the same new wheel without the signing repair (this is the control), then run install.sh (item 8)
      A  fresh install from the new signed disk image, opened like a user does (items 7, 14)
      F  the four scripts in checks/ (items 12, 16, 18 and the question before a restart)
      C D G  not written yet; every check is BLOCKED
FILE: JSON with new_dmg (A F), new_wheel (all but P) and install_sh (E), each {"sha256": ..., "url" or "path": ..., "name": optional}. old_dmg is the public 0.5.6.2
      unless given. "kit": folder of the VM kit; only without a network, where its package index replaces pypi.org.
Results: results.json (saved after every check), summary.md, commands.txt, model.log, site.log, history-*.json, screenshots.
Exit code: 0 all PASS, 1 a FAIL, 2 no FAIL but something BLOCKED or VOID, 9 refused.

A statement about library signatures is PASS only if macOS enforces them (csrutil says enabled); otherwise it is VOID.
The machine is not cleaned up: it must be thrown away. Without --state it is refused if it already has mobe data.
"""
import argparse, json, os, signal, subprocess, sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import records, upgrade
from machine import HERE, Stop, TimeUp, machine_allowed, sha256
from product import APP, TEAM, Product
from upgrade import install

OLD_DMG = {"url": "https://github.com/Hyprial/mobe/releases/download/v0.5.6.2/mobe_0.5.6.2_aarch64-signed.dmg",
           "sha256": "953adfcc2b537764f075355bd5759fe521385d0c3945902f6eec806621f75405"}
STOP_MISS_SHA = "5dbcd51f0b8116ae55b0f23730a2c3e802aec62a9439e0bcd21b3748e0ed1a7e"

SOON = ["not written yet"]
PLANNED = {
    "A": ["disk image and app signature", "notarization ticket", "Gatekeeper accepts the app", "opened with open: installation, service and daemon ready", "app window is there",
          "app and wheel are the same build", "one supervised daemon", "Claude Agent created and started (command line)", "one answered message (command line)",
          "Claude Agent created and answered in the app window"],
    "F": ["new app installed", "app-open-keeps-daemon", "Agents ready", "restart-asks: n keeps the daemon", "restart-asks: y restarts it", "restart-asks: no question when idle",
          *["stop-miss step " + s for s in ("1", "2", "4", "5a", "5b", "5c", "6", "7")], "doctor-proxy: control", "doctor-proxy: as described in #2595"],
    "C": SOON, "D": SOON, "G": SOON,
}


def case_a(m):
    dmg, wheel = m.input("new_dmg"), m.input("new_wheel")
    target = records.wheel_version(wheel)
    m.start_model()
    m.mount_and_copy(dmg)
    valid = [m.run(["/usr/bin/codesign", "--verify", "--deep", "--strict", "--verbose=2", p])[0] for p in (dmg, APP)]
    m.check(PLANNED["A"][0], valid == [0, 0] and m.team(APP) == TEAM and m.team(dmg) == TEAM, "codesign exits %s, teams %s and %s, expected %s" % (valid, m.team(dmg), m.team(APP), TEAM))
    if m.developer_tools() and m.run(["/usr/bin/xcrun", "--find", "stapler"])[0] == 0:
        exits = [m.run(["/usr/bin/xcrun", "stapler", "validate", p])[0] for p in (dmg, APP)]
        m.check("notarization ticket", "PASS" if exits == [0, 0] else "BLOCKED" if m.kit else "FAIL", "stapler exits %s for the disk image and the app%s" % (exits, "; no network here" if m.kit else ""))
    else:
        m.check("notarization ticket", "BLOCKED", "stapler is not on this machine")
    on = "assessments enabled" in "".join(m.run(["/usr/sbin/spctl", "--status"])[1:])
    code, out, err = m.run(["/usr/sbin/spctl", "--assess", "--type", "execute", "--verbose=2", APP])
    m.check("Gatekeeper accepts the app", "VOID" if not on and code == 0 else code == 0 and "Notarized Developer ID" in out + err,
            "assessments enabled %s, exit %s, %s. The copy has no quarantine mark, so the first-open question is not shown and not tested" % (on, code, (out + err).strip()))
    install(m, dmg, target, PLANNED["A"][3])
    count = m.windows()
    m.check("app window is there", "BLOCKED" if count is None else count > 0, "windows: %s; what it shows is in after-open.png, for a person to look at" % count)
    installed = m.mobe("version", "--json")[1].get("packageVersion")
    m.check("app and wheel are the same build", installed == target, "installed from the disk image %s, wheel %s" % (installed, target))
    m.check("one supervised daemon", *m.supervised())
    m.create_agent("a1")
    good, why = m.start_agent("a1")
    m.signing(PLANNED["A"][7], good, why)
    if not good:
        raise Stop("the Agent did not start")
    _, problems = m.turns(["a1"], 1)
    m.check(PLANNED["A"][8], not problems, "; ".join(problems) or "answer from a1 is in the history")
    m.screenshot("after-answer")
    m.check(PLANNED["A"][9], "BLOCKED", "not driven; creating the Agent and the message went through the command line while the app was open")


def script(m, name, *args, limit=600, **extra):
    """Run one of the copied scripts; its own words decide."""
    if name == "stop-miss-repro.sh" and sha256(HERE / "checks" / name) != STOP_MISS_SHA:
        raise Stop("stop-miss-repro.sh is not the reviewed file")
    allowed = {k: os.environ[k] for k in ("GITHUB_ACTIONS", "RUNNER_ENVIRONMENT") if k in os.environ}
    code, out, err = m.run(["/bin/bash", HERE / "checks" / name, *args], limit=limit, extra={**allowed, **extra})
    (m.out / (name + ".txt")).write_text(out + err)
    m.fact(name, "exit %s" % code)
    return code, out


def word(line):
    return next((w for w in ("PASS", "FAIL", "VOID", "BLOCKED") if line.startswith(w)), None)


def case_f(m):
    dmg, wheel = m.input("new_dmg"), m.input("new_wheel")
    kit = m.start_model()
    install(m, dmg, records.wheel_version(wheel), PLANNED["F"][0])

    if m.proxy_env:
        m.session_env(m.proxy_env, on=False)
    out = script(m, "app-open-keeps-daemon.sh")[1]
    lines = [l for l in out.splitlines() if word(l)]
    m.check("app-open-keeps-daemon", word(lines[-1]) if lines else "BLOCKED", (lines or [out[-400:] or "no result"])[-1])
    m.quit_app()
    m.session_env(m.proxy_env)
    if m.mobe("daemon", "service", "install", "--yes", limit=240)[0] or m.wait_daemon() is None:
        raise Stop("the service could not be put back without the dead proxies")

    for name in ("a1", "a2"):
        m.create_agent(name)
        good, why = m.start_agent(name)
        if not good:
            raise Stop("%s did not start: %s" % (name, why))
    problems = m.turns(("a1", "a2"), 1)[1]
    m.check("Agents ready", "BLOCKED" if problems else "PASS", "; ".join(problems) or "a1 and a2 have each answered one message")
    if problems:
        raise Stop("the scripts need Agents that have answered")

    out = script(m, "restart-asks.sh", kit)[1].split("== ")[0].splitlines()
    for name, mark in (("n keeps the daemon", " n: "), ("y restarts it", " y: "), ("no question when idle", " idle control: ")):
        line = next((l for l in out if word(l) and mark in l), None)
        reason = next((l for l in out if l.startswith("BLOCKED")), "no result line")
        m.check("restart-asks: " + name, word(line) if line else "BLOCKED", line or reason)

    late = m.wait_idle(("a1", "a2"))
    m.fact("Agents before stop-miss, not idle", late)
    script(m, "stop-miss-repro.sh", limit=600, STOP_MISS_OUT=str(m.out / "stop-miss"))
    summary = m.out / "stop-miss/summary.txt"
    steps = {l.split()[1]: l.split(None, 2)[2] for l in summary.read_text().splitlines()} if summary.is_file() else {}
    m.fact("stop-miss step 3 (FAIL is expected on current builds, so it does not count)", steps.get("3"))
    for step in ("1", "2", "4", "5a", "5b", "5c", "6", "7"):
        line = steps.get(step, "BLOCKED - no result")
        m.check("stop-miss step " + step, word(line) or "BLOCKED", line)

    out = script(m, "doctor-proxy.sh", limit=400)[1]
    control, without, after = [next((l for l in out.splitlines() if l.startswith(start)), "") for start in ("control, same proxies", "without proxies", "proxy lines after --fix")]
    if not (control and without and after):
        raise Stop("doctor-proxy gave no result: " + out[-300:])
    m.check("doctor-proxy: control", "mismatch reported 0 " in control, control)
    m.check("doctor-proxy: as described in #2595", "mismatch reported 1 " in without and "--fix: 0 of 3" in after, without + "; " + after)


def not_written(m):
    raise Stop("this case is not written yet")


CASES = {"P": upgrade.case_p, "B": upgrade.case_b, "E": upgrade.case_e, "A": case_a, "F": case_f, "C": not_written, "D": not_written, "G": not_written}


def time_up(*_):
    raise TimeUp()


def main():
    parser = argparse.ArgumentParser(description="Mac checks before a release; see the top of this file")
    parser.add_argument("case", choices=sorted(CASES))
    parser.add_argument("--request", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--state", type=Path, help="B and E: state.json of case P, on a clone of that machine")
    parser.add_argument("--quick", action="store_true", help="B: one restart and one last question instead of three")
    parser.add_argument("--minutes", type=int, default=22, help="stop after this time and keep the results")
    args = parser.parse_args()

    def answer(*argv):
        return subprocess.run(argv, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True).stdout.strip()

    if sys.platform != "darwin" or not machine_allowed(os.environ, answer("/usr/bin/id", "-un"), answer("/usr/sbin/sysctl", "-n", "kern.hv_vmm_present")):
        print("REFUSED: not a GitHub-hosted Mac and not the test VM")
        return 9
    home = Path.home()
    if args.state and (args.case not in "BE" or not args.state.is_file() or not (home / ".mobe").is_dir()):
        print("REFUSED: --state is for B and E on a clone of a machine that case P has prepared")
        return 9
    if not args.state and any(p.exists() for p in (home / ".mobe", home / ".config/mobe", APP, home / "Library/LaunchAgents/com.hyprial.mobe.daemon.plist")):
        print("REFUSED: this machine already has mobe; use a fresh one")
        return 9
    request = {"old_dmg": OLD_DMG, **json.loads(args.request.read_text(encoding="utf-8"))}
    args.out.mkdir(parents=True)
    planned = PLANNED.get(args.case) or upgrade.planned(args.case, args.quick, bool(args.state))
    m = Product(args.case, planned, request, args.out.resolve())
    m.quick, m.state = args.quick, args.state
    reason = "the case ended early"
    for number in (signal.SIGALRM, signal.SIGTERM, signal.SIGINT):
        signal.signal(number, time_up)
    signal.alarm(args.minutes * 60)
    try:
        if CASES[args.case] is not not_written:
            m.describe()
            m.fact("hypervisor", answer("/usr/sbin/sysctl", "-n", "kern.hv_vmm_present"))
        CASES[args.case](m)
    except TimeUp:
        reason = "stopped after %d minutes or by a signal" % args.minutes
    except Exception as error:
        reason = "%s: %s" % (type(error).__name__, error)
    signal.alarm(0)
    m.data["ended"] = reason
    m.note("END", reason)
    code = m.finish(reason)
    signal.alarm(45)
    try:
        if CASES[args.case] is not not_written:
            m.collect()
    except (TimeUp, Exception) as error:
        print("logs not complete: %r" % error)
    return code


if __name__ == "__main__":
    sys.exit(main())
