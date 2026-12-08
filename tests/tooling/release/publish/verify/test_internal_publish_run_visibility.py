"""A just-dispatched run that answers HTTP 404, in ``scripts/ci/internal_publish.py``.

Decision record (KP-256 live test 2, 2026-12-08): the publisher dispatched the
publish as run 47956690154 and read it in the same second. gh answered
``gh: Not Found (HTTP 404)`` and exited 1, ``gh()`` raised, and the publisher
failed with a traceback: no summary, no ``published=``, while the run itself
succeeded a minute later. gh's exit status cannot tell that answer from any
other failure, so the publisher recognises it by what gh printed.

The failures these tests raise are ``gh()``'s own. ``live_gh`` runs the real
``gh()`` of a copy of the module, read from the script on disk, against a
stand-in ``gh`` executable that writes a given stderr and exits with a given
status. No exception here is a look-alike typed by hand: a change of what
``gh()`` raises moves every test with it, and the line gh printed reaches this
process's stderr on the way, as it reaches the run log in production.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import types

import pytest

from tests.tooling.release.publish.test_internal_publish import REPO, publishes, stages, unpublished
from tests.tooling.release.publish.test_internal_publish import hub as hub
from tests.tooling.release.track.test_release_tracks import SCRIPTS
from tests.tooling.release.track.test_release_tracks import repo as repo

SCRIPT = SCRIPTS / "internal_publish.py"
NOT_FOUND = "gh: Not Found (HTTP 404)\n"
STAND_IN = '''\
"""Test only: the gh seam. Writes the stderr it was given, then exits or hangs, as it was told."""
import json
import os
import sys
import time

with open(os.environ["RUN_VISIBILITY_ANSWER"], encoding="utf-8") as stream:
    answer = json.load(stream)
sys.stdout.write(answer["stdout"])
sys.stderr.write(answer["stderr"])
sys.stderr.flush()
if answer["hang"]:
    time.sleep(60)
sys.exit(answer["status"])
'''


@pytest.fixture
def live_gh(tmp_path, monkeypatch):
    """Return ``live_gh(status, stderr)``: the exception ``gh()`` raises for that answer of gh.

    ``gh()`` is the real one, of a copy of the module read from the script on
    disk. The ``gh`` it starts is a stand-in first on ``PATH``, and after it
    there is no other gh to find. ``live_gh.timeout(stderr)`` is the exception
    ``gh()`` raises when the stand-in prints ``stderr`` and then does not
    answer: its wait is then one second instead of the 120 a run allows, set
    by a wrapper around ``subprocess.check_output`` that changes that one
    number and nothing else.
    """

    copy = types.ModuleType("internal_publish_gh")
    copy.__file__ = str(SCRIPT)
    monkeypatch.syspath_prepend(str(SCRIPTS))
    exec(compile(SCRIPT.read_text(encoding="utf-8"), str(SCRIPT), "exec"), copy.__dict__)
    answer = tmp_path / "answer.json"
    gh = tmp_path / "gh"
    gh.write_text(f"#!{sys.executable}\n{STAND_IN}", encoding="utf-8")
    gh.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path}:{os.defpath}")
    monkeypatch.setenv("RUN_VISIBILITY_ANSWER", str(answer))
    real = subprocess.check_output

    def quick(*args, timeout=None, **kwargs):
        return real(*args, timeout=1 if timeout == 120 else timeout, **kwargs)

    def write(status: int, stderr: str, hang: bool) -> None:
        answer.write_text(json.dumps({"status": status, "stdout": "", "stderr": stderr, "hang": hang}), encoding="utf-8")

    def live_gh(status: int, stderr: str) -> subprocess.CalledProcessError:
        write(status, stderr, False)
        with pytest.raises(subprocess.CalledProcessError) as raised:
            copy.gh(f"repos/{REPO}/actions/runs/501")
        return raised.value

    def timeout_of(stderr: str) -> subprocess.TimeoutExpired:
        """The exception ``gh()`` raises when gh prints ``stderr`` and then does not answer in time."""

        write(0, stderr, True)
        monkeypatch.setattr(subprocess, "check_output", quick)
        with pytest.raises(subprocess.TimeoutExpired) as raised:
            copy.gh(f"repos/{REPO}/actions/runs/501")
        return raised.value

    live_gh.timeout = timeout_of
    return live_gh


def unreadable(hub, kind: str, answers, *, on_dispatch=None) -> dict:
    """Answer the readings of the ``kind`` run through ``answers``; return what happened.

    ``answers(number)`` replaces the recorder for each reading of that run,
    numbered from 1: it returns the text gh answered or raises what gh()
    raised. The dict returned holds the run's id, how many readings it had,
    and their order: ``read`` is a reading the recorder answered,
    ``unanswered`` one that raised, ``garbled`` one that answered other text,
    and ``("sleep", seconds)`` a wait the publisher asked for.
    """

    module, github, *_ = hub
    recorder, pause = module.gh, module.sleep
    seen: dict = {"run": None, "readings": 0, "events": []}

    def dispatched(which: str, run_id: int) -> None:
        if which == kind:
            seen["run"] = run_id
        if on_dispatch is not None:
            on_dispatch(which, run_id)

    def gh(*argv: str) -> str:
        if f"repos/{REPO}/actions/runs/{seen['run']}" not in argv:
            return recorder(*argv)
        seen["readings"] += 1
        try:
            answer = answers(seen["readings"])
        except BaseException:
            seen["events"].append("unanswered")
            raise
        seen["events"].append("read" if answer is None else "garbled")
        return recorder(*argv) if answer is None else answer

    def sleep(seconds: float) -> None:
        seen["events"].append(("sleep", seconds))
        pause(seconds)

    github.on_dispatch = dispatched
    module.gh, module.sleep = gh, sleep
    return seen


def stalling(github, kind: str):
    """Leave the ``kind`` run in progress, so that waiting for it needs a second reading."""

    def stalled(which: str, run_id: int) -> None:
        if which == kind:
            github.runs[run_id].update(status="in_progress", conclusion=None)

    return stalled


def test_the_404_the_tests_raise_is_what_gh_itself_raises(live_gh, capsys):
    """gh prints the live line and exits 1: the exception carries that stderr, and the line is not lost."""

    error = live_gh(1, NOT_FOUND)
    assert type(error) is subprocess.CalledProcessError
    assert error.cmd == ["gh", "api", f"repos/{REPO}/actions/runs/501"]
    assert (error.returncode, error.output, error.stderr) == (1, "", NOT_FOUND)
    assert capsys.readouterr().err == NOT_FOUND


@pytest.mark.parametrize("kind", ["stage", "publish"])
@pytest.mark.parametrize("waited", ["one reading", "every reading but the last"])
def test_a_run_not_visible_yet_is_read_again_and_the_publication_completes(hub, live_gh, kind, waited):
    """The first readings answer 404, the run then appears and completes: published as usual.

    ``waited`` is one 404, what the live run met, and then the most the
    publisher tolerates, one reading short of MAX_UNSEEN_READINGS.
    """

    module, github, repo, files, _state = unpublished(hub)
    unseen = 1 if waited == "one reading" else module.MAX_UNSEEN_READINGS - 1

    def answers(reading: int):
        if reading <= unseen:
            raise live_gh(1, NOT_FOUND)

    seen = unreadable(hub, kind, answers)
    sha = repo[2][2]
    assert module.main() == 0
    assert seen["readings"] == unseen + 1
    waits = ["unanswered", ("sleep", module.POLL_SECONDS)] * unseen
    assert seen["events"] == waits + ["read"]
    assert len(stages(github)) == len(publishes(github)) == 1
    assert files["output"].read_text() == f"published={sha}\n"
    assert sha in files["summary"].read_text()


@pytest.mark.parametrize("kind", ["stage", "publish"])
def test_a_run_that_stays_invisible_fails_at_the_allowance_naming_the_run_and_the_count(hub, live_gh, kind, capsys):
    """Every reading answers 404: the run fails at MAX_UNSEEN_READINGS readings, not at MAX_POLLS.

    Each 404 line gh printed is in the publisher's stderr, followed by one
    message that names the run, the number of readings and the reason.
    """

    module, github, repo, files, _state = unpublished(hub)
    limit = module.MAX_UNSEEN_READINGS
    assert 0 < limit < module.MAX_POLLS

    def answers(reading: int):
        raise live_gh(1, NOT_FOUND)

    seen = unreadable(hub, kind, answers)
    assert module.main() == 1
    run_id = seen["run"]
    assert seen["readings"] == limit, "the allowance, not MAX_POLLS"
    waits = ["unanswered", ("sleep", module.POLL_SECONDS)] * (limit - 1)
    assert seen["events"] == waits + ["unanswered"]
    assert capsys.readouterr().err == NOT_FOUND * limit + (
        f"internal-publish: run {run_id} was never visible after dispatch: "
        f"{limit} readings answered HTTP 404\n"
    )
    assert not files["output"].exists() and not files["summary"].exists()
    assert len(stages(github)) == 1
    assert len(publishes(github)) == (0 if kind == "stage" else 1)


@pytest.mark.parametrize("kind", ["stage", "publish"])
def test_a_404_after_the_run_was_read_fails_at_once_without_another_reading(hub, live_gh, kind):
    """Read once, then 404: a run that existed has become unreadable, and waiting cannot fix that.

    The failure is the one any gh failure was before: the exception itself,
    with no further reading and no wait after it.
    """

    module, github, repo, files, _state = unpublished(hub)
    not_found = live_gh(1, NOT_FOUND)

    def answers(reading: int):
        if reading == 2:
            raise not_found

    seen = unreadable(hub, kind, answers, on_dispatch=stalling(github, kind))
    with pytest.raises(subprocess.CalledProcessError) as raised:
        module.main()
    assert raised.value is not_found
    assert seen["readings"] == 2
    assert seen["events"] == ["read", ("sleep", module.POLL_SECONDS), "unanswered"]
    assert not files["output"].exists()


@pytest.mark.parametrize("status,stderr", [
    (1, "gh: Internal Server Error (HTTP 500)\n"),
    (1, "gh: Bad credentials (HTTP 401)\n"),
    (1, "gh: Resource not accessible by integration (HTTP 403)\n"),
    (2, NOT_FOUND),
    (1, "gh: Not Found (HTTP 404)\ngh: Not Found (HTTP 404)\n"),
    (1, "gh: Not Found (HTTP 404)\nhint: something else gh wanted to say\n"),
])
def test_any_other_failure_of_the_first_reading_fails_at_once(hub, live_gh, status, stderr):
    """Only gh's one-line 404 with the exit status it has in the live run is retried.

    Another status, gh's exit status of an authentication failure, or the 404
    line with anything else on stderr: the first reading fails and nothing is
    read again.
    """

    module, github, repo, files, _state = unpublished(hub)

    def answers(reading: int):
        raise live_gh(status, stderr)

    seen = unreadable(hub, "publish", answers)
    with pytest.raises(subprocess.CalledProcessError) as raised:
        module.main()
    assert raised.value.returncode == status
    assert seen["readings"] == 1
    assert seen["events"] == ["unanswered"]
    assert not files["output"].exists()


def test_a_first_reading_that_times_out_fails_at_once(hub):
    module, github, repo, files, _state = unpublished(hub)
    timed_out = subprocess.TimeoutExpired(["gh", "api", f"repos/{REPO}/actions/runs/502"], 120)

    def answers(reading: int):
        raise timed_out

    seen = unreadable(hub, "publish", answers)
    with pytest.raises(subprocess.TimeoutExpired) as raised:
        module.main()
    assert raised.value is timed_out
    assert seen["readings"] == 1
    assert seen["events"] == ["unanswered"]
    assert not files["output"].exists()


def test_what_gh_printed_before_it_timed_out_is_still_in_the_log(live_gh, capsys):
    """Capturing stderr to read a 404 must not cost a timed-out call its own stderr."""

    timed_out = live_gh.timeout("gh: still waiting for the host\n")
    assert type(timed_out) is subprocess.TimeoutExpired
    assert capsys.readouterr().err == "gh: still waiting for the host\n"


def test_a_first_reading_that_is_not_a_run_record_fails_at_once(hub):
    module, github, repo, files, _state = unpublished(hub)
    seen = unreadable(hub, "publish", lambda reading: "not a run record")
    with pytest.raises(json.JSONDecodeError):
        module.main()
    assert seen["readings"] == 1
    assert seen["events"] == ["garbled"]
    assert not files["output"].exists()


@pytest.mark.parametrize("call", ["the dispatch", "the artifact listing"])
def test_a_404_of_any_other_gh_call_fails_at_once(hub, live_gh, call):
    """Only the reading of a dispatched run tolerates a 404; any other gh call fails as before."""

    module, github, repo, files, _state = unpublished(hub)
    recorder = module.gh
    not_found = live_gh(1, NOT_FOUND)
    asked = []

    def gh(*argv: str) -> str:
        endpoint = next(arg for arg in argv if arg.startswith("repos/"))
        hit = endpoint.endswith("/dispatches") if call == "the dispatch" else endpoint.endswith("/artifacts")
        if hit:
            asked.append(endpoint)
            raise not_found
        return recorder(*argv)

    module.gh = gh
    with pytest.raises(subprocess.CalledProcessError) as raised:
        module.main()
    assert raised.value is not_found
    assert len(asked) == 1
    assert not files["output"].exists()


def test_the_allowance_leaves_the_slowest_run_inside_one_wait():
    """An unseen reading is one of the MAX_POLLS readings: the allowance cannot eat the completion budget.

    wheel-release caps a stage at 8 + 90 + 15 minutes. After the whole
    allowance is spent on a run nobody can see, the readings left must still
    cover it. The time a run is given is one wait fewer than the allowance
    times POLL_SECONDS, because the reading that reaches the allowance is the
    one that ends the wait: 8 readings leave seven waits. It must be minutes:
    long enough for a run that takes a while to appear, short enough that a
    run dispatched wrongly is reported as such.
    """

    text = SCRIPT.read_text(encoding="utf-8")
    polls, seconds, unseen = (
        int(re.search(rf"^{name} = (\d+)$", text, re.M).group(1)) for name in ("MAX_POLLS", "POLL_SECONDS", "MAX_UNSEEN_READINGS")
    )
    assert 2 <= unseen < polls
    assert (polls - unseen) * seconds >= (8 + 90 + 15) * 60
    assert 60 <= (unseen - 1) * seconds <= 10 * 60
