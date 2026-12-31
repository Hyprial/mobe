"""Public operations of the daemon request edge."""

__all__ = [
    "create_mobile_admission_server",
    "desired_mobile_exposure_for_app",
    "invoke_registered_request",
    "invoke_connector_action",
    "mobile_ingress_socket_path",
    "open_mobile_access_store",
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


def invoke_registered_request(app, method, params):
    """Invoke a registered daemon request with the catalog's validation."""
    from .request_catalog import METHOD_REGISTRY

    return METHOD_REGISTRY.invoke(app, method, params)


def invoke_connector_action(handle, call):
    """Validate a bound action and its reply on the private member transport only."""
    from .request_catalog.agent.connector.member import invoke_member_action

    return invoke_member_action(handle, call)
