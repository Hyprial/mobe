"""contributing-rules and the architecture review must agree on whether ## Architecture is required."""

import importlib.util
import json
from pathlib import Path

import pytest

from scripts.ci import architecture_review as review
from scripts.ci import architecture_review_lockdiff as lockdiff


ROOT = Path(__file__).resolve().parents[5]
SPEC = importlib.util.spec_from_file_location('check_pr_hygiene_section_lockdiff', ROOT / 'scripts/ci/check_pr_hygiene.py')
assert SPEC and SPEC.loader
hygiene = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(hygiene)

LOCK = 'crates/Cargo.lock'
MANIFEST = 'packaging/legal/manifest.json'
SECTION = '## Architecture\n' + '\n'.join(f'- {key}：无' for key in review.architecture_section.KEYS)
NO_SECTION = 'Submitted-by: agent:claude-code\n'


def github_file(filename=LOCK, status='modified', patch=None, additions=3067, deletions=300):
    """One entry of the pulls/N/files list; a null patch stands for an omitted diff, which GitHub sends without the key."""
    return {'filename': filename, 'status': status, 'additions': additions, 'deletions': deletions, 'patch': patch}


def hygiene_exit(tmp_path, body, files):
    (tmp_path / 'body.txt').write_text(body, encoding='utf-8')
    (tmp_path / 'files.json').write_text(json.dumps(files), encoding='utf-8')
    return hygiene.main(['architecture-section', '--body-file', str(tmp_path / 'body.txt'),
                         '--files-file', str(tmp_path / 'files.json')])


def goes_to_model(files):
    """Whether the review actually asks the model about these files; a section is then required."""
    monkeypatch = pytest.MonkeyPatch()
    asked = []
    try:
        monkeypatch.setattr(review, 'actor_turn', lambda *_: review.actor_check.Verdict())
        monkeypatch.setattr(review, 'api', lambda *_args, **_kwargs: 'policy')
        monkeypatch.setattr(review, 'publish', lambda *_args, **_kwargs: pytest.fail('unexpected GitHub write'))
        allowed = {(path, 'modified') for path in lockdiff.ALLOWED_PATHS}
        monkeypatch.setattr(review, 'dependency_change',
                            lambda file, *_: {'path': LOCK} if (file['filename'], file['status']) in allowed else None)

        def ask(*_args, **_kwargs):
            asked.append(True)
            return {'status': 'aligned', 'summary': '.', 'findings': []}

        monkeypatch.setattr(review, 'ask', ask)
        pull = {'base': {'ref': 'dev', 'sha': 'b' * 40}, 'head': {'sha': 'a' * 40}, 'title': 't', 'body': SECTION}
        review.report_for(pull, files)
        return bool(asked)
    finally:
        monkeypatch.undo()


@pytest.mark.parametrize('filename', sorted(lockdiff.ALLOWED_PATHS))
def test_a_patchless_allowed_file_requires_the_section_in_both_checks(tmp_path, filename):
    patchless = github_file(filename)
    assert review.section_required([patchless], NO_SECTION) is True
    assert hygiene_exit(tmp_path, NO_SECTION, [patchless]) == 1
    assert hygiene_exit(tmp_path, SECTION, [patchless]) == 0


def test_only_a_usable_patch_keeps_the_section_optional(tmp_path):
    """A non-null patch whose lines match its counts is a real diff: the review reads text and needs no section."""
    complete = '@@ -1 +1 @@\n-old\n+new'
    usable = github_file(patch=complete, additions=1, deletions=1)
    assert review.section_required([usable], NO_SECTION) is False
    assert hygiene_exit(tmp_path, NO_SECTION, [usable]) == 0


@pytest.mark.parametrize('patch', [None, ''])
def test_an_empty_patch_with_nonzero_counts_counts_as_patchless(patch):
    """null: the diff was omitted. '': an empty text with nonzero additions and deletions is not a diff either."""
    assert review.section_required([github_file(patch=patch)], NO_SECTION) is True


def test_a_truncated_patch_on_an_allowed_file_still_requires_the_section(tmp_path):
    """GitHub can send a patch whose line counts disagree with its own additions and deletions."""
    truncated = github_file(patch='@@ -1 +1 @@\n-old\n+new')
    assert review.section_required([truncated], NO_SECTION) is True
    assert hygiene_exit(tmp_path, NO_SECTION, [truncated]) == 1


def test_the_missing_patch_key_that_github_really_sends_requires_the_section(tmp_path):
    """pulls/N/files leaves the key out for a diff it omits (read from #1610 on 2026-12-23); it is not null."""
    real = {'filename': LOCK, 'status': 'modified', 'additions': 2732, 'deletions': 335, 'changes': 3067, 'sha': 'c' * 40}
    assert review.section_required([real], NO_SECTION) is True
    assert goes_to_model([real])
    assert hygiene_exit(tmp_path, NO_SECTION, [real]) == 1
    assert hygiene_exit(tmp_path, SECTION, [real]) == 0


@pytest.mark.parametrize('status', ['added', 'removed', 'renamed'])
def test_a_lock_file_that_is_not_modified_does_not_require_the_section(tmp_path, status):
    file = github_file(status=status) | {'previous_filename': 'crates/old/Cargo.lock'}
    assert review.section_required([file], NO_SECTION) is False
    assert hygiene_exit(tmp_path, NO_SECTION, [file]) == 0


def test_an_unlisted_patchless_file_does_not_require_the_section(tmp_path):
    other = github_file('assets/large.bin')
    assert review.section_required([other], NO_SECTION) is False
    assert hygiene_exit(tmp_path, NO_SECTION, [other]) == 0


@pytest.mark.parametrize('files', [
    [github_file()],
    [github_file(MANIFEST)],
    [github_file(patch='@@ -1 +1 @@\n-old\n+new')],
    [github_file(patch='@@ -1 +1 @@\n-old\n+new', additions=1, deletions=1)],
    [github_file(status='added')],
    [github_file('assets/large.bin')],
    [github_file(), github_file(patch='@@ -1 +1 @@\n-old\n+new')],
])
def test_both_checks_agree_for_each_file_list(files):
    """Both checks see the same pulls/N/files data."""
    assert review.section_required(files, NO_SECTION) == goes_to_model(files)
