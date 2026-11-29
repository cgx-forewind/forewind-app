"""Phase-2 unit tests: alert-evidence logic, false-alarm-budget calibration and the per-channel model wrapper.

These tests exercise LOGIC on small constructed arrays (they are not model results). Tests against the trained
artifacts are in test_models.py.
"""
from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from ml.inference import evidence as evd
from ml.inference.engine import ChannelModel


def test_hysteresis_enters_holds_and_exits():
    p = np.array([0, 0, 2, 0.9, 0.9, 0.1, 0.1, 0.1, 0.1, 2, 0.1], dtype=float)
    st = evd.hysteresis(p, enter=1.0, exit_thr=0.8, hold=3)
    # raised at index 2; values between exit and enter keep it; cleared only after 3 consecutive rows below 0.8
    assert st.tolist() == [False, False, True, True, True, True, True, False, False, True, True]


def test_hysteresis_no_evidence_keeps_state_and_does_not_count_towards_exit():
    p = np.array([2, np.nan, np.nan, 0.1, np.nan, 0.1, 0.1, 0.1], dtype=float)
    st = evd.hysteresis(p, 1.0, 0.8, hold=3)
    assert st.tolist() == [True, True, True, True, True, True, False, False]
    assert not evd.hysteresis(np.full(5, np.nan), 1.0, 0.8, 3).any()


def test_longer_cooldown_merges_repeated_onsets():
    p = np.tile(np.r_[np.full(5, 2.0), np.full(10, 0.0)], 4)
    short = evd.onsets(evd.hysteresis(p, 1.0, 0.8, hold=3))
    long = evd.onsets(evd.hysteresis(p, 1.0, 0.8, hold=50))
    assert short == 4 and long == 1  # deduplication: one alert instead of four


def test_one_sided_statistic_ignores_colder_than_expected():
    z = np.full(400, -3.0)
    assert np.nanmax(evd.statistic(z, {"stat": "mean24", "side": "pos"})) == 0.0
    assert np.nanmax(evd.statistic(z, {"stat": "mean24", "side": "abs"})) == pytest.approx(3.0)
    assert np.nanmax(evd.statistic(z, {"stat": "cusum", "side": "pos"})) == 0.0


def test_statistic_needs_six_hours_of_evidence():
    z = np.full(200, np.nan)
    z[:20] = 5.0  # only 20 valid rows (< 36)
    for stat in ("mean24", "ewma", "cusum"):
        assert np.isnan(evd.statistic(z, {"stat": stat, "side": "pos"})).all()


def test_red_score_uses_only_reliable_bearing_channels():
    n = 10
    E = {"bearing_ok": np.full(n, 0.2), "bearing_unreliable": np.full(n, 9.0), "oil_reliable": np.full(n, 7.0)}
    reliable = {"bearing_ok": True, "bearing_unreliable": False, "oil_reliable": True}
    bearing = {"bearing_ok": True, "bearing_unreliable": True, "oil_reliable": False}
    score, red, lead = evd.aggregate(E, {"agg": "max"}, reliable, bearing)
    assert score[0] == 9.0 and list(E)[lead[0]] == "bearing_unreliable"  # may drive a yellow (needs human approval)
    assert red[0] == pytest.approx(0.2)  # ... but can never drive a red / automatic dispatch
    w, _, _ = evd.aggregate(E, {"agg": "weighted", "advisory_weight": 0.5}, reliable, bearing)
    assert w[0] == 7.0
    ro, _, _ = evd.aggregate(E, {"agg": "reliable_only"}, reliable, bearing)
    assert ro[0] == 7.0


def test_aggregate_without_evidence_is_nan():
    E = {"a": np.array([np.nan, 1.0]), "b": np.array([np.nan, np.nan])}
    score, red, lead = evd.aggregate(E, {"agg": "max"}, {"a": True, "b": True}, {"a": True, "b": False})
    assert np.isnan(score[0]) and lead[0] == -1 and score[1] == 1.0


def test_operating_gate_masks_non_producing_rows():
    n = 300
    g = pd.DataFrame({"z_x": np.full(n, 4.0), "resid_x": np.full(n, 4.0), "power": np.full(n, 0.5), "operating": np.r_[np.ones(150, bool), np.zeros(150, bool)]})
    zz = evd.scaled_residual(g, "x", {"scale": "fixed", "gate": "operating"}, {"sigma": 1.0}, 1.0)
    assert not np.isnan(zz[10:150]).any() and np.isnan(zz[150:]).all()


def test_regime_scaling_uses_the_load_bin_table():
    g = pd.DataFrame({"z_x": np.ones(4), "resid_x": np.full(4, 2.0), "power": np.array([0.0, 0.2, 0.6, 0.9]), "operating": np.ones(4, bool)})
    st = {"sigma": 1.0, "regime": [[0.0, 1.0], [1.0, 1.0], [0.0, 2.0], [2.0, 0.5]]}
    zz = evd.scaled_residual(g, "x", {"scale": "regime", "gate": "none"}, st, 1.0)
    assert zz.tolist() == [2.0, 1.0, 1.0, 0.0]


def test_risk_index_bands_are_not_probabilities():
    th = {"yellow": 1.0, "red": 2.0, "healthy_median": 0.2}
    p = np.array([0.2, 1.0, 50.0, np.nan])
    ri = evd.risk_index(p, np.array([0.0, 0.0, 0.0, 0.0]), np.array([0, 1, 1, 0]), th)
    assert ri[0] == 0.0 and ri[1] == pytest.approx(0.35) and ri[2] < 0.75 and np.isnan(ri[3])  # yellow can never display as red
    assert evd.risk_index(np.array([1.5]), np.array([2.0]), np.array([2]), th)[0] == pytest.approx(0.75)


def test_budget_calibration_respects_the_false_alarm_budget():
    from ml.training import benchmark_alerts as ba

    rng = np.random.RandomState(0)
    n = 6 * 24 * 365  # one turbine-year of 10-minute rows
    p = np.abs(rng.normal(size=n)).cumsum() % 3.0  # an arbitrary bounded series with many excursions
    sc = {"series": {"s": {"p": p, "healthy": np.ones(n, bool)}}}
    design = dict(evd.BASELINE_DESIGN)
    for budget in (1.0, 5.0, 20.0):
        c = ba.calibrate(sc, "p", budget, design)
        assert c["rate"] <= budget
    assert ba.calibrate(sc, "p", 1.0, design)["threshold"] >= ba.calibrate(sc, "p", 20.0, design)["threshold"]


@pytest.mark.parametrize("kind", ["xgboost", "xgb_quantile", "lightgbm", "catboost", "regime"])
def test_channel_model_roundtrip_all_kinds(kind, tmp_path):
    """Every supported model family saves to a native (non-pickle) file, reloads, predicts identically and yields
    TreeSHAP contributions that sum to the prediction."""
    from ml.training import benchmark_nbm as bn
    from ml.training.train_normal_behavior import _channel_model
    from ml.common import NBM_FEATURES

    rng = np.random.RandomState(1)
    X = rng.normal(size=(6000, len(NBM_FEATURES))).astype(np.float32)
    y = (20 + 3 * X[:, 0] - 2 * X[:, 1] + rng.normal(scale=0.1, size=len(X))).astype(np.float32)
    load = rng.uniform(0, 1, len(X))
    spec = {"xgboost": {"kind": "xgboost", "params": {"max_depth": 3}, "n_estimators": 20}, "xgb_quantile": {"kind": "xgb_quantile", "n_estimators": 20},
            "lightgbm": {"kind": "lightgbm", "n_estimators": 20}, "catboost": {"kind": "catboost", "n_estimators": 20},
            "regime": {"kind": "regime", "max_depth": 3, "n_estimators": {"idle": 10, "partial": 10, "high": 10}}}[kind]
    cm = _channel_model(bn.refit(spec, X, y, load))
    files = cm.save(tmp_path, "ch")
    assert files and all((tmp_path / f).exists() and not f.endswith((".pkl", ".joblib")) for f in files)
    back = ChannelModel.load(kind, "ch", NBM_FEATURES, lambda name: tmp_path / name)
    a, b = cm.predict(X[:50], load[:50]), back.predict(X[:50], load[:50])
    assert np.allclose(a, b, atol=1e-4)
    assert np.corrcoef(b, y[:50])[0, 1] > 0.8
    contrib = np.asarray(back.predict(X[:1], load[:1], contrib=True)).reshape(-1, len(NBM_FEATURES) + 1)
    row = contrib[1] if kind == "xgb_quantile" and len(contrib) > 1 else contrib[0]
    assert row.sum() == pytest.approx(float(b[0]), abs=1e-2)
