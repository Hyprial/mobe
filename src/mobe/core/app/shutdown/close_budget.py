"""Close-step classifications used by daemon shutdown diagnostics."""

_CLOSE_UNBUDGETED_STEPS = (
    ("ipc-server", "closes a listening socket"),
    ("subscriptions", "sets one flag under an in-memory lock and wakes its waiters; no I/O or join"),
    ("login-refresh", "sets one flag under an in-memory lock, no wait"),
    ("login-refresh-answer", "final stop only: waits for a refresh that was already sent, at most the part of the "
     "org-request-mailbox-worker budget that the worker left"),
    ("grant-recheck", "joins its timer thread for at most the service's own 1s; not registered in the kernel aggregate"),
    ("mobile-admission", "closes the mobile admission listener, joins worker threads (2s), and unlinks mobile.sock"),
    ("reserve-fd", "a single os.close"),
    ("owner-device-endpoint", "query registration drains for up to 5s, then undeclares the native listener without a shared deadline"),
    ("ipc-clients", "closes accepted sockets already marked closing"),
    ("socket-file", "one unlink"),
    ("daemon-json", "one unlink"),
    ("recipient-wake-observer", "clears the committed-presence observer under an in-memory lock; no I/O or worker join"),
    (
        "directory",
        "UNBOUNDED as a whole: rebuild-hook removal and native registration "
        "undeclare have no shared end-to-end deadline; the subsequent presence "
        "authority drain has its own separate 1s budget",
    ),
    ("harness-starts", "sets a flag and queues one command; waits for nothing"),
    ("routine-service", "joins a queue the step before it drained"),
    ("workflow-service", "same shape as routine-service"),
    (
        "pac-held-reminder",
        "cancels one scheduler key and flips a closed flag; no I/O, no thread join",
    ),
    ("conversation-recorder", "close_conversation_recorder marks the app closed and joins the "
     "conversation-recorder thread, which may be inside one OrgFS append; "
     "the join has its own 5s deadline, same shape as cell-runtime"),
    ("cell-runtime", "close_cell_runtime marks the app closed (no late composition) and stops the "
     "cell-runtime thread, which may be inside one OrgFS flush/refresh pass; the close has its "
     "own 5s deadline but is not registered in the kernel aggregate, same shape as conversation-recorder"),
    (
        "degraded-workflow-component",
        "retries close() on workflow/remote/PAC-actor handles that already failed "
        "to drain at a degraded startup; same shapes as the steps above, and the "
        "list is empty unless startup degraded",
    ),
    ("remote-workflow-registrations", "Zenoh subscriber undeclare; no Python worker join, native transport has no deadline"),
    ("route-registrations", "in-memory unregister; observed 16ms"),
    (
        "route-registration-registrations",
        "waits for the route worker to close its handles, at most the worker's own 5s; "
        "not registered in the kernel aggregate",
    ),
    ("adapters", "signals workers; observed 24ms"),
    ("lark-events", "closes the event receiver without an aggregate wait budget"),
    ("lifecycle-router", "closes in-memory lifecycle routing without an aggregate wait budget"),
    ("status-refresh", "closes its own short cadence without an aggregate wait budget"),
    ("adapter-operations", "at most eight bounded owned effects; receipt/config fsync has no filesystem deadline"),
    (
        "agent-activity",
        "drains an in-memory queue, then at most one conditional UPDATE per actor "
        "seen since the last 1s maintenance tick; each write is bounded only by "
        "the registry's 5s sqlite busy_timeout",
    ),
    ("inbox", "flushes a sqlite handle"),
    ("inbox-store", "closes that handle"),
    ("usage-cache", "stops a daemon thread"),
    (
        "org-peer-access",
        "closes its OrgFS watches and drains the peer-access actor (2s default); "
        "an in-flight rebuild is one directory read plus one sidecar allow call",
    ),
    (
        "orgfs-runtime",
        "drains only finite blob recoveries; each network query has a 3s timeout, "
        "but total time scales with finite blob size, so there is no honest fixed budget",
    ),
    (
        "teleport-target",
        "closed FIRST, before any domain it uses: undeclares one query handler, "
        "refuses new work, then waits at most the service's own 5s for a receive "
        "already in flight; not registered in the kernel aggregate",
    ),
    ("actor-runtime", "actor engine stop; its actors are daemon threads"),
    ("zenoh-transport", "one admitted close, 15s for logout and 5s for shutdown, outside the aggregate"),
    (
        "forwarding-sidecar",
        "UNBOUNDED after protocol/terminate deadlines: final killed-process wait has no timeout",
    ),
    ("home-lock", "closes the lock stream"),
    ("onboarding-port", "ServingOnboardingGateway.close joins relogin driver threads (5s each) "
     "and recovery (2s) with no kernel aggregate budget; _relogin_lock may wait on OIDC begin"),
)
