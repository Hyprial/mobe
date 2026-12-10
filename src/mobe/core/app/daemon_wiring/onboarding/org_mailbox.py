"""Compose the local operator's org mailbox operations with the bound daemon home."""

from mobe.core.app.identity.org_join import current_principal, serving_principal
from mobe.core.domain.cells.kinds.org.interface import (
    MailboxRequester, NotLoggedIn, PrincipalMismatch, RequestMailboxPorts,
)
from mobe.core.domain.cells.kinds.org.network.request.operations import (
    ipc_org_address, ipc_org_request_policy_set, join_approved_request, org_credential_issuer_for_app,
)
from mobe.identity import MailboxPrincipal
from mobe.kernel import DaemonRequestError, ipc_errors


class OrgRequestAdmission:
    def __init__(self, app, mailbox_factory, verifier):
        self.app = app
        self._mailbox_factory = mailbox_factory
        self.authority_ports = RequestMailboxPorts(
            mailbox=mailbox_factory(app.mobe_home, self.principal),
            verifier=verifier, issuer=org_credential_issuer_for_app(app), precheck=self,
            deployed_issuer=lambda: app.user_issuer,
        )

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

    def set_policy(self, org, accept):
        if self.app.network_isolated and accept:
            raise DaemonRequestError(ipc_errors.SERVICE_UNAVAILABLE, "network access is disabled")
        return ipc_org_request_policy_set(self.app, {"org": org, "accept": accept})

    def request(self, address):
        if self.app.network_isolated:
            raise DaemonRequestError(ipc_errors.SERVICE_UNAVAILABLE, "network access is disabled")
        bound = self.principal()
        supervisor = self.app._forwarding_supervisor
        if supervisor is None:
            raise DaemonRequestError("MEMBERSHIP_NOT_INITIALIZED", "membership sidecar unavailable")
        mailbox = self._mailbox_factory(self.app.mobe_home, lambda: bound)

        def current():
            if self.principal() != bound:
                raise DaemonRequestError(ipc_errors.IDENTITY_CONFLICT, "the home identity changed")
            return bound.issuer, bound.uid, bound.owner, bound.generation

        return MailboxRequester(
            home=self.app.mobe_home, mailbox=mailbox, principal=current,
            derive_key=lambda pin: supervisor.derive_client_key(pin, timeout=5.0),
            open_reply=supervisor.mailbox_open,
            join=lambda link: join_approved_request(self.app, link),
        ).request(address)
