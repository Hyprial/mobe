"""Bounded retries for explicitly read-only GitHub and Feishu operations."""

import json
from collections.abc import Callable
from email.utils import parsedate_to_datetime
from http.client import IncompleteRead
from time import sleep, time
from urllib.error import HTTPError, URLError
from urllib.request import Request

from .github_requests import open_request


_DISCONNECTED = (ConnectionError, TimeoutError, IncompleteRead)
_FEISHU_TOKEN = '/open-apis/auth/v3/tenant_access_token/internal'
_MAX_RETRY_DELAY = 30


def make_request(url, token, body, method):
    headers = {'Content-Type': 'application/json', 'User-Agent': 'mobe-feedback-sync'}
    if token:
        headers['Authorization'] = 'Bearer ' + token
    data = None if body is None else json.dumps(body).encode()
    return Request(url, data=data, headers=headers, method=method)


def operation(request):
    path = request.selector.partition('?')[0]
    method = request.get_method()
    if request.host == 'api.github.com':
        if path == '/graphql':
            query = json.loads(request.data or '{}').get('query', '')
            return 'github-graphql', 'read' if query.lstrip().startswith(('query ', 'query(', '{')) else 'write'
        return 'github-rest', 'read' if method in ('GET', 'HEAD') else 'write'
    if request.host == 'open.feishu.cn':
        if path == _FEISHU_TOKEN:
            return 'feishu', 'token'
        reads = method in ('GET', 'HEAD') or (
            method == 'POST' and path.startswith('/open-apis/base/v3/bases/') and path.endswith('/records/batch_get')
        )
        return 'feishu', 'read' if reads else 'write'
    return 'unknown', 'other'


def retry_delay(error, default):
    if isinstance(error, HTTPError):
        if error.code != 429 and not 500 <= error.code <= 599:
            return None
        value = (error.headers or {}).get('Retry-After', '').strip()
        if value.isascii() and value.isdecimal():
            delay = int(value) if len(value) <= 4 else _MAX_RETRY_DELAY + 1
        else:
            try:
                delay = parsedate_to_datetime(value).timestamp() - time()
            except (ValueError, TypeError, OverflowError, OSError):
                delay = default
        return max(default, delay) if delay <= _MAX_RETRY_DELAY else None
    reason = error.reason if isinstance(error, URLError) else error
    return default if isinstance(reason, _DISCONNECTED) else None


def fetch[T](opener, request, consume: Callable[..., T], *, phase) -> T:
    attempt = 0
    while True:
        try:
            with open_request(opener, request, timeout=25) as response:
                return consume(response)
        except (OSError, IncompleteRead) as error:
            delay = retry_delay(error, 2**attempt) if attempt < 2 and phase == 'read' else None
            if delay is None:
                raise
            if isinstance(error, HTTPError):
                error.close()
            sleep(delay)
            attempt += 1


def feishu_error_code(error):
    try:
        payload = json.load(error)
        if isinstance(payload, dict) and type(payload.get('code')) is int:
            return payload['code']
    except (AttributeError, ValueError, OSError, IncompleteRead):
        pass
    return None


def public_context(service, phase, status=None):
    status = status if type(status) is int and 100 <= status <= 599 else 'none'
    return f' service={service} phase={phase} status={status}'
