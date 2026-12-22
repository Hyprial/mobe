import json
from importlib import import_module
from unittest.mock import patch

import pytest

with patch.dict('os.environ', {'GITHUB_REPOSITORY': 'fixture-owner/mobe'}):
    import_module('scripts.feedback.sync')


@pytest.fixture(autouse=True)
def feedback_identifiers(monkeypatch):
    monkeypatch.setenv('FEEDBACK_CONFIG', json.dumps({
        'wiki_node_token': 'fixtureWiki',
        'feedback_table_id': 'tblFixtureFeedback',
        'members_table_id': 'tblFixtureMembers',
    }))
