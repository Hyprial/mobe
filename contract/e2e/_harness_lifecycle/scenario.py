"""Private scenario implementation; the entry owns configuration and patch seams.

The explicit live entry mapping avoids a second cache or copied runtime state.
These helpers do not start any scenario during import.

The phases run in one daemon and build on each other: one lifecycle per program,
the skill of Pi's project, two messages while a program is busy, another program
and another model for the same Agent, ``kill -9``, the Lark part on the recovered
Pi Agent, and last a stopped Agent that must stay stopped over a daemon restart.

With a scripted model, everything that needs a model that understands its task is
BLOCKED: running a shell command, applying a skill, remembering, sending files.
"""
from __future__ import annotations
from typing import Any
SCRIPTED = "needs a real model; this run uses a scripted one"


def _run_phases(_entry, daemon, root, report, cases, available, options, model, lark_chat_id, skill_token):
    report.add("PASS", "preflight.model", f"{model.name} answers through the isolated Magpie")
    _entry['stage_private_hc'](daemon)
    try:
        daemon.start()
    except (AssertionError, OSError, KeyError) as error:
        report.add("FAIL", "preflight.isolated-daemon", str(error))
        return
    report.add(
        "PASS",
        "preflight.isolated-daemon",
        f"MOBE_HOME={root / 'home'} HARNESS_STATE_DIR={root / 'state'}",
    )
    daemon.command("agent", "create", "--name", _entry['DRIVER'], "--json")

    def _down_all() -> None:
        try:
            daemon.command("agent", "stop", "--all", "--json")
        except (AssertionError, OSError):
            pass

    def phase(checks, needed, run, *, real_model=False):
        missing = [harness for harness in needed if not available.get(harness, False)]
        if missing:
            report.block(tuple(checks), f"{', '.join(missing)} unavailable")
        elif real_model and not model.is_real:
            report.block(tuple(checks), SCRIPTED)
        else:
            run()

    with _entry['teardown_guard'](
        _down_all,
        daemon.stop,
        daemon.wait_stopped,
        lambda: _entry['end_private_hc'](daemon),
        record=lambda detail: report.add(
            "FAIL", "teardown", f"daemon teardown also raised: {detail}"
        ),
    ):
        for harness in ("claude", "pi", "codex"):
            phase(
                [f"{harness}.{check}" for check in _entry['HARNESS_CHECKS']], (harness,),
                lambda case=cases[harness]: _entry['run_harness_case'](daemon, root, case, report, model=model),
            )
        phase(
            _entry['SKILL_CHECKS'], ("pi",),
            lambda: _entry['run_skill_probe_phase'](daemon, root, cases["pi"], report, skill_token), real_model=True,
        )
        for harness in ("pi", "codex"):
            phase(
                _entry['fifo_checks'](harness), (harness,),
                lambda case=cases[harness]: _entry['run_fifo_phase'](daemon, root, case, report), real_model=True,
            )
        phase(
            _entry['MORPH_CHECKS'], ("claude", "pi"),
            lambda: _entry['run_morph_phase'](daemon, root, report, model=model),
        )
        phase(
            _entry['MODEL_SWITCH_CHECKS'], ("claude",),
            lambda: _entry['run_model_switch_phase'](daemon, root, cases["claude"], report, model=model),
        )
        phase(
            _entry['LIVENESS_CHECKS'], ("pi",),
            lambda: _entry['run_liveness_phase'](daemon, root, cases["pi"], report),
        )
        lark_checks = _entry['LARK_CHECKS'] + _entry['LARK_BRIDGE_CHECKS'] + _entry['LARK_AGENT_ATTACHMENT_CHECKS']
        if lark_chat_id is None:
            report.block(lark_checks, "Lark prerequisites are unavailable")
        else:
            phase(
                lark_checks, ("pi",),
                lambda: _entry['run_lark_phase'](
                    daemon, root, cases["pi"], report,
                    chat_id=lark_chat_id, skip_reply_bridge=options.skip_reply_bridge,
                ),
                real_model=True,
            )
        phase(
            _entry['TEARDOWN_CHECKS'], ("codex",),
            lambda: _entry['run_teardown_persistence_phase'](daemon, root, cases, available, report),
        )


def main(_entry: dict[str, Any], /):
    parser = _entry['argparse'].ArgumentParser(description=_entry['__doc__'])
    parser.add_argument(
        "--skip-reply-bridge",
        action="store_true",
        help=(
            "classify the reply-bridge assertion group BLOCKED instead of "
            "running it; only meaningful for checkouts predating PR #110 "
            "(the bridge is on dev)"
        ),
    )
    parser.add_argument(
        "--scripted-model",
        action="store_true",
        help="use a scripted model instead of DeepSeek; what needs a real model is BLOCKED",
    )
    options = parser.parse_args()

    report = _entry['Report']()
    executable = _entry['mobe_executable']()
    available = _entry['preflight_binaries'](report)
    lark_preflight = _entry['preflight_lark'](report)
    lark_secret = lark_preflight[0] if lark_preflight is not None else None
    lark_chat_id = lark_preflight[1] if lark_preflight is not None else None
    if lark_secret is not None:
        report.forbidden.append(lark_secret)

    with _entry['tempfile'].TemporaryDirectory(
        prefix="mobe-e2e-013-", dir=_entry['short_temp_root']()
    ) as temporary:
        root = _entry['Path'](temporary)
        cases = {
            harness: _entry['HarnessCase'](
                harness, f"e2e013-{harness}", nickname,
                _entry['program_folder'](root / "home", harness, f"e2e013-{harness}", root / "work" / harness),
                args, f"E2E013_{harness.upper()}_OK",
            )
            for harness, nickname, args in (
                ("claude", "e2e013c", ()), ("pi", "e2e013p", ("--approve",)), ("codex", "e2e013x", ()),
            )
        }
        for harness in ("claude", "pi"):
            _entry['git_workspace'](cases[harness].cwd)
        skill_token = _entry['write_probe_skill'](cases["pi"].cwd)

        _entry['write_channel_config'](
            root / "home",
            include_real_lark=lark_secret is not None,
            lark_chat_id=lark_chat_id,
            lark_secret=lark_secret,
        )
        daemon = _entry['IsolatedDaemon'](executable, root, "e2e013-node")
        daemon.allow_feishu_test_apps(_entry['Path'](_entry['__file__']).name)
        try:
            with _entry['model_under_test'](daemon, scripted=options.scripted_model) as model:
                _run_phases(_entry, daemon, root, report, cases, available, options, model, lark_chat_id, skill_token)
        except _entry['ModelPrerequisite'] as error:
            report.add("BLOCKED", "preflight.model", str(error))

    if report.secrets_clean():
        report.add("PASS", "no-secret-emitted", "no forbidden value in any line")
    else:
        report.add("FAIL", "no-secret-emitted", "a forbidden value escaped")
    return report.exit_code()
