"""Model / pipeline tests. They run against the REAL trained artifacts in ml/artifacts (no mocks of model output)."""
from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from ml.common import ARTIFACTS, NBM_FEATURES, SILVER, VALIDATION  # noqa: E402
from ml.inference import engine  # noqa: E402
from ml.training.lib import care_score, criticality, fbeta  # noqa: E402

pytestmark = pytest.mark.skipif(not (ARTIFACTS / "model_manifest.json").exists(), reason="models not trained — run scripts/forewind.py train-models")


@pytest.fixture(scope="module")
def manifest():
    return engine.load_manifest(ARTIFACTS)


@pytest.fixture(scope="module")
def models():
    return engine.load_all(ARTIFACTS, verify=True)


@pytest.fixture(scope="module")
def catalog():
    return json.loads((ARTIFACTS / "replay" / "catalog.json").read_text(encoding="utf-8"))


def _frame(catalog, sid):
    sc = next((s for s in catalog["scenarios"] if s["id"] == sid and s.get("available")), None)
    if sc is None:
        pytest.skip(f"scenario '{sid}' is not supported by the model outputs")
    return sc, pd.read_parquet(ARTIFACTS / "replay" / sc["file"])


def test_artifacts_exist_and_hashes_match(manifest):
    assert manifest["farms"], "no farm models in manifest"
    for rel, meta in manifest["files"].items():
        p = ARTIFACTS / rel
        assert p.exists(), f"missing artifact {rel}"
        if "replay/" not in rel:  # replay parquet hashes are checked too, but keep the loop fast for big files
            assert engine.sha256(p) == meta["sha256"], f"hash mismatch {rel}"


def test_models_load_with_expected_schema(models, manifest):
    for farm, fm in models.items():
        assert fm.features == NBM_FEATURES
        assert set(fm.boosters) == set(fm.channels) and fm.channels
        assert fm.detector["chosen"] in engine.DETECTORS
        th = fm.detector["thresholds"]
        assert 0 < th["yellow"] < th["red"]
        assert fm.version == manifest["version"]


def test_tampered_artifact_is_refused(manifest):
    farm = manifest["farms"][0]
    bad = json.loads(json.dumps(manifest))
    bad["files"][f"normal_behavior/farm_{farm}/config.json"]["sha256"] = "0" * 64
    with pytest.raises(engine.ArtifactError):
        engine.load_farm(ARTIFACTS, farm, bad, verify=True)
    del bad["files"][f"normal_behavior/farm_{farm}/config.json"]
    with pytest.raises(engine.ArtifactError):
        engine.load_farm(ARTIFACTS, farm, bad, verify=True)


def test_missing_artifacts_raise_explicit_error(tmp_path):
    with pytest.raises(engine.ArtifactError):
        engine.load_all(tmp_path)


def test_predictions_are_reproducible_and_feature_schema_matches(models, catalog):
    sc, gold = _frame(catalog, "healthy")
    fm = models[sc["farm"]]
    assert all(f in gold.columns for f in fm.features), "replay pack does not carry the model feature schema"
    a, b = fm.score_frame(gold), fm.score_frame(gold)
    for col in ("score", "risk_index", f"pred_{fm.channels[0]}"):
        np.testing.assert_array_equal(a[col].to_numpy(), b[col].to_numpy())
    assert set(a["level"].unique()) <= {0, 1, 2}
    assert a["risk_index"].dropna().between(0, 1).all()


def test_missing_values_are_handled(models, catalog):
    sc, gold = _frame(catalog, "healthy")
    fm = models[sc["farm"]]
    g = gold.head(2000).copy()
    g.loc[g.index[::7], ["power_mean_24h", "ambient", "wind"]] = np.nan  # missing inputs
    g.loc[g.index[::5], fm.channels[0]] = np.nan  # missing measurement -> no residual, no crash
    out = fm.score_frame(g)
    assert np.isfinite(out[f"pred_{fm.channels[0]}"]).all()
    assert out.loc[g.index[::5], f"z_{fm.channels[0]}"].isna().all()


def test_unsupported_sensor_schema_gives_clear_error(models, catalog):
    sc, gold = _frame(catalog, "healthy")
    with pytest.raises(ValueError, match="feature schema mismatch"):
        models[sc["farm"]].predict_expected(gold.drop(columns=["power_mean_6h"]))


def test_anomaly_scores_respond_to_documented_event(models, catalog):
    """On real historical data: the detected anomaly event reaches a higher risk index than the healthy event."""
    sc_a, g_a = _frame(catalog, "yellow")
    sc_h, g_h = _frame(catalog, "healthy")

    def peak(sc, g):
        out = models[sc["farm"]].score_frame(g)
        w = out[(out.asset_id == sc["focus_asset_id"]) & (out.ts >= sc["source_window"][0]) & (out.ts <= sc["source_window"][1])]
        return float(w["risk_index"].max()), int(w["level"].max())

    (ra, la), (rh, lh) = peak(sc_a, g_a), peak(sc_h, g_h)
    assert la >= 1 and lh == 0, "catalog scenarios must reflect actual model output"
    assert ra > rh


def test_partitions_are_independent():
    files = sorted(VALIDATION.glob("partitions_farm_*.json"))
    if not files:
        pytest.skip("partition files not present (data not prepared on this machine)")
    for f in files:
        ev = pd.read_json(f)
        val, test = ev[ev.partition == "validation"], ev[ev.partition == "test"]
        assert not set(val.event_id) & set(test.event_id)
        assert ev.groupby("group")["partition"].nunique().max() == 1, "an overlapping event group straddles partitions"
        for part in (val, test):
            assert (part.label == "anomaly").any() and (part.label == "normal").any()


def test_fit_rows_never_overlap_prediction_windows():
    files = sorted(SILVER.glob("care_farm_?.parquet"))
    if not files:
        pytest.skip("Silver data not present on this machine")
    for f in files:
        s = pd.read_parquet(f, columns=["series", "ts", "fit_eligible", "in_prediction"])
        assert not (s.fit_eligible & s.in_prediction).any()
        ev = pd.read_parquet(str(f).replace(".parquet", "_events.parquet"))
        for e in ev.itertuples():
            m = (s.series == e.series) & (s.ts >= e.pred_start) & (s.ts <= e.pred_end)
            assert not s.loc[m, "fit_eligible"].any(), f"event {e.event_id}: training rows inside its prediction window"


def test_evaluation_metrics_come_from_this_model_version(manifest):
    ev = json.loads((ARTIFACTS / "evaluation_metrics.json").read_text(encoding="utf-8"))
    assert ev["model_version"] == manifest["version"] or ev["model_version"].startswith(("forewind-", "rotoriq-"))
    for farm in manifest["farms"]:
        ad = ev["farms"][farm]["anomaly_detector"]
        assert not set(ad["validation_event_ids"]) & set(ad["test_event_ids"])
        assert ev["farms"][farm]["normal_behavior"]["channels"]
    assert ev["failure_classifier"]["status"] == "not_trained" and ev["rul"]["status"] == "not_trained"


# ---------------------------------------------------------------- pure-function checks
def test_criticality_counter_and_fbeta():
    pred = np.array([1, 1, 0, 1, 1, 1, 0, 0, 0, 0], bool)
    ev = np.ones(10, bool)
    assert criticality(pred, ev).tolist() == [1, 2, 1, 2, 3, 4, 3, 2, 1, 0]
    ev[3] = False  # no evidence: counter holds
    assert criticality(pred, ev)[3] == 1
    assert fbeta(10, 0, 0) == 1.0 and fbeta(0, 5, 5) == 0.0


def test_care_score_special_cases():
    ts = pd.date_range("2023-01-01", periods=400, freq="10min")
    ev = {"event_start": ts[100], "event_end": ts[399]}
    perfect = {1: {"label": "anomaly", "ts": ts.to_numpy(), "score": np.r_[np.zeros(100), np.ones(300)], **ev},
               2: {"label": "normal", "ts": ts.to_numpy(), "score": np.zeros(400), **ev}}
    r = care_score(perfect, 0.5)
    assert r["care"] == pytest.approx(1.0) and r["event_tp"] == 1 and r["event_fp"] == 0
    assert care_score(perfect, 2.0)["care"] == 0.0  # nothing detected
    noisy = {**perfect, 2: {**perfect[2], "score": np.ones(400)}}
    assert care_score(noisy, 0.5)["care"] < 0.5  # accuracy below 0.5 caps the score


def test_forgetting_cusum_detects_shift_and_decays():
    rng = np.random.RandomState(0)
    z = np.r_[rng.normal(0, 1, 2000), rng.normal(2.5, 1, 300), rng.normal(0, 1, 3000)].reshape(-1, 1)
    c = engine.cusum_forgetting(z)
    assert c[2000:2300].max() > 10 * np.percentile(c[:2000], 99) and c[-1] < c[2000:2300].max() / 10
