from dataclasses import replace

import pytest

from mobe.core.edge.api.request_catalog.registry import METHOD_REGISTRY
from mobe.kernel import DaemonRequestError, MethodSpecError, export_openapi, ipc_errors


def test_subscription_declares_exactly_one_read_only_stream():
    streams = [spec for spec in METHOD_REGISTRY.specs if spec.mode == 'server-stream']
    assert [spec.name for spec in streams] == ['daemon.subscribe']
    spec = streams[0]
    assert spec.http_exposed and not spec.mutates and spec.retry == 'safe'
    assert spec.audience == ('local-operator',)
    operation = export_openapi(streams)['paths']['/daemon/request/daemon.subscribe']['post']
    assert set(operation['responses']['200']['content']) == {'text/event-stream'}
    params = operation['requestBody']['content']['application/json']['schema']
    assert set(params['properties']) == {'conversationId', 'directPeer', 'agents', 'groups'}
    assert params['additionalProperties'] is False
    with pytest.raises(MethodSpecError):
        export_openapi([replace(spec, mutates=True, retry='never')])
    with pytest.raises(DaemonRequestError) as refused:
        METHOD_REGISTRY.invoke(None, spec.name, {})
    assert refused.value.code == ipc_errors.INVALID_ARGUMENT
