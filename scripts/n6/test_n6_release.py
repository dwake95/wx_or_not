"""The N6 exports read one named snapshot only: never a live table, never an unlisted model file."""
import hashlib
import json
import pickle
import re
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import common  # noqa: E402


def manifest(tmp_path, sha):
    (tmp_path / 'releases').mkdir()
    (tmp_path / 'm').mkdir()
    (tmp_path / 'releases/S-T.json').write_text(json.dumps(dict(
        snapshot_id='S-T', layout='public_prefix', table_prefix='snap_t__', model_dir='m',
        read_from=['public.snap_t__training_cases', 'public.snap_t__training_candidates'],
        models=[dict(file='selector_temperature_2m_error.pkl', sha256=sha)])))


def test_sql_names_only_snapshot_tables(tmp_path):
    manifest(tmp_path, 'x')
    rel = common.Release('S-T', root=tmp_path)
    tables = re.findall(r'(?:FROM|JOIN)\s+(\S+)', common.cases_sql(rel))
    assert tables == ['public.snap_t__training_cases', 'public.snap_t__training_candidates']


def test_unlisted_table_refused(tmp_path):
    manifest(tmp_path, 'x')
    with pytest.raises(KeyError):
        common.Release('S-T', root=tmp_path).table('lattice_exclusions')


def test_model_hash_must_match_manifest(tmp_path):
    b = pickle.dumps(dict(objective='error', train_on='resolved', holdout='2026-09-01'))
    manifest(tmp_path, 'wrong')
    (tmp_path / 'm/selector_temperature_2m_error.pkl').write_bytes(b)
    with pytest.raises(ValueError):
        common.selector('temperature_2m', common.Release('S-T', root=tmp_path))


def test_prereg_hash_is_enforced(tmp_path):
    b = pickle.dumps(dict(objective='error', train_on='resolved', holdout='2026-09-01'))
    manifest(tmp_path, hashlib.sha256(b).hexdigest())      # matches the manifest, not the pre-registration
    (tmp_path / 'm/selector_temperature_2m_error.pkl').write_bytes(b)
    with pytest.raises(ValueError):
        common.selector('temperature_2m', common.Release('S-T', root=tmp_path))
