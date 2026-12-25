"""Compose the local operator's org mailbox operations with the bound daemon home.

Decision (2026-12-10, org.request time budget): the time budget of one
``org.request`` is derived here, where the request enters the daemon, and is
not written down in the requester.

* The budget starts when ``request`` is entered and lasts the method's
  declared ``call_timeout_seconds`` minus the margin in ``budget.py``.  Every
  external step receives the smaller of its own cap and what remains of that
  budget, so the daemon answers before the caller's transport deadline, which
  is the declared deadline itself for HTTP and GUI callers.
* The step caps come from ``step_caps`` at the time of the call, so a profile
  can raise one step through the environment without a restart.  An unusable
  override is answered before anything is sent.
* The requester's mailbox is kept per login session instead of being rebuilt
  on every call.  ``OrgRequestMailboxService`` reuses one home's access token
  inside the credential layer, keyed by ``(issuer, uid, owner, generation)``
  and rechecked against the home before and after each request, so two calls
  of the same login spend one token refresh and no second discovery.  A new
  login gets another key and therefore another mailbox; the old one is never
  used again.  This is the whole cache: no token, discovery document or
  endpoint reaches this module or outlives the process.
* Background login discovery supplies its captured principal through the
  optional internal ``bound_principal`` argument. The current principal must
  match it before requester construction and on every later credential check.
  Public callers omit the argument and keep the existing per-call binding.
* A stopping daemon refuses the request before any mailbox or sidecar send.
"""

from mobe.core.app.identity.org_join import current_principal, serving_principal
from mobe.core.domain.cells.kinds.org.interface import (
    CallBudget, MailboxCapacityReached, MailboxCreationThrottled,
    MailboxRequester, NotLoggedIn, PrincipalMismatch, RequestMailboxPorts,
    call_budget_seconds, org_accept_requests, step_caps,
)
from mobe.core.domain.cells.kinds.org.network.request.operations import (
    authority_service_for_app,
    claim_and_create_default_org,
    ipc_org_address,
    ipc_org_mailbox_ensure,
    ipc_org_mailbox_locator,
    ipc_org_request_policy_set,
    join_approved_request,
    org_credential_issuer_for_app,
    still_named,
)
from mobe.core.domain.cells.kinds.user.interface import (
    MailboxConflict, MailboxPrincipal, MailboxRateLimited, OrgRequestMailboxPort,
)
from mobe.kernel import DaemonRequestError, ipc_errors
from threading import Lock
import time

from .org_registry import OrgRegistryLifecycle


class _AuthorityMailbox:
    """Translate only definite create refusals at the issuer boundary."""

    def __init__(self, mailbox: OrgRequestMailboxPort) -> None:
        self._mailbox = mailbox

    def create_mailbox(self, org_id: str, *, timeout: float | None = None):
        try:
            if timeout is None:
                return self._mailbox.create_mailbox(org_id)
            return self._mailbox.create_mailbox(org_id, timeout=timeout)
        except MailboxConflict as error:
            if error.status_code != 409 or error.remote_error != "mailbox_limit_reached":
                raise
            raise MailboxCapacityReached() from None
        except MailboxRateLimited as error:
            raise MailboxCreationThrottled(error.retry_after_ms or 5000) from None

    def lookup_mailbox_for_org(self, org_id):
        return self._mailbox.lookup_mailbox_for_org(org_id)

    def local_mailboxes(self):
        return self._mailbox.local_mailboxes()

    def holds_mailbox(self, mailbox_id):
        return self._mailbox.holds_mailbox(mailbox_id)

    def forget_mailbox_capability(self, mailbox_id):
        return self._mailbox.forget_mailbox_capability(mailbox_id)

    def list_requests(self, mailbox_id, **options):
        return self._mailbox.list_requests(mailbox_id, **options)

    def post_request(self, mailbox_id, **options):
        return self._mailbox.post_request(mailbox_id, **options)

    def reply_request(self, mailbox_id, request_id, **options):
        return self._mailbox.reply_request(mailbox_id, request_id, **options)

    def close_mailbox(self, mailbox_id, **options):
        return self._mailbox.close_mailbox(mailbox_id, **options)


class OrgRequestAdmission:
    def __init__(self, app, mailbox_factory, verifier, *, registry_claim_factory=None):
        self.app = app
        self._mailbox_factory = mailbox_factory
        self._registry_claim_factory = registry_claim_factory
        self.registry_lifecycle = OrgRegistryLifecycle(self) if registry_claim_factory else None
        self._registry_policy_lock = Lock()
        self._request_mailboxes: dict[tuple, object] = {}
        self._registry_claims: dict[tuple, object] = {}
        self.authority_ports = RequestMailboxPorts(
            mailbox=_AuthorityMailbox(mailbox_factory(app.mobe_home, self.principal)),
            verifier=verifier, issuer=org_credential_issuer_for_app(app, seat_version=self.seat_version), precheck=self,
            deployed_issuer=lambda: app.user_issuer,
            seat_version=self.seat_version,
            still_named=lambda space_id, mailbox_id: still_named(app, space_id, mailbox_id),
            record_account=self._record_account, seal=self._seal,
        )

    def authority_service(self):
        return authority_service_for_app(self.app)

    def seat_version(self, **fields):
        from mobe.core.app.application.netendpoints.org_admission import _AdmitFailure
        from mobe.core.app.application.netendpoints.reconciliation.seats import verified_seat_version

        try:
            return "", verified_seat_version(self.app, **fields)
        except _AdmitFailure as error:
            return error.code, None
        except (OSError, ValueError):
            return "AUTHORITY_UNREACHABLE", None

    def _record_account(self, **fields):
        from mobe.core.app.application.netendpoints.reconciliation.account_records import record_account

        return record_account(self.app, **fields)

    def _seal(self, **fields):
        return self.app._forwarding_supervisor.mailbox_seal(**fields)

    def precheck_admission(self, *, org, space_id, tailnet_id, owner, verified_sub):
        from mobe.core.app.application.netendpoints.org_admission import precheck_org_member_admission

        return precheck_org_member_admission(
            self.app, space_id=space_id, tailnet_id=tailnet_id, owner=owner, verified_sub=verified_sub,
        )

    def principal(self):
        app = self.app
        try:
            login = current_principal(app.mobe_home)
            serving = serving_principal(app.mobe_home, owner=app.owner, user_id=app.user_id)
        except NotLoggedIn:
            raise DaemonRequestError(ipc_errors.IDENTITY_UNBOUND, "sign in before requesting membership") from None
        except PrincipalMismatch:
            raise DaemonRequestError(ipc_errors.IDENTITY_CONFLICT, "the home identity changed") from None
        if login != serving or login.issuer != app.user_issuer or not login.generation:
            raise DaemonRequestError(ipc_errors.IDENTITY_CONFLICT, "the home identity changed")
        return MailboxPrincipal(login.issuer, app.user_id, app.owner, login.generation)

    def address(self, org):
        return ipc_org_address(self.app, {"org": org})

    def locator(self, org):
        payload = ipc_org_mailbox_locator(self.app, org)
        return None if payload is None else payload["address"]

    def accepts_requests(self, org):
        return org_accept_requests(self.app._require_orgfs_runtime().facade, org)

    def open_mailbox(self, org, *, bound_principal=None, registry_claim=None, replacing=None, scanned=None):
        """Ensure a public mailbox; ``scanned`` stops it when the directory changed since the scan."""

        if self.app.network_isolated:
            raise DaemonRequestError(ipc_errors.SERVICE_UNAVAILABLE, "network access is disabled")
        from mobe.core.domain.cells.kinds.org.network.request.operations import registry_directory_id

        with self._registry_policy_lock:
            lifecycle = self.registry_lifecycle
            space_id = registry_directory_id(self.app, org) if lifecycle and lifecycle.enabled else None
            if lifecycle is not None and bound_principal is not None:
                lifecycle.require_current(bound_principal)
            options = {} if scanned is None else {"scanned": scanned}
            result = ipc_org_mailbox_ensure(self.app, org, replacing=replacing, **options)
            if lifecycle is not None and result is not None:
                lifecycle.policy_committed(
                    org, space_id, bound_principal=bound_principal, registry_claim=registry_claim,
                )
            return result

    def renew(self, org, mailbox_id):
        """Replace a public mailbox the issuer closed, and publish the new address."""

        return self.open_mailbox(org, replacing=mailbox_id)

    def publish_address(self, org):
        """Write the current address of an organization with a mailbox to the registry when it differs."""

        from mobe.core.domain.cells.kinds.org.network.request.operations import registry_directory_id

        lifecycle = self.registry_lifecycle
        if lifecycle is None or not lifecycle.enabled:
            return
        with self._registry_policy_lock:
            lifecycle.policy_committed(org, registry_directory_id(self.app, org))

    def set_policy(self, org, accept, *, bound_principal=None, registry_claim=None, replacing=None):
        if self.app.network_isolated and accept:
            raise DaemonRequestError(ipc_errors.SERVICE_UNAVAILABLE, "network access is disabled")
        from mobe.core.domain.cells.kinds.org.network.request.operations import registry_directory_id

        with self._registry_policy_lock:
            lifecycle = self.registry_lifecycle
            space_id = registry_directory_id(self.app, org) if lifecycle and lifecycle.enabled else None
            if lifecycle is not None and bound_principal is not None:
                lifecycle.require_current(bound_principal)
            options = {} if replacing is None else {"replacing": replacing}
            result = ipc_org_request_policy_set(self.app, {"org": org, "accept": accept}, **options)
            if lifecycle is not None and result is not None:
                lifecycle.policy_committed(
                    org, space_id, bound_principal=bound_principal, registry_claim=registry_claim,
                    address_may_wait=not accept,
                )
            return result

    def _request_mailbox(self, bound):
        """One requester mailbox per login session, so its token cache serves every call."""

        key = (bound.issuer, bound.uid, bound.owner, bound.generation)
        mailbox = self._request_mailboxes.get(key)
        if mailbox is None:
            self._request_mailboxes = {key: self._mailbox_factory(self.app.mobe_home, lambda: bound)}
            mailbox = self._request_mailboxes[key]
        return mailbox

    def org_registry_claim(self):
        """One org-registry claim port per login session, sharing its credential token cache."""

        if self._registry_claim_factory is None:
            return None
        bound = self.principal()
        key = (bound.issuer, bound.uid, bound.owner, bound.generation)
        port = self._registry_claims.get(key)
        if port is None:
            self._registry_claims = {
                key: self._registry_claim_factory(self.app.mobe_home, lambda: bound)
            }
            port = self._registry_claims[key]
        return port

    def claim_and_create_default_org(
        self, org, *, timeout=None, verified_default_org_id=None, registry_claim=None
    ):
        """Narrow E2 seam claiming the account's default UUID before any local allocation."""

        return claim_and_create_default_org(
            self.app,
            org,
            registry_claim=self.org_registry_claim() if registry_claim is None else registry_claim,
            timeout=timeout,
            verified_default_org_id=verified_default_org_id,
        )

    def request(self, address, *, deadline_seconds, bound_principal=None, declared_errors=()):
        return self._requester(deadline_seconds, bound_principal, declared_errors).request(address)

    def record_account(self, address, *, deadline_seconds, bound_principal):
        """Prove this member device's account to the authority of its organization."""

        requester = self._requester(deadline_seconds, bound_principal)
        requester.log = None
        requester.record_account(address)

    def accept_invitation(self, link, *, deadline_seconds, declared_errors=()):
        requester = self._requester(deadline_seconds, declared_errors=declared_errors)
        return requester.accept_invitation(link, wait=self.app.stop_event.wait)

    def _requester(self, deadline_seconds, bound_principal=None, declared_errors=()):
        entered = time.monotonic()
        if self.app.stop_event.is_set():
            raise DaemonRequestError(ipc_errors.SERVICE_UNAVAILABLE, "the daemon is stopping")
        if self.app.network_isolated:
            raise DaemonRequestError(ipc_errors.SERVICE_UNAVAILABLE, "network access is disabled")
        bound = self.principal() if bound_principal is None else bound_principal
        if bound_principal is not None and self.principal() != bound:
            raise DaemonRequestError(ipc_errors.IDENTITY_CONFLICT, "the home identity changed")
        supervisor = self.app._forwarding_supervisor
        if supervisor is None:
            raise DaemonRequestError("MEMBERSHIP_NOT_INITIALIZED", "membership sidecar unavailable")
        try:
            budget = CallBudget(total=call_budget_seconds(deadline_seconds),
                                started=entered, caps=step_caps())
        except DaemonRequestError as error:
            return self._failed(error)
        mailbox = self._request_mailbox(bound)

        def current():
            if self.principal() != bound:
                raise DaemonRequestError(ipc_errors.IDENTITY_CONFLICT, "the home identity changed")
            return bound.issuer, bound.uid, bound.owner, bound.generation

        return MailboxRequester(
            home=self.app.mobe_home, mailbox=mailbox, principal=current,
            derive_key=supervisor.derive_client_key,
            open_reply=supervisor.mailbox_open,
            join=lambda link: join_approved_request(self.app, link, declared_errors=declared_errors),
            budget=budget, log=self.app._log, replica_app=self.app,
        )

    def _failed(self, error):
        if error.data:
            self.app._log("warn", "org", "org.request.failed", **error.data)
        raise error
