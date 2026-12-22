from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from mobe.kernel import redact


@dataclass(eq=False, slots=True)
class _MarkWish:
    """Identity fences queued retries when a newer mark or clear supersedes them."""

    provider: str
    reason: str | None
    attempts: int = 0


class _ProviderAuthMarkState:
    def _safe_error_text(self, error: Exception) -> str:
        """Redact actionable error text before it reaches logs or notices."""
        lines = str(error).splitlines()
        text = redact(lines[0] if lines else type(error).__name__)
        return text.replace(str(Path.home()), "~")[:200]

    def _mark_unavailable_safely(self, provider: str, reason: str) -> None:
        """Keep a diagnostic write failure from blocking login or later restores."""
        self._replace_mark_wish(provider, reason)

    def _mark_combo_unavailable_safely(
        self, harness: str, provider: str | None, model: str, reason: str
    ) -> None:
        """Log single-combination write failures without retrying them provider-wide."""
        if provider is not None:
            wish = self._mark_wishes.get(provider)
            if wish is not None and wish.reason is None:
                self._forget_mark_wish(provider)
        key = f"{harness}:{provider}:{model}"
        try:
            self._mark_combo_unavailable(harness, provider, model, reason)
        except Exception as error:  # noqa: BLE001 -- diagnostic mark only
            message = self._safe_error_text(error)
            if self._mark_errors.get(key) != message:
                self._log(
                    "provider.auth.capability.mark.failed",
                    provider=provider,
                    model=model,
                    errorType=type(error).__name__,
                    error=message,
                )
            self._mark_errors[key] = message
        else:
            self._mark_errors.pop(key, None)

    def _request_mark_retry(self, wish: _MarkWish, delay: float) -> None:
        """Hook mark retry scheduling into the actor authority."""
        del wish, delay

    def _cancel_mark_retry(self, wish: _MarkWish) -> None:
        """Hook cancellation of superseded writes into the actor authority."""
        del wish

    def _forget_mark_wish(self, provider: str) -> None:
        """Retire both pending work and the error state tied to that wish."""
        wish = self._mark_wishes.pop(provider, None)
        if wish is not None:
            self._cancel_mark_retry(wish)
        self._mark_errors.pop(provider, None)

    def _replace_mark_wish(self, provider: str, reason: str | None) -> bool:
        """Write the newest intent now; only failed writes retain retry custody."""
        self._forget_mark_wish(provider)
        wish = _MarkWish(provider, reason)
        self._mark_wishes[provider] = wish
        return self._retry_mark_wish(wish)

    def _retry_mark_wish(self, wish: _MarkWish) -> bool:
        """Recheck the current wish on the decision lane before changing storage."""
        provider = wish.provider
        if self._mark_wishes.get(provider) is not wish:
            return False
        operation = "clear" if wish.reason is None else "mark"
        try:
            if wish.reason is None:
                self._clear_marks(provider)
            else:
                self._mark_unavailable(provider, wish.reason)
        except Exception as error:  # noqa: BLE001 -- retryable diagnostic write
            message = self._safe_error_text(error)
            delay = self._retry_backoff(wish.attempts)
            wish.attempts += 1
            if self._mark_errors.get(provider) != message:
                self._log(
                    f"provider.auth.capability.{operation}.failed",
                    provider=provider,
                    errorType=type(error).__name__,
                    error=message,
                    retryInSeconds=delay,
                )
            else:
                self._log(
                    f"provider.auth.capability.{operation}.retry",
                    provider=provider,
                    retryInSeconds=delay,
                )
            self._mark_errors[provider] = message
            self._request_mark_retry(wish, delay)
            return False
        self._forget_mark_wish(provider)
        return True
