# Logout retry evidence

This note records the remaining acceptance work for issue #611.

## Decision

An unresolved login receipt remains protected from automatic replay. A manual
account-page retry is allowed only after `auth.operation.get` proves that the
operation ended with `state=unknown`, `completion.stage=stopped`, and a failure
record. The home is still unauthenticated in that case, so starting a new login
does not replace a serving identity.

## Verification

- The regression test failed before the change because a stopped receipt stayed
  `unknown` and the account page could not start a new login.
- Focused GUI tests pass after the change, including the connected account port
  and the account settings hook beginning a new login after the stopped receipt.
- GUI module-boundary checks, TypeScript checking, production build, structural
  limits, and Python module-boundary checks pass.
- Real isolated-browser logout, same-account relogin, and existing conversation
  readback passed on the current internal build.
- Real browser confirmation of the new retry flow remains pending. The current
  isolated login request is waiting for an authorization-page confirmation.

The issue remains open until the browser retry and the old receipt, daemon
lifecycle, emitted GUI methods, and CLI-recovery evidence are recorded.