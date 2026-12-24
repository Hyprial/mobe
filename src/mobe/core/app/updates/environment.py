"""One-shot update job markers and cleanup shared by launch and restart."""

AUTOUPDATE_CHILD_ENV = "MOBE_AUTOUPDATE_IN_PROCESS_CHILD"
AUTOUPDATE_TRIGGER_ENV = "MOBE_AUTOUPDATE_TRIGGER"
AUTOUPDATE_RUN_ID_ENV = "MOBE_AUTOUPDATE_RUN_ID"

_JOB_ONLY_PROXY_KEYS = frozenset({"no_proxy", "http_proxy", "https_proxy", "all_proxy"})


def clear_update_environment(environment: dict[str, str]) -> None:
    """Strip one-shot job inputs from a prepared restart environment."""
    from_managed_job = environment.pop(AUTOUPDATE_CHILD_ENV, None) == "1"
    environment.pop(AUTOUPDATE_TRIGGER_ENV, None)
    environment.pop(AUTOUPDATE_RUN_ID_ENV, None)
    for key in list(environment):
        lowered = key.lower()
        if lowered == "mobe_proxy" or (
            from_managed_job and lowered in _JOB_ONLY_PROXY_KEYS
        ):
            environment.pop(key, None)
