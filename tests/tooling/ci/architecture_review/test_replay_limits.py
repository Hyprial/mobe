"""Replay snapshot limits (decision t1rd 2026-12-20).

The base tree passes the byte guard up to 256 MiB; a tree just over the old 128 MiB limit is accepted, one
just over 256 MiB is still refused before any blob is read, and the 30,000-file cap is unchanged.
The review logs the replay subprocess wall time, whether it completes or not, so CI gives an exact number.
"""
from __future__ import annotations

import importlib.util
from pathlib import Path
import subprocess
from types import SimpleNamespace

import pytest

from scripts.ci import architecture_review_replay as replay


ROOT = Path(__file__).resolve().parents[4]
MIB = 1024 * 1024


class _Read(Exception):
    """The size guard passed and the replay went on to read the blobs."""


def _tree(total_bytes: int, files: int = 4) -> list:
    size, rest = divmod(total_bytes, files)
    return [replay.Blob('100644', f'{index:040x}', size + (rest if index == 0 else 0)) for index in range(files)]


def _refuse_reads(monkeypatch):
    def git(*_args, **_kwargs):
        raise _Read

    monkeypatch.setattr(replay, 'git', git)


def test_limits_are_pinned():
    assert replay.TREE_BYTES == 256 * MIB
    assert replay.MANIFEST_BYTES == 256 * 1024


def test_a_base_tree_just_over_the_old_128_mib_limit_is_read(monkeypatch):
    _refuse_reads(monkeypatch)
    with pytest.raises(_Read):
        replay.blobs('.', _tree(128 * MIB + 1))


def test_a_base_tree_at_the_limit_is_read(monkeypatch):
    _refuse_reads(monkeypatch)
    with pytest.raises(_Read):
        replay.blobs('.', _tree(256 * MIB))


def test_a_base_tree_over_256_mib_is_refused_before_reading(monkeypatch):
    _refuse_reads(monkeypatch)
    with pytest.raises(ValueError, match='exceeds the supported snapshot size'):
        replay.blobs('.', _tree(256 * MIB + 1))


def test_the_file_count_cap_stays_at_30000():
    baseline = {f'f{index}.py': replay.Blob('100644', f'{index:040x}', 1) for index in range(30_001)}
    with pytest.raises(ValueError, match='too many files'):
        replay.replay_changes('.', baseline, {'rules': []}, [])


def _review():
    spec = importlib.util.spec_from_file_location('architecture_review_timing', ROOT / 'scripts/ci/architecture_review.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


PULL = {'base': {'sha': 'b' * 40}, 'head': {'sha': 'h' * 40}, 'merge_commit_sha': 'm' * 40}


def _clock(review, monkeypatch, *ticks):
    values = iter(ticks)
    monkeypatch.setattr(review, 'time', SimpleNamespace(monotonic=lambda: next(values)))


@pytest.mark.parametrize('ci', [None, 'true'])
def test_replay_child_environment_is_an_exact_allowlist(monkeypatch, ci):
    review = _review()
    expected = {key: f'fixture-{key}' for key in ('PATH', 'LANG', 'HOME', 'TMPDIR')}
    for key, value in expected.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setenv('GH_TOKEN', 'fixture-token')
    monkeypatch.setenv('ANTHROPIC_API_KEY', 'fixture-key')
    if ci is None:
        monkeypatch.delenv('GITHUB_ACTIONS', raising=False)
    else:
        monkeypatch.setenv('GITHUB_ACTIONS', ci)
        expected['GITHUB_ACTIONS'] = ci
    expected['GIT_TERMINAL_PROMPT'] = '0'

    def run(*_args, env, **_kwargs):
        assert env == expected
        return SimpleNamespace(stdout='{"summary": {}}')

    monkeypatch.setattr(review.subprocess, 'run', run)
    assert review.run_replay('m.json', PULL, []) == {'summary': {}}


def test_a_completed_replay_reports_its_wall_time(monkeypatch, capsys):
    review = _review()
    _clock(review, monkeypatch, 10.0, 13.25)
    monkeypatch.setattr(review.subprocess, 'run', lambda *_a, **_k: SimpleNamespace(stdout='{"summary": {}}'))
    assert review.run_replay('m.json', PULL, []) == {'summary': {}}
    assert 'LibCST replay wall time: 3.2 s (completed)' in capsys.readouterr().out


def test_a_replay_past_the_timeout_still_reports_its_wall_time(monkeypatch, capsys):
    review = _review()
    _clock(review, monkeypatch, 5.0, 105.0)

    def run(*_args, **_kwargs):
        raise subprocess.TimeoutExpired('replay', 100)

    monkeypatch.setattr(review.subprocess, 'run', run)
    with pytest.raises(ValueError, match='did not complete'):
        review.run_replay('m.json', PULL, [])
    assert 'LibCST replay wall time: 100.0 s (did not complete)' in capsys.readouterr().out
