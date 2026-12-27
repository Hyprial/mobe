"""An installed 0.5.6.2 must be able to render the unit templates of this build (#2537).

Its updater replaces the installation in place and then renders the service
unit with the code it still has in memory, from the template files of the new
wheel.  A placeholder it does not know makes it fail after the install, before
the daemon restarts.  ``templates_0_5_6_2.py`` is the renderer of that release,
byte for byte; do not update it.
"""

from __future__ import annotations

import importlib.util
import plistlib
from pathlib import Path
from types import ModuleType

import pytest

from mobe.core.app.operations.service import ServiceConfig, ServiceTemplates

_OLD_RENDERER = Path(__file__).parents[5] / "fixtures/service_units/templates_0_5_6_2.py"


def _old_renderer() -> ModuleType:
    spec = importlib.util.spec_from_file_location(
        "mobe.core.app.operations.service._templates_0_5_6_2", _OLD_RENDERER
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _config(tmp_path: Path, uv_path: str | None) -> ServiceConfig:
    home = tmp_path / "home"
    return ServiceConfig(
        executable=Path("/opt/mobe/bin/mobe"),
        home=home,
        mobe_home=home / ".mobe",
        state_dir=home / ".mobe" / "state",
        path_env="/usr/bin:/bin",
        proxy_env={"HTTPS_PROXY": "http://127.0.0.1:7890"},
        uv_path=uv_path,
    )


@pytest.mark.parametrize("render", ["render_launchd", "render_systemd"])
def test_the_0_5_6_2_renderer_reads_the_templates_of_this_build(
    tmp_path: Path, render: str
) -> None:
    old = getattr(_old_renderer().ServiceTemplates(), render)(_config(tmp_path, "/opt/uv"))
    new = getattr(ServiceTemplates(), render)(_config(tmp_path, None))

    assert old == new


def test_the_recorded_uv_path_and_the_proxy_share_one_placeholder(tmp_path: Path) -> None:
    config = _config(tmp_path, "/opt/uv dir/uv")

    environment = plistlib.loads(ServiceTemplates().render_launchd(config).encode())[
        "EnvironmentVariables"
    ]
    lines = ServiceTemplates().render_systemd(config).splitlines()

    assert environment["MOBE_SERVICE_UV_PATH"] == "/opt/uv dir/uv"
    assert environment["HTTPS_PROXY"] == "http://127.0.0.1:7890"
    assert 'Environment="MOBE_SERVICE_UV_PATH=/opt/uv dir/uv"' in lines
    assert 'Environment="HTTPS_PROXY=http://127.0.0.1:7890"' in lines
    assert "Restart=always" in lines
