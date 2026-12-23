import json
from unittest.mock import patch

import pytest

from scripts.feedback import approve, phase3, sync
from scripts.feedback import phase3_cloud
from test_phase3 import issue, sample_cloud
from test_pm_safety import many


def review_row(status='需人工检查'):
    rid = 'recReview'
    key = sync.generated_feedback_key(rid)
    return rid, {sync.KEY: key, sync.STATUS: status, sync.ERROR: sync.REVIEW}


def arguments(monkeypatch, tmp_path, key, mode):
    if mode == 'reviewed':
        copy = tmp_path / 'copy.json'
        copy.write_text(json.dumps({'title': 'Fixture title', 'body': 'Fixture body'}), encoding='utf-8')
        args = ['--reviewed', str(copy)]
    else:
        args = ['--existing', '10']
    monkeypatch.delenv('GITHUB_ACTIONS', raising=False)
    monkeypatch.setattr('sys.argv', ['approve', key, *args, '--approve'])


@pytest.mark.parametrize('mode', ['existing', 'reviewed'])
def test_manual_entry_rejects_row_that_is_not_pending(monkeypatch, tmp_path, mode):
    row = review_row('待同步')
    api = sample_cloud()
    api.feedback_records.return_value = [row]
    arguments(monkeypatch, tmp_path, row[1][sync.KEY], mode)
    with patch.object(sync, 'Cloud', return_value=api.cloud), \
            patch.object(phase3_cloud, 'PhaseCloud', return_value=api), \
            patch.object(approve, 'gh', return_value=issue(10)), \
            patch.object(approve, 'publish', return_value=issue(10)) as publish:
        with pytest.raises(sync.Failure, match='not waiting for review'):
            approve.main()
    publish.assert_not_called()
    api.link_reviewed_feedback.assert_not_called()


@pytest.mark.parametrize('failure', ['project', 'table'])
def test_publish_waits_for_project_write_access_and_progress_table(monkeypatch, tmp_path, failure):
    row = review_row()
    api = sample_cloud()
    api.feedback_records.return_value = [row]
    api.cloud.records.return_value = [row]
    arguments(monkeypatch, tmp_path, row[1][sync.KEY], 'reviewed')
    api.progress_table.return_value = None
    board_error = sync.Failure('GITHUB_PROJECT_ACCESS_MISSING') if failure == 'project' else None
    with patch.object(sync, 'Cloud', return_value=api.cloud), \
            patch.object(phase3_cloud, 'PhaseCloud', return_value=api, side_effect=board_error), \
            patch.object(approve, 'publish', return_value=issue(10)) as publish:
        with pytest.raises(sync.Failure, match='GITHUB_PROJECT_ACCESS_MISSING|Missing development progress table'):
            approve.main()
    publish.assert_not_called()
    api.link_reviewed_feedback.assert_not_called()


@pytest.mark.parametrize('existing_count', [15, 16])
def test_pm_limit_blocks_publish_including_new_issue_writes(monkeypatch, tmp_path, existing_count):
    rid, row = review_row()
    api = many(existing_count)
    api.feedback_records.return_value.append((rid, {**row, phase3.PRIORITY: 'P1'}))
    arguments(monkeypatch, tmp_path, row[sync.KEY], 'reviewed')
    new_issue = issue(existing_count + 1)

    def published(*_):
        api.issues.return_value.append(new_issue)
        return new_issue

    with patch.object(sync, 'Cloud', return_value=api.cloud), \
            patch.object(phase3_cloud, 'PhaseCloud', return_value=api), \
            patch.object(approve, 'publish', side_effect=published) as publish:
        with pytest.raises(sync.Failure, match='PM volume blocked'):
            approve.main()
    publish.assert_not_called()
    api.link_reviewed_feedback.assert_not_called()


def test_pending_state_is_rechecked_before_link_write():
    rid, row = review_row('待同步')
    api = sample_cloud()
    api.feedback_records.return_value = [(rid, row)]
    with pytest.raises(sync.Failure, match='not waiting for review'):
        phase3.reviewed_decisions(api, {rid: 10}, check=False)
    api.link_reviewed_feedback.assert_not_called()


@pytest.mark.parametrize('change', ['record', 'issue'])
def test_manual_link_refuses_identity_changes_after_preflight(change):
    rid, row = review_row()
    api = sample_cloud()
    current = {**row, sync.PUBLIC[0]: 'Changed'} if change == 'record' else row
    api.feedback_records.return_value = [(rid, current)]
    issue_id = issue(10)['id'] + (change == 'issue')
    with pytest.raises(sync.Failure, match='changed'):
        phase3.reviewed_decisions(api, {rid: 10}, check=False, expected_link=(rid, row, 10, issue_id))
    api.link_reviewed_feedback.assert_not_called()


def test_repeat_of_completed_manual_link_is_a_noop():
    api = sample_cloud()
    rid, row = api.feedback_records.return_value[0]
    phase3.reviewed_decisions(api, {rid: 10}, check=False, expected_link=(rid, row, 10, issue(10)['id']))
    api.link_reviewed_feedback.assert_not_called()
    api.write_project.assert_not_called()
    api.write_progress.assert_not_called()
