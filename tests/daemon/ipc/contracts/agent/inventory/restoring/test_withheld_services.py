"""A service key stored for an Agent is not given to its terminal, and every kind of start says so."""

import pytest

from .test_missing_session import _listed, _save
from .test_missing_session import ended_member as ended_member

EVENT = 'member.terminal.keys_not_given'


@pytest.mark.parametrize('still', [None, lambda: True], ids=['by hand', 'for a message'])
@pytest.mark.parametrize('harness', ['claude', 'codex', 'pi', 'agy'])
def test_a_start_names_the_services_whose_keys_were_not_given(app, ended_member, harness, still):
    ended_member.create(harness, _save)
    ended_member.withheld += ['forgejo', 'grant.abc']

    result = app.start_agent({'name': 'worker', 'harness': harness}, still=still)

    assert result['running'] and 'withheldServices' not in result
    assert any('forgejo, grant.abc' in text and 'not given' in text for text in result['warnings'])
    assert 'withheldServices' not in _listed(app)
    noted, = (fields for event, fields in ended_member.logged if event == EVENT)
    assert noted['services'] == ['forgejo', 'grant.abc']


def test_a_start_without_such_keys_says_nothing(app, ended_member):
    ended_member.create('pi', _save)

    result = app.start_agent({'name': 'worker', 'harness': 'pi'})

    assert result['running'] and 'not given' not in ' '.join(result.get('warnings', ()))
    assert not any(event == EVENT for event, _ in ended_member.logged)
