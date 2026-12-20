"""Replay snapshot limits (decision t1rd 2026-12-20).

The base tree passes the byte guard up to 256 MiB; a tree just over the old 128 MiB limit is accepted, one
just over 256 MiB is still refused before any blob is read, and the 30,000-file cap is unchanged.
"""
from __future__ import annotations

import pytest

from scripts.ci import architecture_review_replay as replay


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
