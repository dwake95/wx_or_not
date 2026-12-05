"""Selector bookkeeping (score_hindcast.apply_selectors): the model recorded for each
selected row must be the model whose forecast was actually used, including fallbacks."""
import importlib.util
from pathlib import Path

import numpy as np
import pandas as pd

spec = importlib.util.spec_from_file_location(
    "score_hindcast", Path(__file__).resolve().parents[2] / "scripts/hindcast/score_hindcast.py")
S = importlib.util.module_from_spec(spec)
spec.loader.exec_module(S)


def _frame():
    rows = []
    for day in range(40):
        D = pd.Timestamp("2025-01-01") + pd.Timedelta(days=day)
        for lead in (6, 30):
            for m, good in (("A", 1.0), ("B", 0.0)):
                if m == "B" and lead == 30 and day >= 35:
                    continue  # B missing at some keys -> selectors that pick B must fall back
                rows.append(dict(station="X", decision_time=D, valid_key=D + pd.Timedelta(hours=lead),
                                 lead_h=float(lead), model=m, regime="calm_d",
                                 split="train" if day < 30 else "test",
                                 h=0.0, m=0.0, fa=0.0, n=1.0,
                                 inband=good if lead == 6 else 1.0 - good, f_val=hash(m) % 7))
    d = pd.DataFrame(rows)
    d["lead_bin"] = S.lead_bin(d.lead_h.values)
    return d


def test_selected_model_matches_used_forecast():
    d = _frame()
    sel, info = S.apply_selectors(d, "inband", ["A", "B"], (1, 48))
    lut = d.set_index(["station", "decision_time", "valid_key", "model"]).f_val
    got = lut.reindex(pd.MultiIndex.from_frame(sel[["station", "decision_time", "valid_key", "model"]]))
    assert got.notna().all()
    assert np.array_equal(got.values, sel.f_val.values)
    assert info["b"] == {"1-24h": "A", "25-48h": "B"}
    # where B is missing in bin 25-48h, selector b fell back to a's model
    late = sel[(sel.selector == "b") & (sel.lead_bin == "25-48h") & (sel.decision_time >= "2025-02-05")]
    assert (late.model == info["a"]).all() and len(late) == 5


def test_score_from_scalar_and_series():
    assert np.isnan(S.score_from(pd.Series(dict(h=0, m=0, fa=0)), "csi"))
    assert S.score_from(pd.Series(dict(h=1, m=1, fa=2)), "csi") == 0.25
