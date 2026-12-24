"""What happens to the files of an agent home that no harness and no other part claims.

They all travel, except logins and settings of a harness and what the new device makes
itself. Whose a file is follows from its known name. If that does not tell, the file
travels and ``check`` names it.

- ``state/config/<incarnation>/<revision>/native`` holds copies of harness settings;
  the next start makes them again. So it does with a ``tools/agent-git-v1-*`` beside it,
  and it refuses one whose ssh settings name the paths of another device.
- ``state/home`` is the home folder of the programs the agent runs. A macOS keychain in
  it is where Claude keeps its login, and earlier moves left keychains behind as well.
- ``harness`` and ``secrets/native`` hold one folder for each harness. A folder of a
  harness this version does not know can hold a login, so it stays.
- Programs keep logins there and in ``secrets/tools/xdg``. They are the agent's and
  travel, and ``login_place`` tells ``check`` which places to name.
- The key store does not travel as a file: its entries do, see ``keys``.
"""

from __future__ import annotations

from collections.abc import Iterable
from enum import StrEnum
from pathlib import PurePosixPath

KEY_STORE = "secrets.sqlite"
ARRIVED = "state/arrived"


class Whose(StrEnum):
    CELL = "cell"
    UNKNOWN = "unknown"
    HARNESS = "harness"
    DEVICE = "device"


_HARNESSES = ("claude", "codex", "pi", "agy", "antigravity", "gemini")
_SETTINGS = ("state/home/.config", "state/home/.cache", "state/home/.local/share", "state/home/.local/state",
             "secrets/tools/xdg", "state/xdg/cache", "state/xdg/data", "state/xdg/state")
_TOOLS = (
    ".aws", ".azure", ".bash_history", ".bash_profile", ".bashrc", ".bundle", ".bun", ".cargo", ".docker", ".gem",
    ".git-credentials", ".gitconfig", ".gitignore", ".gnupg", ".gradle", ".kube", ".lesshst", ".m2", ".netrc",
    ".node-gyp", ".npm", ".npmrc", ".profile", ".pypirc", ".python_history", ".rustup", ".ssh", ".terraform.d",
    ".viminfo", ".vimrc", ".wget-hsts", ".yarnrc", ".yarnrc.yml", ".zprofile", ".zsh_history", ".zshenv", ".zshrc",
    ".config/gcloud", ".config/gh", ".config/git", ".config/glab-cli", ".config/pip", ".config/tea", ".config/uv",
    ".cache/go-build", ".cache/pip", ".cache/uv", ".local/share/uv",
)
_LOGINS = ("secrets/tools/xdg/*", *(f"state/home/{name}" for name in (
    ".aws", ".azure", ".bundle/config", ".cargo/credentials*", ".docker/config.json", ".gem/credentials", ".git-credentials",
    ".gnupg", ".gradle/gradle.properties", ".kube", ".m2/settings*.xml", ".netrc", ".npmrc", ".pypirc", ".ssh",
    ".terraform.d/credentials.tfrc.json", ".yarnrc", ".yarnrc.yml", ".config/gcloud", ".config/gh", ".config/git/credentials",
    ".config/glab-cli", ".config/pip", ".config/tea", ".config/uv", ".local/share/uv/credentials",
)))
_NAMES = (
    (Whose.DEVICE, ("state/home-receipt.json", ARRIVED, "state/org-agent-exclusions.json", ".secret-hmac-key", "secret-metrics.jsonl", KEY_STORE,
                    "state/config/*/*/tools/agent-git-v1-*",
                    *(KEY_STORE + end for end in ("-journal", "-shm", "-wal")))),
    (Whose.HARNESS, ("harness", "secrets/native", "Library/Keychains", "state/home/Library/Keychains",
                     *(f"{place}/{name}" for place in ("state/config/*/*/native", *_SETTINGS) for name in _HARNESSES))),
    (Whose.CELL, ("state/config/*/*/tools", *(f"state/home/{name}" for name in _TOOLS))),
    (Whose.UNKNOWN, ("state/config", "state/home")),
)


def whose(name: str) -> Whose:
    return next((answer for answer, places in _NAMES if _inside(PurePosixPath(name), places)), Whose.CELL)


def login_place(name: str) -> str | None:
    """The known place of a login the file lies in."""
    path = PurePosixPath(name)
    return next((str(place) for place in (*reversed(path.parents), path) if _matches(place, _LOGINS)), None)


def _inside(path: PurePosixPath, places: Iterable[str]) -> bool:
    return any(_matches(above, places) for above in (path, *path.parents))


def _matches(path: PurePosixPath, places: Iterable[str]) -> bool:
    return any(PurePosixPath("/", path).match("/" + place) for place in places)
