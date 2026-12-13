"""Default Git endpoint of the agent tool profile.

Decision record (2026-12-10): upgrades moved to the install-script channel, so
the git upgrade sources left this file and only the agent tool profile's
default endpoint remains. It stays at this path because the old-name residue
allowlist is per path and only shrinks; moving the URL would be new growth.
"""

FORGEJO_GIT_URL = "ssh://git@git.internal.hyprial.com/HyprialOS/harness-bridge.git"
