"""A service key stored for an Agent is not given to its terminal, and every kind of start says so."""

import pytest

from mobe.cli.output.status import render_agent_list
from .test_missing_session import _listed, _save
from .test_missing_session import ended_member as ended_member

EVENT = 'member.terminal.keys_not_given'


@pytest.mark.parametrize('automatic', [False, True])
@pytest.mark.parametrize('harness', ['claude', 'codex', 'pi', 'agy'])
def test_a_start_names_the_services_whose_keys_were_not_given(app, ended_member, harness, automatic):
    ended_member.create(harness, _save)
    ended_member.withheld += ['forgejo', 'grant.abc']

    result = app.start_agent({'name': 'worker', 'harness': harness}, automatic=automatic)

    assert result['running'] and result['withheldServices'] == ['forgejo', 'grant.abc']
    assert any('forgejo, grant.abc' in text and 'not given' in text for text in result['warnings'])
    row = _listed(app)
    assert row['withheldServices'] == ['forgejo', 'grant.abc']
    assert '保存的 forgejo、grant.abc 密钥没有给到 Agent' in str(render_agent_list({'agents': [row]}))
    noted, = (fields for event, fields in ended_member.logged if event == EVENT)
    assert noted['services'] == ['forgejo', 'grant.abc']


def test_a_start_without_such_keys_says_nothing(app, ended_member):
    ended_member.create('pi', _save)
    app._withheld_services = {'worker': ('forgejo',)}

    result = app.start_agent({'name': 'worker', 'harness': 'pi'})

    assert 'withheldServices' not in result and 'withheldServices' not in _listed(app)
    assert not any(event == EVENT for event, _ in ended_member.logged)
