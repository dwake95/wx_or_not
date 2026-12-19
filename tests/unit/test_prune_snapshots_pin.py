"""A pinned snapshot survives retention.

A snapshot is a physical ~48 GB copy, so prune_snapshots.py keeps only the
newest two. That rule is right for ordinary snapshots and wrong for one that a
published figure was computed on: S-2026-12-16 holds the hindcast rows the
eoir-tda N6 result was measured against, and cutting any third snapshot would
have dropped it automatically. The manifest said DO NOT DELETE in prose, which
protects nothing -- the script never read it.

These tests cover the decision, not the dropping: plan() is pure, so the policy
can be checked without a database and without 48 GB of fixture. What must hold
is that a pin outranks age, outranks --keep, and does not spend a keep slot --
pinning the old snapshot must not silently evict the current one, which would
trade one irreplaceable loss for another.
"""
import json

import pytest

from scripts.prune_snapshots import pin_reason, plan, releases

A = 'snap_2026_12_14'   # oldest
B = 'snap_2026_12_16'   # the one that matters
C = 'snap_2026_12_18'
D = 'snap_2026_12_20'   # newest


def _rel(*pinned):
    """A releases()-shaped dict: every snapshot known, some pinned."""
    return {s: {'id': s, 'created_at': s.replace('snap_', '').replace('_', '-'),
                'pinned': ('because a published figure depends on it'
                           if s in pinned else None)}
            for s in (A, B, C, D)}


def test_pin_outranks_age():
    """The pinned snapshot is kept even as the oldest of four, at keep=1."""
    pinned, keep, drop = plan([A, B, C, D], _rel(B), keep=1)
    assert pinned == [B]
    assert B not in drop
    assert keep == [D]
    assert sorted(drop) == [A, C]


def test_pin_does_not_spend_a_keep_slot():
    """Pinning the old one must not evict the newest two.

    The regression this guards: counting the pin inside the keep window would
    have kept {B, D} and dropped C -- discarding the current snapshot to
    preserve the superseded one.
    """
    pinned, keep, drop = plan([A, B, C, D], _rel(B), keep=2)
    assert keep == [D, C]
    assert drop == [A]
    assert B in pinned and B not in drop


def test_unpinned_retention_is_unchanged():
    """With no pin, the newest N survive and the rest go -- as before."""
    pinned, keep, drop = plan([A, B, C, D], _rel(), keep=2)
    assert pinned == []
    assert keep == [D, C]
    assert sorted(drop) == [A, B]


def test_every_pinned_snapshot_survives_any_keep():
    for k in (0, 1, 2, 3, 4):
        pinned, keep, drop = plan([A, B, C, D], _rel(B, C), keep=k)
        assert B not in drop and C not in drop, f'dropped a pin at keep={k}'


@pytest.mark.parametrize('doc,expected', [
    ({'do_not_prune': 'N6 provenance'}, 'N6 provenance'),
    ({'do_not_prune': True}, 'pinned (no reason recorded)'),
    ({'do_not_prune': False}, None),
    ({'do_not_prune': ''}, None),
    ({}, None),
    # The spelling that was already in the manifest before the script read any
    # marker at all. Honored so that file is protected as written.
    ({'data_correction': {'do_not_delete': 'KEEP THIS SNAPSHOT.'}},
     'KEEP THIS SNAPSHOT.'),
    ({'data_correction': {}}, None),
    ({'data_correction': None}, None),
])
def test_pin_reason_spellings(doc, expected):
    assert pin_reason(doc) == expected


def test_the_real_manifest_is_pinned():
    """S-2026-12-16 in this repo is pinned. Guards the file, not the logic.

    If someone edits that manifest and drops the marker, this fails here rather
    than silently on a Sunday at 23:30.
    """
    rel = releases()
    mine = [v for v in rel.values() if v['id'] == 'S-2026-12-16']
    assert mine, 'S-2026-12-16 manifest is missing from releases/'
    assert mine[0]['pinned'], 'S-2026-12-16 is no longer pinned'
