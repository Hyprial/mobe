"""T11 at run time: who opens the login credential in a real daemon.

Decision (t1rd, 2026-12-24): the owner ruled on 2026-11-18 that the daemon
performs the login itself, so it does open ``secrets/login.json``. It may do so
only through ``read_login_generation`` and ``IdentityCredentialService``, and
neither may hand out the contents. The daemon here is the real one in a private
home; the issuer is the in-repo fake on loopback. The recorder does not see
opens made by native code or by child processes.

``with_access_token`` lends the token to its action through a function. The test
shows that ordinary actions, their results and their errors do not carry it. An
action that inspects that function's closure can still reach it, so its callers
are a fixed list in ``test_checker.py``.
"""

from __future__ import annotations

import json
import sys
import time
import traceback
from pathlib import Path

import pytest

from mobe.core.app.configuration.network_profile import issuer_transport
from mobe.core.domain.cells.kinds.user.onboarding.service import IdentityCredentialService
from mobe.identity import HomeBinding, normalize_issuer, write_settings_identity
from tests.fixtures.network.fake_oidc import FakeOidcConfig, fake_oidc
from tests.integration.cli.isolated_daemon import environment, ipc, start_daemon

from ..support import _SRC_ROOT, _seed_credential

ENTRY = Path(__file__).with_name("daemon_entry.py")
USER_ID = "13ab67c4-de53-4d3e-a3c1-98d46be110fc"
OWNER = "fence-owner"
SEEDED = "sentinel-refresh-seeded"
SENTINELS = (SEEDED, "sentinel-refresh-issued", "sentinel-refresh-rotated", "sentinel-access", "sentinel-id")
GENERATION = "mobe.core.domain.cells.kinds.user.onboarding.credentials.credential_store:read_login_generation"
CREDENTIAL_STORE = "mobe.core.domain.cells.kinds.user.onboarding.credentials."
SERVICE = "mobe.core.domain.cells.kinds.user.onboarding.service:IdentityCredentialService."
FILE_WRITER = "mobe.kernel.impl.configuration.persistent_config:atomic_json_write"
THIRD_PARTY = "__main__:open_as_a_third_party"


def _issuer(**options: object) -> FakeOidcConfig:
    return FakeOidcConfig(
        sub=USER_ID,
        preferred_username=OWNER,
        refresh_token=SENTINELS[1],
        rotated_refresh_token=SENTINELS[2],
        access_token=SENTINELS[3],
        id_token=SENTINELS[4],
        **options,
    )


def _named_entry(stack: list[str]) -> bool:
    """Whether the code that asked for the open is a named entry, not merely below one."""

    for frame in stack:
        if frame == GENERATION or frame.startswith(SERVICE):
            return True
        module = frame.partition(":")[0]
        if frame == FILE_WRITER:
            continue
        if module.partition(".")[0] not in sys.stdlib_module_names and not module.startswith(CREDENTIAL_STORE):
            return False
    return False


def _leaks(text: str) -> list[str]:
    return [value for value in SENTINELS if value in text]


@pytest.mark.parametrize("outcome,state", (("success", "authenticated"), ("denied", "unknown")))
def test_only_the_two_named_entries_open_the_credential_and_nothing_leaks(
    tmp_path: Path, outcome: str, state: str
) -> None:
    config = _issuer(outcome=outcome)
    record, probe, home = tmp_path / "opens.jsonl", tmp_path / "probe", tmp_path / "home"
    answers: list[dict] = []
    with fake_oidc(config) as issuer:
        env = environment(tmp_path)
        for name in ("MOBE_OWNER", "MOBE_USER_ID"):
            env.pop(name, None)
        env.update(
            PYTHONPATH=str(_SRC_ROOT),
            MOBE_SERVICE_AUTOINSTALL="0",
            FENCE_RECORD=str(record),
            FENCE_PROBE=str(probe),
            FENCE_ISSUER=issuer.issuer,
            FENCE_CLIENT_ID=config.client_id,
        )
        write_settings_identity(
            OWNER,
            mode="oidc",
            issuer=issuer.issuer,
            user_id=USER_ID,
            username=OWNER,
            home_account=HomeBinding(issuer=normalize_issuer(issuer.issuer), user_id=USER_ID, owner=OWNER),
            environ={},
            mobe_home=home,
        )
        (home / "secrets").mkdir(mode=0o700)
        credential = _seed_credential(home, issuer.issuer, refresh_token=SEEDED, identity_generation=3)
        process, log = start_daemon(tmp_path, env, cli_entrypoint=(str(ENTRY),))
        socket_path = Path(env["HARNESS_STATE_DIR"]) / "daemon.sock"

        def call(method: str, params: dict) -> dict:
            answers.append(ipc(socket_path, method, params))
            return answers[-1].get("result", {})

        try:
            assert call("onboarding.status", {})["authenticated"] is True
            begun = call("auth.relogin", {"operationKey": "fence-relogin-key-0001", "until": "serving"})
            deadline = time.monotonic() + 60
            while time.monotonic() < deadline:
                operation = call("auth.operation.get", {"operationId": begun["operationId"]})["operation"]
                if operation["state"] != "pending":
                    break
                time.sleep(0.2)
            probe.touch()
            while not probe.with_name("probe.done").exists():
                assert time.monotonic() < deadline + 30, "the probe thread did not run"
                time.sleep(0.05)
        finally:
            process.terminate()
            process.wait(timeout=60)
            log.close()

    assert operation["state"] == state, operation
    if outcome == "denied":
        assert operation["completion"]["failure"]["code"] == "ACCESS_DENIED"
    opens = [json.loads(line) for line in record.read_text(encoding="utf-8").splitlines()]
    unnamed = [entry["stack"] for entry in opens if not _named_entry(entry["stack"])]
    assert [stack[0] for stack in unnamed] == [THIRD_PARTY]
    frames = {frame for entry in opens for frame in entry["stack"]}
    assert GENERATION in frames
    assert any(frame.startswith(SERVICE) for frame in frames) is (outcome == "success")

    stored = _leaks(credential.read_text(encoding="utf-8"))
    assert stored == ([SENTINELS[1]] if outcome == "success" else [SEEDED])
    assert _leaks(json.dumps(answers)) == []
    leaked = {
        path.relative_to(tmp_path).as_posix(): found
        for path in tmp_path.rglob("*")
        if path.is_file() and path != credential
        if (found := _leaks(path.read_bytes().decode("latin-1")))
    }
    assert leaked == {}


def test_an_open_made_by_an_action_is_not_a_named_entry() -> None:
    service = f"{SERVICE}with_access_token"
    assert _named_entry(["pathlib:Path.open", f"{CREDENTIAL_STORE}credential_store:read_login_credential", service])
    assert _named_entry([FILE_WRITER, service])
    assert not _named_entry([FILE_WRITER, "mobe.core.app.user_key.issuer.bridge:action", service])
    assert not _named_entry(["mobe.core.app.user_key.issuer.bridge:action", f"{service}.<locals>.run", service])
    assert not _named_entry(["pathlib:Path.open", "__main__:action", service])


def test_a_borrowed_access_token_stays_out_of_the_result_and_of_every_error(tmp_path: Path) -> None:
    home = tmp_path / "home"
    (home / "secrets").mkdir(parents=True, mode=0o700)
    config = _issuer()
    results: list[object] = []
    errors: list[str] = []
    with fake_oidc(config) as issuer:
        credential = _seed_credential(home, issuer.issuer, refresh_token=SENTINELS[1])

        def answer(post_json, _get_json):
            return post_json(f"{issuer.issuer}/not-an-endpoint", {"deviceUid": "d"})

        def other_origin(post_json, _get_json):
            return post_json("https://issuer.example/challenge", {})

        def missing_document(_post_json, get_json):
            return get_json(f"{issuer.issuer}/not-an-endpoint")

        for action in (answer, other_origin, missing_document):
            try:
                results.append(
                    IdentityCredentialService().with_access_token(
                        home,
                        issuer=issuer.issuer,
                        client_id=config.client_id,
                        transport=issuer_transport({}),
                        action=action,
                    )
                )
            except Exception as error:
                errors.append("".join(traceback.format_exception(error)) + repr(vars(error)))
        sent = [str(vars(request)) for request in issuer.records]
    assert len(results) + len(errors) == 3 and len(errors) >= 2
    assert any(SENTINELS[3] in request for request in sent), "the action did borrow the token"
    assert _leaks(credential.read_text(encoding="utf-8"))
    assert _leaks(repr(results)) == []
    assert _leaks("\n".join(errors)) == []
