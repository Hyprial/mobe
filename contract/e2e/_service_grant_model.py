# Decisions (D4 E2E-033 model branch, 2026-12-08):
# - The branch runs after the general phases on the same three logged-in roles.
#   Alice and Bob each get an isolated Magpie; Carol gets only the guard, so a
#   model grant reaching her by mistake cannot start a service.
# - Assertions follow the owner's 2026-12-07 boundary: the grant is the
#   authorization. Revocation and expiry are judged by Bob losing the model
#   (fresh turn refused, provider withdrawn, mapping gone), not by Magpie keys.
# - What revocation does to a stream already in flight is UNKNOWN (KP-223): the
#   phase records the outcome and timing and never turns it into PASS or FAIL.
# - The upstream key must not appear in mobe private state on any role, nor
#   anywhere under Bob's root; only Alice's own Magpie may hold it.
"""E2E-033 model branch: a model-gateway grant served through two isolated Magpies."""

from __future__ import annotations

import json
import stat
import sys
import time
from pathlib import Path
from secrets import token_hex
from typing import Any, Callable

_SIBLINGS = str(Path(__file__).resolve().parent)
if _SIBLINGS not in sys.path:
    sys.path.insert(0, _SIBLINGS)

from _daemon_runner import free_tcp_endpoint  # noqa: E402
from _model_gateway_fixture import (  # noqa: E402
    MODEL,
    SLOW_CHUNKS,
    SLOW_INTERVAL,
    UPSTREAM,
    IsolatedMagpie,
    StreamWatch,
    SyntheticUpstream,
    add_local_provider,
    admin_token,
    check_provider_shape,
    files_containing,
    gateway_states,
    guard_role,
    magpie_version,
    provider_id,
    proxy_v2_answer,
)
from _service_grant_fixture import ORG, elapsed_since, free_port_from_endpoint, probe_echo  # noqa: E402
from _service_grant_runtime import ScenarioFailure  # noqa: E402

WAIT_SECONDS = 75
EXPIRY_SECONDS = 90
LEDGER = Path("state") / "service-grants" / "gateway-ledger.json"
REQUIREMENTS = ("magpie", "modelGateways", "modelGrant", "modelProvider")


class ModelBranch:
    """Own the Magpies, the synthetic upstream and the model grant for one scenario."""

    def __init__(
        self, scenario: Any, binary: str | None, blocked: str | None,
        wait: Callable[..., Any], phase_failure: type[AssertionError],
    ) -> None:
        self.s = scenario
        self.binary = binary
        self.blocked = blocked
        self.wait = wait
        self.phase_failure = phase_failure
        self.upstream: SyntheticUpstream | None = None
        self.magpies: dict[str, IsolatedMagpie] = {}
        self.ports: dict[str, int] = {}
        self.gateways_ready = False
        self.model_port = 0
        self.grant_id = ""
        self.ident = ""
        self.model = ""
        self.mapping_port = 0
        self.token = ""
        self.evidence: dict[str, Any] = {"magpieUnderTest": "unavailable" if binary is None else "explicit"}
        if blocked is not None:
            self.evidence["blocked"] = blocked

    def phases(self) -> tuple[tuple[str, Callable[[], dict[str, Any]], tuple[str, ...]], ...]:
        return (
            ("11-model-gateways-and-upstream", self.phase_gateways, ("org", "magpie")),
            ("12-model-expose-and-grant", self.phase_grant, ("recipients", "modelGateways")),
            ("13-model-recipient-provider", self.phase_provider, ("modelGrant",)),
            ("14-model-turn-renew-no-plaintext", self.phase_turn, ("modelProvider",)),
            ("15-model-bob-restart-keeps-provider", self.phase_restart, ("modelProvider",)),
            ("16-model-revoke-withdraws", self.phase_revoke, ("modelProvider",)),
            ("17-model-expiry-withdraws", self.phase_expiry, ("recipients", "modelGateways", "modelAdmin")),
        )

    def ready(self, item: str) -> bool:
        return {
            "magpie": self.binary is not None,
            "modelGateways": self.gateways_ready,
            "modelGrant": bool(self.grant_id),
            "modelProvider": bool(self.model),
            "modelAdmin": bool(self.token),
        }[item]

    def last_upstream_call(self) -> dict[str, Any]:
        """The last chat call, ignoring model-list refreshes Magpie may make meanwhile."""

        assert self.upstream is not None
        posts = [call for call in self.upstream.calls if call["method"] == "POST"]
        return posts[-1] if posts else {}

    def guard(self, role: str, daemon: Any) -> None:
        """Pin every role's Magpie address and guard before its daemon first starts."""

        if self.binary is None:
            return
        self.ports[role] = free_port_from_endpoint(free_tcp_endpoint())
        guard_role(daemon.env, daemon.root, self.binary, self.ports[role])

    def phase_gateways(self) -> dict[str, Any]:
        """Start Alice's and Bob's Magpies and prove Alice serves the synthetic model locally."""

        assert self.binary is not None
        upstream = self.upstream = SyntheticUpstream()
        self.s.protected.add(upstream.key)
        version = magpie_version(self.binary, self.s.a.env)
        started = {}
        for role in ("a", "b"):
            daemon = self.s.daemons[role]
            magpie = self.magpies[role] = IsolatedMagpie(self.binary, daemon.env, daemon.root / "magpie-serve.log")
            started[role] = magpie.start()
        alice = self.magpies["a"]
        self.magpies["b"].behind = alice
        add_local_provider(alice, upstream.url, upstream.key)
        local = f"{UPSTREAM}/{MODEL}"
        if local not in alice.models():
            raise ScenarioFailure("Alice's Magpie does not list the synthetic model")
        nonce = token_hex(8)
        status, content = alice.chat(local, nonce)
        if status != 200 or content != f"e2e-033:{nonce}" or not self.last_upstream_call().get("authorized"):
            raise ScenarioFailure("Alice's local model turn did not reach the synthetic upstream")
        self._require_no_other_host()
        self.gateways_ready = True
        self.evidence.update(magpieVersion=version)
        return {
            "magpieVersion": version,
            "gateways": started,
            "aliceLocalModel": local,
            "aliceLocalTurn": True,
            "proxyV2AnswerFromAliceMagpie": proxy_v2_answer(alice.port),
        }

    def _follow_mapping(self, port: int) -> dict[str, Any]:
        """Expect the mapping's new port and wait until Bob's provider points there."""

        bob = self.magpies["b"]
        self.mapping_port = port
        bob.expect(self.ident, port)
        return self.wait(
            "Bob's provider follows the mapping",
            lambda: bob.providers(self.token).get(self.ident),
            lambda value: isinstance(value, dict) and value.get("chat") == f"http://127.0.0.1:{port}/v1",
            timeout=WAIT_SECONDS,
        )

    def _require_no_other_host(self) -> None:
        asked = sorted({host for magpie in self.magpies.values() for host in magpie.unexpected_hosts()})
        if asked:
            raise ScenarioFailure("a Magpie asked for another host: " + ", ".join(asked))

    def phase_grant(self) -> dict[str, Any]:
        """Expose Alice's Magpie as a model gateway and grant it to Bob's exact device."""

        alice = self.magpies["a"]
        self.model_port = free_port_from_endpoint(free_tcp_endpoint())
        self.s.a.command(
            "org", "service", "expose", str(self.model_port), "--target", f"tcp:127.0.0.1:{alice.port}",
            "--proxy-protocol", "none", "--kind", "model-gateway", "--json",
        )
        rows = self.s.a.command("org", "service", "exposures", "--json").get("exposures", [])
        row = next((item for item in rows if item.get("port") == self.model_port), None)
        if row is None or row.get("kind") != "model-gateway" or row.get("proxyProtocol") != "none":
            raise ScenarioFailure("the model-gateway exposure is not listed with its kind")
        granted = self.s.a.command(
            "org", "service", "grant", str(self.model_port), "--org", ORG, "--device", self.s._device_target("b"),
            "--name", "model-bob", "--protocol", "http", "--json", timeout=45,
        )
        grant = granted.get("grant", {})
        service = grant.get("service") if isinstance(grant.get("service"), dict) else {}
        if not isinstance(grant.get("grantId"), str) or service.get("kind") != "model-gateway":
            raise ScenarioFailure("the model grant does not record the model-gateway kind")
        if grant.get("hasCredential") is True:
            raise ScenarioFailure("the model grant carries a credential")
        self.grant_id = grant["grantId"]
        return {"grantId": self.grant_id, "kind": "model-gateway", "proxyProtocol": "none", "hasCredential": False}

    def phase_provider(self) -> dict[str, Any]:
        """Bob receives the grant without a Key and his daemon manages one key-less provider."""

        received = self.wait(
            "Bob effective model grant without a Key",
            lambda: self.s._received(self.s.b, self.grant_id),
            lambda value: isinstance(value, dict) and value.get("effective") is True
            and value.get("keyStored") is False and value.get("entryId") is None
            and (value.get("service") or {}).get("kind") == "model-gateway",
            timeout=WAIT_SECONDS,
        )
        carol = self.s._received(self.s.c, self.grant_id)
        self.mapping_port = self.s._connect(self.s.b, "model-bob")
        grantor = self.s.devices["a"].owner
        self.ident = provider_id(ORG, grantor, self.grant_id)
        bob = self.magpies["b"]
        models = self.wait(
            "Bob's Magpie lists the granted model",
            bob.models,
            lambda ids: any(model.startswith(self.ident + "/") for model in ids),
            timeout=WAIT_SECONDS,
        )
        self.token = admin_token(self.s.b.root)
        self.s.protected.add(self.token)
        try:
            states = self.wait(
                "Bob's gateway records readiness for the granted provider",
                lambda: gateway_states(self.s.b, ORG, grantor, self.grant_id),
                lambda events: "ready" in events,
                timeout=WAIT_SECONDS,
            )
        except ScenarioFailure as error:
            raise self.phase_failure(
                str(error), {"gatewayStates": gateway_states(self.s.b, ORG, grantor, self.grant_id)}
            ) from error
        provider = bob.providers(self.token).get(self.ident) or {}
        checks = check_provider_shape(bob, provider, self.ident, self.mapping_port)
        ledger = self.s.b.root / LEDGER
        recorded = [ORG, grantor, self.grant_id] in json.loads(ledger.read_text(encoding="utf-8")).get("owned", [])
        mode = stat.S_IMODE(ledger.stat().st_mode)
        bob.expect(self.ident, self.mapping_port)
        candidates = [model for model in models if model.startswith(self.ident + "/")]
        data = {
            "receivedKind": "model-gateway",
            "keyStored": received.get("keyStored"),
            "carolReceived": carol is not None,
            "providerId": self.ident,
            "providerChecks": checks,
            "grantedModels": [model.removeprefix(self.ident) for model in candidates],
            "gatewayStates": states,
            "ledgerRecordsOrigin": recorded,
            "ledgerMode": oct(mode),
        }
        if not all(checks.values()) or "ready" not in states or not recorded or mode != 0o600 or carol is not None:
            raise self.phase_failure("the managed provider does not match the grant", data)
        self.model = f"{self.ident}/{UPSTREAM}/{MODEL}" if f"{self.ident}/{UPSTREAM}/{MODEL}" in candidates else candidates[0]
        data["modelId"] = self.model.removeprefix(self.ident)
        return data

    def phase_turn(self) -> dict[str, Any]:
        """A model turn on Bob reaches the upstream through Alice; renewal keeps it; no key leaks."""

        assert self.upstream is not None
        bob = self.magpies["b"]
        nonce = token_hex(8)
        status, content = bob.chat(self.model, nonce)
        call = self.last_upstream_call()
        if status != 200 or content != f"e2e-033:{nonce}" or call.get("model") != MODEL or not call.get("authorized"):
            raise ScenarioFailure("Bob's model turn did not come back from the synthetic upstream")
        stream = StreamWatch(bob, self.model, "fast")
        stream.join(30)
        renewed = self.s.a.command(
            "org", "service", "grant", str(self.model_port), "--org", ORG, "--device", self.s._device_target("b"),
            "--name", "model-bob", "--protocol", "http", "--json", timeout=45,
        )
        if renewed.get("updated") is not True or renewed.get("grant", {}).get("grantId") != self.grant_id:
            raise ScenarioFailure("renewing the model grant did not keep its id")
        row = self.s._service_row(self.s.b, "model-bob")
        if row is not None and row["localPort"] != self.mapping_port:
            self._follow_mapping(row["localPort"])
        after = token_hex(8)
        renewed_status, renewed_content = bob.chat(self.model, after)
        providers = [ident for ident in bob.providers(self.token) if ident.startswith("mobe-grant-")]
        self._require_no_other_host()
        exposed = {role: self.s.daemons[role].root for role in ("a", "b", "c")}
        leaks = {
            role: files_containing(root / "home", self.upstream.key) + files_containing(root / "state", self.upstream.key)
            for role, root in exposed.items()
        }
        leaks["b-anywhere"] = files_containing(exposed["b"], self.upstream.key)
        data = {
            "bobTurn": True,
            "upstreamSawModel": MODEL,
            "upstreamCallAuthorizedByAlice": True,
            "streamOutcome": stream.outcome,
            "renewedSameGrant": True,
            "turnAfterRenewal": renewed_status == 200 and renewed_content == f"e2e-033:{after}",
            "managedProviders": len(providers),
            "upstreamKeyFiles": leaks,
        }
        if (
            stream.outcome != "completed" or not data["turnAfterRenewal"] or providers != [self.ident]
            or any(leaks.values())
        ):
            raise self.phase_failure("model turn, renewal or plaintext checks failed", data)
        return data

    def phase_restart(self) -> dict[str, Any]:
        """Bob's provider stays while his daemon is down and is the same one after it returns."""

        bob = self.magpies["b"]
        self.s.b.stop()
        self.s.b.wait_stopped()
        kept = self.ident in bob.providers(self.token)
        down_status, _ = bob.chat(self.model, "while-stopped", timeout=20)
        self.s._start_role("b")
        try:
            row = self.wait(
                "Bob's model mapping after restart without connect",
                lambda: self.s._service_row(self.s.b, "model-bob"),
                lambda value: isinstance(value, dict) and value.get("state") == "listening",
                timeout=WAIT_SECONDS,
            )
            restored = True
            port = row["localPort"]
        except AssertionError:
            restored = False
            port = self.s._connect(self.s.b, "model-bob")
        provider = self._follow_mapping(port)
        managed = [ident for ident in bob.providers(self.token) if ident.startswith("mobe-grant-")]
        nonce = token_hex(8)
        status, content = bob.chat(self.model, nonce)
        data = {
            "providerKeptWhileDaemonStopped": kept,
            "turnWhileDaemonStoppedStatus": down_status,
            "mappingRestoredWithoutConnect": restored,
            "sameProviderId": provider.get("name") == self.ident,
            "managedProviders": len(managed),
            "turnAfterRestart": status == 200 and content == f"e2e-033:{nonce}",
        }
        if not kept or managed != [self.ident] or not data["turnAfterRestart"]:
            raise self.phase_failure("restart did not keep exactly the same working provider", data)
        return data

    def phase_revoke(self) -> dict[str, Any]:
        """Revoke and measure Bob losing the model; record what happens to a stream in flight."""

        assert self.upstream is not None
        bob = self.magpies["b"]
        grantor = self.s.devices["a"].owner
        held = StreamWatch(bob, self.model, f"slow:{token_hex(4)}")
        self.wait("held model stream started", lambda: held.chunks, lambda count: count >= 2, timeout=30)
        echo_row = self.s._service_row(self.s.b, "echo-restart")
        started = time.monotonic()
        revoked = self.s.a.command("org", "service", "revoke", self.grant_id, "--org", ORG, "--json")
        if revoked.get("revoked") is not True:
            raise ScenarioFailure("model grant revoke returned false")
        bob.allow_absent(self.ident)
        timings: dict[str, Any] = {}
        errors = []
        checks = (
            ("freshTurnRefusedSeconds", lambda: bob.chat(self.model, "after-revoke", timeout=15)[0] != 200),
            ("providerWithdrawnSeconds", lambda: self.ident not in bob.providers(self.token)),
            ("modelUnlistedSeconds", lambda: not any(m.startswith(self.ident + "/") for m in bob.models())),
            ("removedStateSeconds", lambda: "removed" in gateway_states(self.s.b, ORG, grantor, self.grant_id)),
            ("ledgerReleasedSeconds", lambda: [ORG, grantor, self.grant_id] not in json.loads(
                (self.s.b.root / LEDGER).read_text(encoding="utf-8")).get("owned", [])),
            ("mappingRemovedSeconds", lambda: self.s._service_row(self.s.b, "model-bob") is None),
        )
        for label, probe in checks:
            try:
                self.wait(label, probe, lambda value: value is True, timeout=WAIT_SECONDS)
                timings[label] = elapsed_since(started)
            except AssertionError as error:
                errors.append(str(error))
        held.join(SLOW_CHUNKS * SLOW_INTERVAL + 15)
        timings["heldStreamAfterRevoke"] = {
            "outcome": held.outcome,
            "chunks": held.chunks,
            "endedSecondsAfterRevoke": None if held.ended_at is None else round(held.ended_at - started, 3),
            "judgement": "recorded only; UNKNOWN by decision (KP-223)",
        }
        if echo_row is None:
            timings["generalServiceAfterRevoke"] = "not available: phase 10 left no echo-restart mapping"
        else:
            timings["generalServiceAfterRevoke"] = probe_echo(echo_row["localPort"], b"e2e-033-after-model-revoke")
            if timings["generalServiceAfterRevoke"] != "echo":
                errors.append("the general echo service stopped answering after the model revoke")
        if errors:
            raise self.phase_failure("model withdrawal checks failed", {**timings, "checks": errors})
        self.model = ""
        return timings

    def phase_expiry(self) -> dict[str, Any]:
        """A grant with an expiry serves until it expires, then Bob loses the model."""

        bob = self.magpies["b"]
        grantor = self.s.devices["a"].owner
        expires = int(time.time() * 1000) + EXPIRY_SECONDS * 1000
        granted = self.s.a.command(
            "org", "service", "grant", str(self.model_port), "--org", ORG, "--device", self.s._device_target("b"),
            "--name", "model-expiry", "--protocol", "http", "--expires-at-ms", str(expires), "--json", timeout=45,
        )
        grant_id = granted.get("grant", {}).get("grantId")
        if not isinstance(grant_id, str):
            raise ScenarioFailure("expiring model grant returned no id")
        ident = provider_id(ORG, grantor, grant_id)
        self.wait(
            "Bob receives the expiring model grant",
            lambda: self.s._received(self.s.b, grant_id),
            lambda value: isinstance(value, dict) and value.get("effective") is True,
            timeout=WAIT_SECONDS,
        )
        bob.expect(ident, self.s._connect(self.s.b, "model-expiry"))
        model = self.wait(
            "Bob's Magpie lists the expiring grant's model",
            lambda: next((m for m in bob.models() if m.startswith(ident + "/")), None),
            lambda value: isinstance(value, str),
            timeout=WAIT_SECONDS,
        )
        nonce = token_hex(8)
        status, content = bob.chat(model, nonce)
        if status != 200 or content != f"e2e-033:{nonce}":
            raise ScenarioFailure("the expiring grant did not serve a model turn before expiry")
        remaining = expires / 1000 - time.time()
        self.wait(
            "Bob's provider withdrawn after expiry",
            lambda: ident not in bob.providers(self.token) and time.time() * 1000 >= expires,
            lambda value: value is True,
            timeout=max(remaining, 0) + WAIT_SECONDS,
        )
        withdrawn_after = round(time.time() - expires / 1000, 3)
        bob.allow_absent(ident)
        refused = bob.chat(model, "after-expiry", timeout=15)[0]
        states = gateway_states(self.s.b, ORG, grantor, grant_id)
        self._require_no_other_host()
        data = {
            "grantId": grant_id,
            "turnBeforeExpiry": True,
            "withdrawnSecondsAfterExpiry": withdrawn_after,
            "turnAfterExpiryStatus": refused,
            "gatewayStates": states,
        }
        if refused == 200 or "removed" not in states:
            raise self.phase_failure("expiry did not withdraw the model", data)
        return data

    def close(self) -> list[str]:
        """Stop the Magpies and the upstream; return the roles whose Magpie stop is unconfirmed."""

        failed = []
        for role, magpie in self.magpies.items():
            try:
                magpie.stop()
            except Exception:
                failed.append(role)
        if self.upstream is not None:
            self.upstream.close()
        return failed

    def diagnostics(self) -> dict[str, Any]:
        """Counts of gateway state lines per role; no Magpie or daemon log content."""

        result = {}
        for role, daemon in self.s.daemons.items():
            path = daemon.root / "state" / "logs" / "daemon.jsonl"
            try:
                lines = path.read_text(encoding="utf-8").splitlines()
            except OSError:
                lines = []
            result[role] = sum('"service.grant.gateway.state"' in line for line in lines)
        return result
