import json

import pytest


@pytest.fixture(autouse=True)
def feedback_identifiers(monkeypatch):
    monkeypatch.setenv('FEEDBACK_CONFIG', json.dumps({
        'wiki_node_token': 'fixtureWiki',
        'feedback_table_id': 'tblFixtureFeedback',
        'members_table_id': 'tblFixtureMembers',
    }))
