import io
import time
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timedelta, timezone
from email.message import Message
from email.utils import format_datetime
from functools import partial
from http.client import IncompleteRead
from urllib.error import HTTPError, URLError
from unittest.mock import Mock, call, patch

from scripts.feedback import http_transport, phase3_runner, sync


REST = 'https://api.github.com/fixture?secret=fixture-private-url'
PRIVATE = 'fixture-private-body'


def http_error(status, retry_after=None):
    headers = Message()
    if retry_after is not None:
        headers['Retry-After'] = retry_after
    return HTTPError(REST, status, PRIVATE, headers, io.BytesIO(b'{"code":123,"msg":"fixture-private-body"}'))


def good(body=b'{}'):
    return io.BytesIO(body)


class HttpRetries(unittest.TestCase):
    def invoke(self, operation, outcomes):
        opener = Mock()
        opener.open.side_effect = outcomes
        stdout, stderr = io.StringIO(), io.StringIO()
        with (patch.object(sync, 'build_opener', return_value=opener), patch.object(http_transport, 'sleep') as sleep,
              patch.object(phase3_runner, 'run', side_effect=lambda *_: operation()),
              redirect_stdout(stdout), redirect_stderr(stderr)):
            result = phase3_runner.main(['sync'])
        output = stdout.getvalue() + stderr.getvalue()
        for private in (PRIVATE, 'fixture-private-url', 'fixture-token'):
            self.assertNotIn(private, output)
        return result, opener.open.call_count, sleep.call_args_list, output

    def test_retry_delays_do_not_patch_the_process_wide_clock(self):
        original = time.sleep
        observed = []

        def read():
            observed.append(time.sleep)
            return sync.request('GitHub issue', REST)

        self.assertEqual(self.invoke(read, [http_error(503), good()])[:3], (0, 2, [call(1)]))
        self.assertEqual(observed, [original])

    def test_read_retries_rate_limit_and_disconnection(self):
        read = partial(sync.request, 'GitHub issue', REST, 'fixture-token')
        result, attempts, delays, _ = self.invoke(read, [http_error(429, '3'),
                                                        URLError(ConnectionResetError(PRIVATE)), good()])
        self.assertEqual((result, attempts, delays), (0, 3, [call(3), call(2)]))

    def test_attempts_are_bounded_and_error_is_sanitized(self):
        read = partial(sync.request, 'GitHub issue', REST, 'fixture-token')
        result, attempts, delays, output = self.invoke(read, [http_error(503) for _ in range(4)])
        self.assertEqual((result, attempts, delays), (1, 3, [call(1), call(2)]))
        self.assertIn('FEEDBACK_HTTP_ERROR service=github-rest phase=read status=503', output)

    def test_interrupted_response_body_retries_and_closes_the_stream(self):
        class Broken(io.BytesIO):
            def read(self, *args):
                raise IncompleteRead(b'fixture-private-body')

        stream = Broken()
        read = partial(sync.request, 'GitHub issue', REST)
        self.assertEqual(self.invoke(read, [stream, good()])[:3], (0, 2, [call(1)]))
        self.assertTrue(stream.closed)

    def test_http_date_and_long_retry_after(self):
        read = partial(sync.request, 'GitHub issue', REST)
        later = format_datetime(datetime.now(timezone.utc) + timedelta(seconds=12), usegmt=True)
        result, attempts, delays, _ = self.invoke(read, [http_error(503, later), good()])
        self.assertEqual((result, attempts), (0, 2))
        self.assertGreaterEqual(delays[0].args[0], 10)
        self.assertEqual(self.invoke(read, [http_error(429, '600'), good()])[:3], (1, 1, []))

    def test_permanent_http_error_and_invalid_json_are_not_retried(self):
        for outcome in (http_error(403), good(b'not JSON')):
            read = partial(sync.request, 'GitHub issue', REST)
            self.assertEqual(self.invoke(read, [outcome, good()])[:3], (1, 1, []))

    def test_graphql_query_and_feishu_batch_get_are_reads(self):
        cloud = sync.Cloud.__new__(sync.Cloud)
        cloud.access = cloud.project_token = 'fixture-token'
        for read, response in (
            (lambda: cloud.gql('query { viewer { login } }'), good(b'{"data":{"viewer":{}}}')),
            (lambda: cloud.feishu('base/v3/bases/fixture/tables/tblFixture/records/batch_get', {}),
             good(b'{"code":0}')),
        ):
            self.assertEqual(self.invoke(read, [IncompleteRead(b'fixture-private-body'), response])[:3],
                             (0, 2, [call(1)]))

    def test_mutations_and_token_acquisition_are_never_retried(self):
        cloud = sync.Cloud.__new__(sync.Cloud)
        cloud.access = cloud.project_token = 'fixture-token'
        for write, service, phase in (
            (lambda: sync.request('GitHub assignees', REST, 'fixture-token', {}, method='PATCH'), 'github-rest', 'write'),
            (lambda: cloud.gql('mutation { fixture }'), 'github-graphql', 'write'),
            (lambda: cloud.feishu('base/v3/bases/fixture/tables/tblFixture/records/batch_update', {}), 'feishu', 'write'),
            (lambda: cloud.feishu('auth/v3/tenant_access_token/internal', {}), 'feishu', 'token'),
        ):
            with self.subTest(service=service, phase=phase):
                result, attempts, delays, output = self.invoke(write, [http_error(503), good()])
                self.assertEqual((result, attempts, delays), (1, 1, []))
                self.assertIn(f'FEEDBACK_HTTP_ERROR service={service} phase={phase} status=503', output)
                self.assertEqual(self.invoke(write, [ConnectionResetError(PRIVATE), good()])[:3], (1, 1, []))
