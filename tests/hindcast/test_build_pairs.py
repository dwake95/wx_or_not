import importlib.util
from pathlib import Path

import pandas as pd

spec = importlib.util.spec_from_file_location(
    "build_pairs", Path(__file__).resolve().parents[2] / "scripts/hindcast/build_pairs.py")
bp = importlib.util.module_from_spec(spec)
spec.loader.exec_module(bp)


def test_obs_flags():
    wx = pd.Series(["-SN", "BLSN", "-FZRA BR", "PL", "-RASN", "SHSN", "FZFG", "", None, "VCSH", "-FZDZ", "RAPL"])
    f = bp.obs_flags(wx)
    assert f.o_snow.tolist() == [1, 0, 0, 0, 1, 1, 0, 0, 0, 0, 0, 0]
    assert f.o_fzra.tolist() == [0, 0, 1, 0, 0, 0, 0, 0, 0, 0, 1, 0]
    assert f.o_ip.tolist() == [0, 0, 0, 1, 0, 0, 0, 0, 0, 0, 0, 1]
    assert f.o_fzfg.tolist() == [0, 0, 0, 0, 0, 0, 1, 0, 0, 0, 0, 0]
