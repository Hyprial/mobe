"""T11 must-fail cases for the owner faces, each next to a control that passes."""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

import mobe
from tests.integration.native_harnesses.resident_scan import in_live_resident_scope, live_origins

from .checker import CREDENTIAL_FUNCTIONS, FACADE, OWNER_FACES, Definitions, Fence, resident_names

SRC = Path(mobe.__file__).resolve().parent
CELLS = "mobe.core.domain.cells.kinds"
USER = "core/domain/cells/kinds/user/interface.py"
ORG = "core/domain/cells/kinds/org/interface.py"
STORE = f"{CELLS}.user.onboarding.credentials.credential_store"
RESIDENT = "core/app/onboarding/new_probe.py"
LAZY = '''
def __getattr__(name: str):
    try:
        module_path, symbol_name = _FACADE_EXPORTS[name]
    except KeyError:
        raise AttributeError(name) from None
    from importlib import import_module
    provider = import_module(module_path)
    export = provider if symbol_name is None else getattr(provider, symbol_name)
    globals()[name] = export
    return export
'''


def offenders(sources: dict[str, str]) -> dict[str, list[int]]:
    return Fence(SRC, sources).offenders()


def test_an_owner_face_may_hand_out_listed_names_of_its_own_cell() -> None:
    eager = {
        USER: f"from {STORE} import read_login_generation\n__all__ = ['read_login_generation']\n",
        ORG: "from .org_directory import InviteError, decode_invite\n__all__ = ['InviteError', 'decode_invite']\n",
        RESIDENT: (
            f"from {CELLS}.user.interface import read_login_generation\n"
            f"from {CELLS}.org.interface import decode_invite as decode\n"
        ),
    }
    assert offenders(eager) == {}
    lazy = f"_FACADE_EXPORTS = {{\n    'read_login_generation': ('{STORE}', 'read_login_generation'),\n}}\n"
    assert offenders({USER: lazy + LAZY}) == {}


@pytest.mark.parametrize("name", sorted(CREDENTIAL_FUNCTIONS))
@pytest.mark.parametrize(
    "source",
    (
        "from mobe.identity import {name}\n",
        "from .onboarding.credentials.credential_store import {name} as read_login_generation\n",
        "from .onboarding.credentials import credential_store\n",
        "from . import onboarding\nload = onboarding.{name}\n",
        "__all__ = ['{name}']\n",
        "_FACADE_EXPORTS = {{'load': ('mobe.identity', '{name}')}}\n",
        "import mobe.identity as identity\n",
    ),
)
def test_an_owner_face_never_hands_out_a_credential_function(name: str, source: str) -> None:
    assert USER in offenders({USER: source.format(name=name)})


@pytest.mark.parametrize(
    "source,line",
    (
        (f"from {STORE} import read_login_generation as generation\n", 1),
        (f"from {STORE} import read_login_generation\ngeneration = read_login_generation\n", 2),
        (f"from {STORE} import reserve_identity_generation\n", 1),
        (f"from {STORE} import name_that_does_not_exist\n", 1),
        ("from .onboarding.credentials.credential_store import *\n", 1),
        ("from ..org.org_directory import decode_invite\n", 1),
        ("import mobe.core.domain.cells.kinds.user.onboarding.logout\n", 1),
        ("names = ['a']\n__all__ = names + ['b']\n", 2),
        ("__all__ = ['a']\n__all__ += ['b']\n", 2),
        ("def __getattr__(name):\n    return object()\n", 1),
        ("__getattr__ = print\n", 1),
        ("from builtins import print as __getattr__\n", 1),
        (f"_FACADE_EXPORTS = {{\n    'generation': ('{STORE}', 'read_login_generation'),\n}}\n", 2),
        (f"_FACADE_EXPORTS = {{\n    'store': ('{STORE}', None),\n}}\n", 2),
        ("_FACADE_EXPORTS = dict()\n", 1),
    ),
)
def test_an_owner_face_refuses_renames_unlisted_names_and_open_ended_exports(source: str, line: int) -> None:
    assert offenders({USER: source}) == {USER: [line]}


@pytest.mark.parametrize(
    "helper",
    (
        f"from {STORE} import read_login_credential as load\n",
        f"from {STORE} import read_login_credential\nload = read_login_credential\n",
        f"from {CELLS}.user.onboarding.credentials import credential_store as store\nload = store.read_login_credential\n",
        "from mobe.identity import read_identity_credential as load\n",
    ),
)
def test_an_intermediate_module_does_not_hide_a_credential_function(helper: str) -> None:
    path = "core/domain/cells/kinds/user/impl/new_helper.py"
    face = {USER: "from .impl.new_helper import load\n__all__ = ['load']\n"}
    assert offenders({**face, path: helper}).keys() == {USER, path}
    assert offenders({**face, path: "def load():\n    return 1\n"}) == {}


@pytest.mark.parametrize(
    "source",
    (
        "from mobe.core.domain.cells.kinds.org.org_directory import decode_invite\n",
        "from mobe.identity import reserve_identity_generation\n",
        "from mobe.identity import *\n",
        "import mobe.identity as identity\nidentity.reserve_identity_generation\n",
        "from mobe import identity\nidentity.read_identity_credential\n",
        "_EXPORTS = {'reserve': ('mobe.identity', 'reserve_identity_generation')}\n",
    ),
)
def test_other_resident_modules_get_neither_direct_imports_nor_unlisted_names(source: str) -> None:
    assert list(offenders({RESIDENT: source})) == [RESIDENT]


def test_other_resident_modules_keep_the_listed_names_on_the_old_route() -> None:
    source = (
        "import mobe.identity as identity\n"
        "from mobe.identity import decode_invite as decode\n"
        "identity.read_login_generation\n"
    )
    assert offenders({RESIDENT: source}) == {}


SERVICE = "core/domain/cells/kinds/user/onboarding/service.py"
HANDED_OUT = "from .onboarding.service import IdentityCredentialService\n"


@pytest.mark.parametrize(
    "service",
    (
        "IdentityCredentialService = load\nIdentityCredentialService = IdentityCredentialService\n",
        "if not TYPE_CHECKING:\n    IdentityCredentialService = load\nelse:\n    class IdentityCredentialService: pass\n",
        "class IdentityCredentialService: pass\nfor IdentityCredentialService in (load,): pass\n",
        "class IdentityCredentialService: pass\ndef swap():\n    global IdentityCredentialService\n",
        "class IdentityCredentialService:\n    reader = store.read_login_credential\n",
        "class IdentityCredentialService:\n    from store import read_login_credential as reader\n",
    ),
)
def test_a_listed_name_must_be_what_its_one_definition_says(service: str) -> None:
    control = "class IdentityCredentialService:\n    def use(self):\n        return store.read_login_credential()\n"
    assert USER not in offenders({SERVICE: control, USER: HANDED_OUT})
    assert USER in offenders({SERVICE: service, USER: HANDED_OUT})


@pytest.mark.parametrize(
    "use",
    (
        "_alias = identity\nreader = _alias.read_login_credential\n",
        "_alias = identity\npath = _alias.identity_credential_path\n",
        "reader = getattr(identity, 'read_login_' + 'credential')\n",
        "holder = {'identity': identity}\n",
    ),
)
@pytest.mark.parametrize("module", (RESIDENT, "kernel/__init__.py"))
def test_resident_code_never_passes_the_facade_around(module: str, use: str) -> None:
    control = "from mobe import identity\nread = identity.read_login_generation\n"
    assert offenders({module: control}) == {}
    assert offenders({module: "from mobe import identity\n" + use})[module][0] == 2
    dotted = "import mobe.identity\nalias = mobe.identity\nread = alias.read_login_credential\n"
    assert offenders({module: dotted})[module] == [2, 3]


def test_the_runtime_route_wins_over_a_type_checking_import() -> None:
    helper = "core/domain/cells/kinds/user/impl/new_helper.py"
    typed = "from typing import TYPE_CHECKING\nif TYPE_CHECKING:\n    from mobe.kernel import IdentityTransactionLock as load\n"
    table = f"_FACADE_EXPORTS = {{'load': ('{STORE}', 'read_login_credential')}}\n"
    face = {USER: "from .impl.new_helper import load\n"}
    assert USER in offenders({**face, helper: typed + table})
    assert offenders({**face, helper: typed}) == {}


def test_a_name_from_the_kernel_needs_no_entry_but_never_hides_a_credential_function() -> None:
    face = {USER: "from mobe.kernel import IdentityTransactionLock\n__all__ = ['IdentityTransactionLock']\n"}
    assert "IdentityTransactionLock" not in resident_names()
    assert offenders(face) == {}
    kernel = {"kernel/__init__.py": f"from {STORE} import read_login_credential as IdentityTransactionLock\n"}
    names = resident_names()
    assert USER in Fence(SRC, {**face, **kernel}, names).offenders()


@pytest.mark.parametrize(
    "use",
    [
        "from mobe.kernel import read_login_credential\n",
        "from mobe.kernel import read_login_credential as load\ncredential = load()\n",
        "from mobe.kernel import harmless as load\n",
        "from mobe import kernel; load = kernel.read_login_credential\n",
        "from mobe.core.relay import harmless\n",
    ],
)
def test_an_ordinary_resident_module_gets_no_credential_function_through_another_module(use: str) -> None:
    module = "core/app/onboarding/new_probe.py"
    others = {
        "kernel/__init__.py": "def read_login_credential(): ...\nharmless = read_login_credential\nclean = 1\n",
        "core/relay.py": "from mobe.kernel import harmless\n",
    }
    assert module not in offenders({**others, module: "from mobe.kernel import clean\n"})
    assert offenders({**others, module: use})[module] == [1]


def _resident_trees() -> dict[str, ast.Module]:
    origins = live_origins()
    return {
        relative: ast.parse(path.read_text(encoding="utf-8"))
        for top in ("daemon", "core")
        for path in sorted((SRC / top).rglob("*.py"))
        if in_live_resident_scope(relative := path.relative_to(SRC).as_posix(), origins)
    }


def test_the_list_holds_only_names_that_resident_code_uses_and_that_still_exist() -> None:
    routes = FACADE | OWNER_FACES.keys()
    used: set[str] = set()
    for tree in _resident_trees().values():
        aliases = {
            alias.asname or alias.name
            for node in ast.walk(tree)
            if isinstance(node, ast.Import)
            for alias in node.names
            if alias.name in routes
        }
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module in routes:
                used.update(alias.name for alias in node.names)
            elif isinstance(node, ast.Attribute) and ast.unparse(node.value) in aliases:
                used.add(node.attr)
    names = resident_names()
    assert not names.keys() - used, "remove names that resident code no longer takes"
    assert not names.keys() & CREDENTIAL_FUNCTIONS
    definitions = Definitions(SRC, {})
    moved = {name for name, target in names.items() if definitions.trace(*_split(target))[0] != target}
    assert not moved, "update the definition of a moved name"


def _split(target: str) -> tuple[str, str | None]:
    module, _, symbol = target.partition(":")
    return module, symbol or None


def test_only_the_issuer_bridge_borrows_an_access_token() -> None:
    borrowers: dict[str, int] = {}
    for path in sorted(SRC.rglob("*.py")):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if "with_access_token" in (getattr(node, "attr", None), getattr(node, "id", None)) or (
                isinstance(node, ast.Constant) and node.value == "with_access_token"
            ):
                relative = path.relative_to(SRC).as_posix()
                borrowers[relative] = borrowers.get(relative, 0) + 1
    assert borrowers == {"core/app/user_key/issuer/bridge.py": 1}


ACCESS_TOKEN_BORROWERS = {"core/app/user_key/issuer/bridge.py": 1}


def _borrows(source: str) -> int:
    return sum(
        (isinstance(node, ast.Attribute) and node.attr == "with_access_token")
        or (isinstance(node, ast.Constant) and node.value == "with_access_token")
        for node in ast.walk(ast.parse(source))
    )


def test_only_the_listed_module_borrows_the_access_token() -> None:
    """The list may only shrink: a new borrower needs its own ruling."""

    found = {
        path.relative_to(SRC).as_posix(): count
        for path in SRC.rglob("*.py")
        if (count := _borrows(path.read_text(encoding="utf-8")))
    }
    assert found == ACCESS_TOKEN_BORROWERS
    assert _borrows("service.with_access_token(home)") == 1
    assert _borrows("getattr(service, 'with_access_token')(home)") == 1
