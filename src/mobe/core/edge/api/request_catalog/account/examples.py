"""Examples for devices, profile, daemon restart and update history (GUI rework C).

Decision notes (C-methods §2.7, 2026-12-08): alice's account has three
devices, the notifications story's studio (this one) and laptop (offline)
plus a Windows desktop seen online.  Her display name is "Alice Chen" at
revision 2.  The daemon was installed at 2026.12.1, updated itself once and
ran one configuration migration.
"""

from __future__ import annotations

from mobe.kernel import MethodExampleSet

from ..daemon.declared import empty, invalid_case, refused, success
from ..notifications.examples import LAPTOP, STUDIO

_AT_MS = 1790000400000
_NO_DOMAIN_ERROR = "the daemon answers its own state; there is no domain refusal"
_RESTART_KEY = "example-daemon-restart-0001"

CURRENT = {
    "deviceId": STUDIO, "name": "studio", "platform": "macos", "current": True,
    "presence": "online", "lastSeenAtMs": _AT_MS, "agentCount": 3,
    "version": "2026.12.2", "startedAtMs": _AT_MS - 86400000,
}
DESKTOP = {
    "deviceId": "host-desktop-0003", "name": "desktop", "platform": "windows", "current": False,
    "presence": "online", "lastSeenAtMs": _AT_MS - 30000, "agentCount": 1,
    "version": "2026.12.2", "startedAtMs": _AT_MS - 7200000,
}
OFFLINE = {
    "deviceId": LAPTOP, "name": "laptop", "platform": "linux", "current": False,
    "presence": "offline", "lastSeenAtMs": _AT_MS - 3600000, "agentCount": None,
    "version": None, "startedAtMs": None,
}

EXAMPLES = (
    MethodExampleSet(
        method="user.device.list",
        cases=(
            success("three-devices", "this device, one online and one offline", {},
                    {"devices": [CURRENT, DESKTOP, OFFLINE]}),
            success("only-this-device", "an account with one device", {}, {"devices": [CURRENT]}),
            invalid_case("unexpected-field", "the list takes no params", {"all": True},
                         "unexpected field all"),
        ),
        empty_not_applicable="the current device is always in the list",
        domain_errors_not_applicable=_NO_DOMAIN_ERROR,
    ),
    MethodExampleSet(
        method="user.profile.get",
        cases=(
            success("named", "alice set her display name", {}, {"displayName": "Alice Chen", "revision": 2}),
            empty("unnamed", "no display name yet", {}, {"displayName": None, "revision": 0},
                  "a new account has no display name"),
            invalid_case("unexpected-field", "the read takes no params", {"user": "alice"},
                         "unexpected field user"),
        ),
        domain_errors_not_applicable=_NO_DOMAIN_ERROR,
    ),
    MethodExampleSet(
        method="user.profile.set",
        cases=(
            success("rename", "alice changes her display name",
                    {"displayName": "Alice C.", "expectedRevision": 2},
                    {"displayName": "Alice C.", "revision": 3}),
            invalid_case("empty-name", "a display name is 1-64 characters",
                         {"displayName": "", "expectedRevision": 2}, "displayName is too short"),
            refused("stale-revision", "another device renamed her first",
                    {"displayName": "Alice C.", "expectedRevision": 1},
                    "PROFILE_REVISION_CONFLICT", "the profile changed since revision 1",
                    {"displayName": "Alice Chen", "revision": 2}),
        ),
        empty_not_applicable="a set answers the stored profile",
    ),
    MethodExampleSet(
        method="daemon.restart",
        cases=(
            success("accepted", "the daemon accepts a restart",
                    {"idempotencyKey": _RESTART_KEY},
                    {"state": "accepted", "operationId": _RESTART_KEY, "replayed": False}),
            success("replayed", "the same key answers the first call",
                    {"idempotencyKey": _RESTART_KEY},
                    {"state": "accepted", "operationId": _RESTART_KEY, "replayed": True}),
            invalid_case("short-key", "a key is 22-128 characters", {"idempotencyKey": "restart"},
                         "idempotencyKey is too short"),
        ),
        empty_not_applicable="a restart is accepted or refused",
        domain_errors_not_applicable="the shape only is declared; the refusals are daemon design work",
    ),
    MethodExampleSet(
        method="autoupdate.history",
        cases=(
            success("install-update-migration", "newest first, twenty a page", {"limit": 20},
                    {"entries": [
                        {"version": "2026.12.2", "atMs": _AT_MS - 86400000 + 5000, "kind": "migration",
                         "stepId": "settings-account-binding"},
                        {"version": "2026.12.2", "atMs": _AT_MS - 86400000, "kind": "auto-update", "stepId": None},
                        {"version": "2026.12.1", "atMs": _AT_MS - 604800000, "kind": "install", "stepId": None},
                    ]}),
            success("latest", "only the newest entry", {"limit": 1},
                    {"entries": [{"version": "2026.12.2", "atMs": _AT_MS - 86400000,
                                  "kind": "auto-update", "stepId": None}]}),
            empty("no-history", "a home installed before history was kept", {}, {"entries": []},
                  "nothing recorded yet"),
            invalid_case("zero-limit", "limit is at least 1", {"limit": 0}, "limit is less than 1"),
        ),
        domain_errors_not_applicable=_NO_DOMAIN_ERROR,
    ),
)

__all__ = ["EXAMPLES"]
