# Provider and key switches on Magpie 0.1.6098

On 2026-12-12 the isolated management probe and the daemon request check ran against the installed macOS build. This is a local adapter and MethodSpec check. No production account, subscription, vendor call, real model key or running user gateway was involved.

## Reproduction

Run from the repository root with a prepared Python 3.12 environment and the matching Magpie executable. The command uses the local test environment. Substitute a private task directory for `$RUN` and the prepared environment for `$VENV`.

```sh
export UV_NO_CONFIG=1 UV_CACHE_DIR="$RUN/uv" UV_PYTHON=3.12 UV_PROJECT_ENVIRONMENT="$VENV"
export PYTHONPATH=src UV_NO_SYNC=1 PYTHONDONTWRITEBYTECODE=1
TMPDIR="$RUN" uv run --no-sync python scripts/verify/check_magpie_switches.py "$(command -v magpie)"
```

The [verification helper](../../../scripts/verify/check_magpie_switches.py) creates a private temporary home, clears inherited settings, assigns its own XDG directories and unused loopback port, disables discovery, and runs `magpie serve` with output discarded. It checks the receipt, PID, address and version before using the mobe management bootstrap. Its test readiness function has no install or service-start fallback. The adapter invokes `magpie gateway-key list`, `magpie gateway-key add <generated-name> --key -` with generated input on stdin and `magpie gateway-key admin <generated-id> local`. The generated credential never appears on a command line or in output. The helper refuses a nonempty provider directory and creates a single disposable provider whose only upstream is a closed local port.

## Results

The first run through the request registry failed on the catalog's false switch capability. After the implementation the check passed with 75 preset rows, one synthetic provider, two synthetic keys and no subscription accounts.

| Operation | Observed result |
| --- | --- |
| Provider off, then on | Both requested states independently confirmed |
| Key off with zero hours, then on | Both states confirmed. The sibling key stayed enabled. |
| Disable the final enabled key | Refused with `MODEL_CONFIGURATION_CONFLICT`. Exactly one key remained enabled. |
| Subscription account state change | NOT_RUN because this fixture has no subscription. Capability remains unavailable. |
| Cleanup | Only the test process was stopped. The private tree was removed and its absence checked. |

The check covers IPC method dispatch in process and actual management calls over loopback. HTTP projection and UI rendering require separate tests.
