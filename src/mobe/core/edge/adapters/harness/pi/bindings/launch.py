"""Project a trusted P2 connection into a private local Pi launch.

Only the runtime-context builder may supply the managed home/root. Public
projections and legacy launch selection do not acquire a model binding here.
"""

import json
import stat
from pathlib import Path

from mobe.error import codes
from mobe.core.runtime.ports.interface import AgentRuntimeContext
from mobe.kernel import manysys
from . import KEY_ENV, PiModelBinding
from .errors import PROVEN_PI_VERSIONS, PiModelBindingError as PiModelBindingError, start_failure as start_failure


def bind_launch(payload: dict[str, object], environment: dict[str, str], *,
                binding: PiModelBinding, agent_home: Path, mode: str,
                session_root: object = None) -> None:
    from ..loader import pi_version_supported

    if mode != "rpc":
        raise PiModelBindingError(codes.MODEL_COMBINATION_UNSUPPORTED, "admission", "mode")
    try:
        manifest = json.loads((Path(str(payload["piPackageRoot"])) / "package.json").read_text())
        version = manifest["version"]
        proven = version in PROVEN_PI_VERSIONS
        if not proven or not pi_version_supported(version):
            raise ValueError
    except (OSError, KeyError, TypeError, ValueError):
        raise PiModelBindingError(codes.MODEL_COMBINATION_UNSUPPORTED, "admission", "sdk-version") from None
    try:
        home_path = agent_home.absolute()
        path = Path(str(session_root if session_root is not None else payload["sessionRoot"])).absolute()
        if path == home_path or not path.is_relative_to(home_path):
            raise ValueError
        while path != home_path:
            metadata = path.lstat()
            if stat.S_ISLNK(metadata.st_mode) or manysys.path_is_reparse(metadata):
                raise ValueError
            path = path.parent
        home = home_path.resolve(strict=True)
        root = Path(str(payload["sessionRoot"])).resolve(strict=True)
        expected = AgentRuntimeContext.session_root_for(home, "pi").resolve(strict=True)
        if root != expected or not root.is_relative_to(home) or not root.is_dir():
            raise ValueError
        path = root
        while path != home:
            metadata = path.lstat()
            if stat.S_ISLNK(metadata.st_mode) or manysys.path_is_reparse(metadata):
                raise ValueError
            path = path.parent
        if not manysys.local_filesystem(root):
            raise ValueError
    except (OSError, ValueError):
        raise PiModelBindingError(codes.MODEL_COMBINATION_UNSUPPORTED, "admission", "session-storage") from None
    selection = (payload.get("modelProvider"), payload.get("model"))
    if selection not in ((None, None), (binding.provider_id, binding.model)):
        raise PiModelBindingError(codes.MODEL_COMBINATION_UNSUPPORTED, "admission", "runtime-option")
    payload.update(modelBinding=binding.snapshot(), modelProvider=binding.provider_id,
                   model=binding.model, modelDefinitions=binding.definitions(),
                   managedSessionRoot=str(root), agentHome=str(home))
    environment[KEY_ENV] = binding.key


