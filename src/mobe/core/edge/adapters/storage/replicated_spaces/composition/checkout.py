# Decision record (phase D, package D4b, 2026-11-25): a checkout first checks
# for a startup refusal through the facade (design §2.7) before opening a
# checkout directory. An unknown space still answers ``checkout-io`` from
# the checkout authority (reported as a design issue in the D4b report).
#
# Issue #2371: requests to turn one space's checkout on or off run in the order
# they arrive, so the last one decides.  A request waits on its caller's thread,
# never on one of the few lifecycle workers.  It gives up after
# CHECKOUT_SWITCH_WAIT_SECONDS, which is shorter than the time a client waits for
# an answer, and a request that gave up never runs later.  When turning a
# checkout off fails, for example because Windows keeps an open file, it is
# turned on again and stays in the configuration, also when that fails too.  The
# configuration changes only after the directory is gone, so a daemon that is
# killed in between turns the checkout on again and completes it.
from __future__ import annotations


import json
import time




from mobe.core.edge.adapters.storage.replicated_spaces.api  import OrgFsError


from mobe.core.edge.adapters.storage.replicated_spaces.projection.checkout_authority  import CheckoutAuthority
from mobe.core.edge.adapters.storage.replicated_spaces.state import is_space_directory_name


from mobe.core.edge.adapters.storage.replicated_spaces.composition.vocabulary import _CheckoutSpace, _CheckoutTicket

CHECKOUT_SWITCH_WAIT_SECONDS = 10.0


class RuntimeCheckout:
    """Responsibility methods on the sole OrgFsRuntime state host.

    This class never constructs, copies, or persists an independent host.
    """


    def _write_checkout_config(self, space_ids: frozenset[str] | None = None) -> None:
        with self._checkout_config_lock:
            with self._checkout_lock:
                spaces = sorted(self._checkouts if space_ids is None else space_ids)
            self._checkout_config.parent.mkdir(parents=True, exist_ok=True)
            temporary = self._checkout_config.with_suffix(".tmp")
            temporary.write_text(
                json.dumps(
                    {"schemaVersion": 1, "spaces": spaces},
                    separators=(",", ":"),
                    sort_keys=True,
                ),
                encoding="utf-8",
            )
            temporary.replace(self._checkout_config)


    def _saved_checkout_ids(self) -> frozenset[str]:
        try:
            spaces = json.loads(self._checkout_config.read_text(encoding="utf-8"))["spaces"]
            return frozenset(item for item in spaces if isinstance(item, str) and is_space_directory_name(item))
        except (OSError, ValueError, KeyError, TypeError):
            return frozenset()

    def _restore_checkouts(self) -> None:
        try:
            value = json.loads(self._checkout_config.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return
        except (OSError, json.JSONDecodeError) as exc:
            if self.logger is not None:
                self.logger("warn", "orgfs.checkout.restore-failed", detail=str(exc))
            return
        spaces = value.get("spaces") if isinstance(value, dict) else None
        if not isinstance(spaces, list):
            return
        for space_id in spaces:
            if not isinstance(space_id, str) or space_id not in self.stores:
                continue
            try:
                self._set_checkout(space_id, True, persist=False)
            except Exception as exc:
                if self.logger is not None:
                    self.logger(
                        "warn",
                        "orgfs.checkout.restore-failed",
                        spaceId=space_id,
                        detail=str(exc),
                    )


    def _retry_deferred_checkouts(self) -> None:
        """Maintenance hook: ask each checkout for the paths it had to defer."""

        with self._checkout_lock:
            checkouts = tuple(self._checkouts.values())
        for checkout in checkouts:
            checkout.request_retry()


    def _set_checkout(
        self, space_id: str, enabled: bool, *, persist: bool
    ) -> dict[str, object]:
        root = self.state_dir / "orgfs" / "spaces" / space_id / "checkout"
        with self._checkout_lock:
            if self._checkout_closing:
                raise OrgFsError("unavailable", {"message": "checkouts are closing"})
            authority = self._checkouts.get(space_id)
            was_on = authority is not None
            if authority is None:
                authority = CheckoutAuthority(
                    self.facade, self.blobs, space_id, root,
                    actor_host=self._actor_hosts.host,
                    logger=self.logger,
                )
                if enabled:
                    self._checkouts[space_id] = authority
        try:
            if enabled:
                authority.enable()
            else:
                authority.disable()
        except Exception as error:
            if not was_on:
                self._drop_checkout(space_id, authority)
            if enabled:
                raise
            raise self._not_removed(authority, error, was_on=was_on) from error
        if not enabled:
            self._drop_checkout(space_id, authority)
        if persist:
            self._write_checkout_config()
        return {"spaceId": space_id, "enabled": enabled, "path": str(root)}


    def _drop_checkout(self, space_id: str, authority: CheckoutAuthority) -> None:
        with self._checkout_lock:
            if self._checkouts.get(space_id) is authority:
                self._checkouts.pop(space_id, None)
        authority.close(timeout=5.0)


    def _not_removed(
        self, authority: CheckoutAuthority, error: Exception, *, was_on: bool
    ) -> OrgFsError:
        """Turn a checkout that could not be removed on again and say where it stands."""

        state = ""
        if was_on:
            state = ", so the checkout is still on"
            try:
                authority.enable()
            except Exception as exc:
                state += f" but may be incomplete ({getattr(exc, 'message', exc)})"
        return OrgFsError(
            "checkout-io",
            {
                "message": (
                    f"The checkout directory could not be removed{state}. Another program may"
                    " have a file in it open. Close that program, then turn the checkout off"
                    f" again. ({getattr(error, 'message', error)})"
                )
            },
        )


    def checkout(self, space_id: str, enabled: bool) -> dict[str, object]:
        """Turn the checkout on or off after the requests that came before."""

        ticket = _CheckoutTicket(time.monotonic() + CHECKOUT_SWITCH_WAIT_SECONDS)
        with self._checkout_idle:
            queue = self._checkout_queues.setdefault(space_id, [])
            queue.append(ticket)
            self._checkout_idle.wait_for(
                lambda: self._checkout_closing or queue[0] is ticket,
                timeout=CHECKOUT_SWITCH_WAIT_SECONDS,
            )
            if queue[0] is not ticket and not self._checkout_closing:
                self._leave_checkout_queue(space_id, ticket)
                raise self._checkout_expired()
        try:
            return self._ask_lifecycle(_CheckoutSpace(space_id, bool(enabled), ticket))  # type: ignore[return-value]
        finally:
            with self._checkout_idle:
                if not ticket.running:
                    self._leave_checkout_queue(space_id, ticket)


    def _leave_checkout_queue(self, space_id: str, ticket: _CheckoutTicket) -> None:
        queue = self._checkout_queues.get(space_id, [])
        if ticket in queue:
            queue.remove(ticket)
        if not queue:
            self._checkout_queues.pop(space_id, None)
        self._checkout_idle.notify_all()


    @staticmethod
    def _checkout_expired() -> OrgFsError:
        return OrgFsError(
            "unavailable",
            {
                "message": (
                    "An earlier request to turn this checkout on or off is still running."
                    " Nothing was changed by this request; try again later."
                ),
                "budgetSeconds": CHECKOUT_SWITCH_WAIT_SECONDS,
            },
        )


    def _checkout_sync(
        self, space_id: str, enabled: bool, ticket: _CheckoutTicket | None = None
    ) -> dict[str, object]:
        self.facade._raise_space_refusal(space_id)
        if ticket is None:
            return self._set_checkout(space_id, bool(enabled), persist=True)
        with self._checkout_idle:
            waiting = ticket in self._checkout_queues.get(space_id, ())
            if not waiting or time.monotonic() >= ticket.deadline:
                raise self._checkout_expired()
            ticket.running = True
        try:
            return self._set_checkout(space_id, bool(enabled), persist=True)
        finally:
            with self._checkout_idle:
                self._leave_checkout_queue(space_id, ticket)
