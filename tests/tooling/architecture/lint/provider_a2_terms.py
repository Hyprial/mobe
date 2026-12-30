"""Path and symbol rules for Provider Port and Magpie assembly under #135 A2."""

import re

APP_COMPOSITION = "src/mobe/core/app/composition/__init__.py"
APP_APPLICATION = "src/mobe/core/app/application/__init__.py"

_NAME = r"(?!\w*(?i:provider))[A-Za-z_]\w*"
_REFERENCE = rf"{_NAME}(?:\s*\.\s*{_NAME})*"
_BUILDER = r"build_model_provider"
_MAGPIE_MODULE = r"mobe\.core\.edge\.adapters\.provider\.magpie\.interface"
_COMPOSITION_MODULE = r"mobe\.core\.app\.composition"

_BINDING_SERVICE = "src/mobe/core/app/application/model_binding/configure/service.py"

A2_PROVIDER_RULES = (
    (rf"^{re.escape(_BINDING_SERVICE)}$", r"^\s*gateway = GatewayModels\(app\.model_provider, supports\)\s*$"),
    (r"^src/mobe/core/(?:edge/adapters/provider|runtime/ports(?!/platform/))/", r"provider"),
    (
        rf"^{re.escape(APP_COMPOSITION)}$",
        rf"(?x)^\s*(?:"
        rf"from\s+{_MAGPIE_MODULE}\s+import\s+MagpieProvider"
        rf"|def\s+{_BUILDER}\s*\(\s*{_NAME}\s*:\s*{_REFERENCE}\s*\)\s*->\s*ModelProviderPort\s*:"
        rf"|return\s+MagpieProvider\s*\(\s*{_REFERENCE}\s*/\s*(?:'model-provider'|\"model-provider\")\s*\)"
        rf"|(?:'{_BUILDER}'|\"{_BUILDER}\")\s*,"
        rf")\s*$",
    ),
    (
        rf"^{re.escape(APP_APPLICATION)}$",
        rf"(?x)^\s*(?:"
        rf"from\s+{_COMPOSITION_MODULE}\s+import\s+{_BUILDER}"
        rf"|{_BUILDER}\s*,"
        rf"|self\s*\.\s*model_provider\s*=\s*{_BUILDER}\s*\(\s*{_REFERENCE}\s*\)"
        rf")\s*$",
    ),
)

_CATALOG = "src/mobe/core/edge/api/request_catalog"
_ACCOUNT_REQUESTS = f"{_CATALOG}/provider_accounts/__init__.py"
_ACCOUNT_EXAMPLES = f"{_CATALOG}/provider_accounts/examples.py"
_ACCOUNT_TERMS = {
    APP_APPLICATION: (
        'return model_catalog_report(self, self.model_provider.list_models)',
        'build_provider_accounts,',
        'self.provider_accounts = build_provider_accounts(self.state_dir, log=self._log)',
    ),
    APP_COMPOSITION: (
        'from mobe.core.edge.adapters.provider.magpie.interface import DeviceToolManager, MagpieAccounts, MagpieGrantGateways, MagpieManagement, MagpieMutationPolicy, MagpieProvider',
        'def build_provider_accounts(state_dir: Path, *, log=None) -> MagpieAccounts:',
        'def _magpie_service(state_dir: Path) -> MagpieProvider:',
        '"build_provider_accounts",',
    ),
    f"{_CATALOG}/migration.py": (
        "'user.provider.catalog',",
        "'user.provider.impact',",
        *(f"'user.provider.tools.{action}'," for action in ("inspect", "install", "operation", "cancel")),
        "'user.provider.models',",
        "'user.provider.setEnabled',",
        "'user.provider.update',",
        *(f"'user.provider.login.{action}'," for action in ("status", "callback", "cancel")),
    ),
    f"{_CATALOG}/registry.py": (
        'from .provider_accounts import BINDINGS as account_bindings',
        'from .provider_accounts.examples import EXAMPLES as ACCOUNT_EXAMPLES',
    ),
    _ACCOUNT_REQUESTS: (
        '"user.provider.list": (',
        '"user.provider.catalog": (obj({"includeDirectory": FLAG, "connectOnly": CONNECT_ONLY}, []), CATALOG),',
        '"user.provider.models": (PICKER, MODEL_CHOICES),',
        '"user.provider.tools.inspect": (obj({"tool": TOOL}), INSPECTION),',
        '"user.provider.tools.install": (obj({"tool": {"const": "magpie"}, "approve": {"const": True}}), INSTALL),',
        '"user.provider.tools.operation": (OP, INSTALL),',
        '"user.provider.tools.cancel": (OP, INSTALL),',
        '"user.provider.setEnabled": (_with_version(SET_ENABLED), _with_after(SET_ENABLED)),',
        '"user.provider.update": (UPDATE, UPDATE_RESULT),',
        '"managed_provider": (',
        '"user.provider.login": (',
        '"user.provider.logout": (_with_version(TARGET), _with_after(REMOVED)),',
        '"user.provider.login.status": (STATUS, FLOW),',
        '"user.provider.login.cancel": (OP, obj({"operationId": NAME, "accepted": {"const": True}})),',
        '"user.provider.login.callback": (obj({"operationId": NAME, "callbackUrl": SECRET}), FLOW),',
        'accounts = app.provider_accounts',
        'action = name.removeprefix("user.provider.")',
        'owner="daemon.provider-accounts",',
    ),
    _ACCOUNT_EXAMPLES: ('"No providers configured.",', '"user.provider." + action,'),
    "src/mobe/core/edge/api/ipc/server.py": (
        '_PARKED_READS = frozenset({"auth.operation.get", "user.provider.login.status"})',
    ),
    "src/mobe/core/edge/api/ipc/params.py": (
        '_CANCELLABLE_REQUESTS = frozenset({"user.provider.login.status"})',
    ),
}
A2_PROVIDER_RULES += tuple(
    (rf"^{re.escape(path)}$", r"^\s*(?:" + "|".join(map(re.escape, lines)) + r")\s*$")
    for path, lines in _ACCOUNT_TERMS.items()
)

A2_PROVIDER_CASES = (
    (_BINDING_SERVICE, "gateway = GatewayModels(app.model_provider, supports)", True),
    (_BINDING_SERVICE, "gateway = GatewayModels(app.model_provider, supports); provider = harness", False),
    (APP_APPLICATION, "gateway = GatewayModels(app.model_provider, supports)", False),
    (_ACCOUNT_REQUESTS, '"user.provider.list": (', True),
    (_ACCOUNT_REQUESTS, '"user.provider.list": (provider,', False),
    (_ACCOUNT_EXAMPLES, '"user.provider.list": (', False),
    (_ACCOUNT_REQUESTS, '"user.provider.catalog": (obj({"includeDirectory": FLAG, "connectOnly": CONNECT_ONLY}, []), CATALOG),', True),
    (_ACCOUNT_REQUESTS, '"user.provider.catalog": (obj({"includeDirectory": FLAG, "connectOnly": CONNECT_ONLY}, []), CATALOG), provider', False),
    (_ACCOUNT_REQUESTS, '"user.provider.catalog": (obj({"includeDirectory": FLAG}, []), CATALOG),', False),
    (_ACCOUNT_REQUESTS, 'accounts = app.provider_accounts', True),
    (_ACCOUNT_REQUESTS, 'accounts = app.provider_accounts; provider = harness', False),
    (_ACCOUNT_EXAMPLES, 'accounts = app.provider_accounts', False),
    ("src/mobe/core/edge/adapters/provider/example.py", "internal_provider = adapter", True),
    ("src/mobe/core/runtime/ports/nested/example.py", "def provider_failure():", True),
    ("src/mobe/core/edge/adapters/providers/example.py", "internal_provider = adapter", False),
    ("src/mobe/core/runtime/ports_extra/example.py", "def provider_failure():", False),
    ("src/mobe/core/edge/adapters/provider.py", "internal_provider = adapter", False),
    ("src/mobe/core/runtime/ports.py", "def provider_failure():", False),
    (APP_COMPOSITION, "from mobe.core.edge.adapters.provider.magpie.interface import MagpieProvider", True),
    (APP_COMPOSITION, "def build_model_provider(root: pathlib.Path) -> ModelProviderPort:", True),
    (APP_COMPOSITION, "    return MagpieProvider(root.path / 'model-provider')", True),
    (APP_COMPOSITION, "    'build_model_provider',", True),
    (APP_APPLICATION, "    build_model_provider,", True),
    (APP_APPLICATION, "from mobe.core.app.composition import build_model_provider", True),
    (APP_APPLICATION, "    self.model_provider=build_model_provider(state.path)", True),
    (APP_COMPOSITION, "provider = legacy_harness", False),
    (APP_APPLICATION, "provider = legacy_harness", False),
    (APP_COMPOSITION, "from mobe.core.edge.adapters.provider.magpie.interface import OtherProvider", False),
    (APP_COMPOSITION, "from mobe.core.edge.adapters.provider.magpie.interface import MagpieProvider, Extra", False),
    (APP_COMPOSITION, "from mobe.core.edge.adapters.provider.magpie.interface import MagpieProvider as other_provider", False),
    (APP_COMPOSITION, "from mobe.core.edge.adapters.provider.magpie.interface import MagpieProvider # provider prose", False),
    (APP_COMPOSITION, "def build_model_provider_extra(root: Path) -> ModelProviderPort:", False),
    (APP_COMPOSITION, "def build_model_provider(provider_root: Path) -> ModelProviderPort:", False),
    (APP_COMPOSITION, "    return MagpieProvider(provider_root / 'model-provider')", False),
    (APP_APPLICATION, "    build_model_provider, extra_provider,", False),
    (APP_APPLICATION, "    self.other_model_provider = build_model_provider(root)", False),
    (APP_APPLICATION, "    self.model_provider = build_model_provider(self.provider_root)", False),
    (APP_APPLICATION, "    self.model_provider = build_model_provider(root); other_provider = True", False),
    ("src/mobe/core/app/application/other.py", "    build_model_provider,", False),
    ("src/mobe/core/app/composition/other.py", "    self.model_provider = build_model_provider(root)", False),
    ("src/mobe/core/app/composition_extra/__init__.py", "from mobe.core.edge.adapters.provider.magpie.interface import MagpieProvider", False),
)
