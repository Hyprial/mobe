"""Public operations of the daemon request edge."""

__all__ = [
    "create_mobile_admission_server",
    "desired_mobile_exposure_for_app",
    "invoke_registered_request",
    "invoke_member_report",
    "mobile_ingress_socket_path",
    "open_mobile_access_store",
    "prime_mcp_modules",
]


def open_mobile_access_store(path, *, clock_ms=None, log=None):
    """Construct the persistent mobile pairing and bearer authorization store."""
    from .request_catalog.mobile.state import MobileAccessStore

    return MobileAccessStore(path, clock_ms=clock_ms, log=log)


def mobile_ingress_socket_path(mobe_home):
    """Return the fixed socket path for the mobile PROXY v2 admission listener."""
    from .request_catalog.mobile.listener import mobile_ingress_socket_path as _socket_path

    return _socket_path(mobe_home)


def create_mobile_admission_server(app, *, socket_path=None, log=None):
    """Construct the dedicated mobile PROXY v2 admission listener for one daemon."""
    from .request_catalog.mobile.listener import MobileAdmissionServer

    return MobileAdmissionServer(app, socket_path=socket_path, log=log)


def desired_mobile_exposure_for_app(app):
    """Return ``(port, local_target)`` when mobile access should be exposed on startup."""
    from .request_catalog.mobile.methods import (
        desired_mobile_exposure_for_app as _desired_mobile_exposure,
    )

    return _desired_mobile_exposure(app)


def invoke_member_report(reports, method, params, *, require_handshake=False):
    from .request_catalog.agent.member import HANDSHAKE, REPORT_REGISTRY
    from mobe.kernel import DaemonRequestError, ipc_errors

    if not isinstance(method, str):
        raise DaemonRequestError(ipc_errors.INVALID_REQUEST, "Member report method must be a string")
    if require_handshake:
        binding = REPORT_REGISTRY.get(method)
        if binding is None or binding.handler is not HANDSHAKE.handler:
            raise DaemonRequestError(ipc_errors.CALLER_NOT_AUTHORIZED, "Replacement reporter must handshake")
    return REPORT_REGISTRY.invoke(reports, method, params, trusted_message_origin="member-relay")


def invoke_registered_request(app, method, params):
    """Invoke a registered daemon request with the catalog's validation."""
    from .request_catalog import METHOD_REGISTRY

    return METHOD_REGISTRY.invoke(app, method, params)


def prime_mcp_modules():
    """Load the MCP entry and channel-ownership modules before wheel replacement."""
    from .mcp.channel.ownership import _owner_process_status, _read_process_identity
    from .mcp.entry import main

    return (_owner_process_status, _read_process_identity, main)
