"""Count GitHub API traffic during a read-only reconciliation."""

import json
from contextlib import contextmanager
from contextvars import ContextVar
from time import monotonic


_check_requests: ContextVar[tuple[dict[str, int], dict[str, int]] | None] = ContextVar(
    'feedback_check_requests', default=None,
)


@contextmanager
def report_check_requests():
    totals = {'rest_requests': 0, 'graphql_requests': 0, 'anonymous_requests': 0}
    remaining = {}
    started = monotonic()
    active = _check_requests.set((totals, remaining))
    try:
        yield
    finally:
        _check_requests.reset(active)
    print('GitHub check requests:', json.dumps({
        **totals, 'total_requests': sum(totals.values()), 'remaining': remaining,
        'elapsed_seconds': round(monotonic() - started, 2),
    }, sort_keys=True), flush=True)


def open_request(opener, request, *, timeout):
    measurement = _check_requests.get()
    if measurement is None or request.host != 'api.github.com':
        return opener.open(request, timeout=timeout)
    totals, remaining = measurement
    authenticated = request.has_header('Authorization')
    resource = 'graphql' if request.selector == '/graphql' else 'rest'
    totals[f'{resource}_requests' if authenticated else 'anonymous_requests'] += 1
    response = opener.open(request, timeout=timeout)
    if authenticated:
        value = response.headers.get('x-ratelimit-remaining', '')
        if value.isascii() and value.isdecimal() and len(value) <= 9:
            remaining[resource] = int(value)
    return response
