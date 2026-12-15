# ML Architecture Spec - Situational Model Recommendation
*Last updated: 2026-03-30. Status note added 2026-12-14.*

> **Status, 2026-12-14 — this document describes a design, not what runs.**
>
> The served path is `src/ml/selector_service.py` behind `GET /api/v1/select`,
> which ranks candidates per *station* and target hour using verified error
> statistics from `lattice_model_error_stats`. It is station-keyed, not
> region-keyed, because that is the grain the statistics are measured at.
>
> The pipeline below — `models/recommender.pkl` behind `/api/v1/recommend` —
> is retired. That model file never existed, so the endpoint returned a
> hardcoded `GFS_0.25` at confidence 0.5 to every request it ever served;
> `/api/v1/recommend` now returns 410 naming its replacement.
>
> The modules implementing the design in this document —
> `model_recommender.py`, `feature_pipeline.py`, `regime_detector.py`,
> `physical_consistency.py`, `ensemble_consensus.py` — are retained but are
> **not reachable from the serving path**. Nothing imports them. The ideas
> here that the served path does use are the situational framing and
> point-in-time rolling skill; the ideas it does not yet use are regime
> conditioning, analog similarity, and ensemble blending.
>
> Treat any capability described below as specified rather than delivered
> unless it appears in `selector_service.py`.

## Core Design Principle
**"Which model is best right now, for this situation?"**
NOT: "Which model is best on average over 90 days?"

A forecaster needs a situational recommendation conditioned on current atmospheric context, 
lead time, variable, and recent local performance — not a historical league table.

---

## The Recommendation Problem

Given a forecast request:
- Location (region)
- Variable (temperature, wind, precipitation, etc.)
- Lead time (hours ahead)
- Current time / atmospheric situation

Return:
- Recommended model
- Confidence score
- Human-readable explanation (SHAP-based)
- Uncertainty flag if ensemble spread is high

---

## Feature Vector (per forecast situation)

### Atmospheric Context (what's happening now)
- `enso_phase`: float (Niño 3.4 index, -3 to +3)
- `pdo_phase`: float (PDO index)
- `mjo_phase`: int (1-8) + `mjo_amplitude`: float
- `ensemble_spread`: float (GEFS spread for this variable/region — how uncertain is the atmosphere?)
- `weather_regime`: categorical (marine_layer, convective, frontal, heat_dome, tropical, quiescent)
- `active_storm_nearby`: bool (hurricane, tropical storm within 1000km)
- `season`: categorical (winter, spring, summer, fall)
- `month`: int (1-12, for sub-seasonal patterns)

### Forecast Context
- `lead_time_hours`: int (3, 6, 12, 24, 48, 72, 96, 120, 168, 240)
- `variable`: categorical (temperature_2m, wind_speed_10m, precipitation, visibility, wave_height, etc.)
- `region`: categorical (southern_ca, colorado, great_lakes, gulf_coast, pacific_nw)
- `verification_type_weight`: float (station_obs=1.0, model_analysis=0.7)

### Recent Model Performance (rolling windows)
- `{model}_mae_7d`: float — last 7 days MAE for this variable/region
- `{model}_mae_30d`: float — last 30 days MAE
- `{model}_skill_score_7d`: float — skill vs climatology
- `{model}_bias_7d`: float — systematic over/under forecast
- `{model}_rank_7d`: int — rank among all models last 7 days (1=best)
- `days_since_model_upgrade`: int — recent upgrades can temporarily degrade performance

### Ensemble Agreement
- `inter_model_spread`: float — std dev across all available model analyses
- `n_models_agree`: int — how many models within 1σ of consensus
- `outlier_models`: list — models flagged as outliers this cycle

---

## Target Variable
`best_model`: categorical — which model had lowest MAE for this 
variable/region/lead_time in this atmospheric situation

Secondary targets (for multi-output):
`best_model_confidence`: float — how much better was the best model vs second best
`recommend_ensemble_blend`: bool — true when no single model dominates (spread too high)

---

## Model Architecture

### Phase 1: XGBoost (current)
- Fast, interpretable, works with limited data
- SHAP values for explanation
- Retrain weekly on rolling 90-day window
- Good starting point while data accumulates

### Phase 2: Analog Forecasting Hybrid (6+ months of data)
Find past situations most similar to current:
```
similarity = f(enso_phase, mjo_phase, season, weather_regime, ensemble_spread, lead_time)
```
Return top-K analogs, see which model won in those cases, weight by similarity.
More interpretable than pure ML: "In the 15 most similar past situations, ECMWF won 11 times."

### Phase 3: Neural Network (1+ year of data)
- LSTM or Transformer for temporal patterns
- Can capture complex non-linear regime interactions
- Still need SHAP/LIME for explainability
- Ensemble of XGBoost + Analog + NN for final recommendation

---

## Verification Weighting
Not all verification is equal:

| Source | Weight | Notes |
|--------|--------|-------|
| ASOS/METAR station | 1.0 | Gold standard |
| NDBC buoy | 0.95 | Very reliable |
| HRRR analysis | 0.75 | High-res, assimilates many obs |
| ECMWF analysis | 0.70 | Independent, good data assimilation |
| GFS analysis | 0.60 | Coarser, but independent |
| Customer sensor | 1.0 - bias_factor | Needs calibration |

Weights stored in DB, used when computing weighted skill scores.

---

## Weather Regime Detection
Auto-classify current regime from model fields:

```python
def detect_regime(gfs_analysis):
    if cape > 1000 and cin < 50:
        return "convective"
    elif mslp_gradient > threshold and season in [winter, spring]:
        return "frontal"
    elif sst_anomaly > 1.5 and onshore_flow:
        return "marine_layer"  # SoCal specific
    elif 500mb_ridge and temp_anomaly > 5:
        return "heat_dome"
    elif tropical_cyclone_nearby:
        return "tropical"
    else:
        return "quiescent"
```

Regime is one of the most powerful features — model skill changes dramatically by regime.

---

## Uncertainty Communication to Customer

Three-tier output:
1. **High confidence** (ensemble spread low, models agree, recent local skill high):
   "Use HRRR. Wind will be 15 mph from SW. Confidence: HIGH"

2. **Medium confidence** (some model disagreement):
   "ECMWF most likely correct but models disagree. Wind 10-20 mph. Plan for variability."

3. **Low confidence** (high ensemble spread, chaotic pattern):
   "High forecast uncertainty. No model is reliable beyond 24hrs in this pattern. 
    Recommend conservative operations planning."

---

## Continuous Retraining Schedule
- **Weekly**: Retrain XGBoost on rolling 90-day window
- **Monthly**: Evaluate feature importance — drop features with near-zero SHAP values
- **Quarterly**: Full architecture review — is XGBoost still best or should we move to Phase 2?
- **Event-based**: Retrain after major model upgrades (NCEP announces these in advance)

---

## Feature Engineering Pipeline

```
Raw model_forecasts + observations
         ↓
verification_scores (all models, all variables, station+analysis)
         ↓
feature_store table:
  - Rolling MAE windows (7d, 30d, 90d)
  - Regime detection
  - Ensemble spread calculation
  - Climate index joins
         ↓
training_samples table:
  - One row per forecast verification event
  - All features + target (which model won)
         ↓
XGBoost training (weekly)
         ↓
models/recommender.pkl + SHAP explainer
         ↓
/api/v1/recommend endpoint        <-- RETIRED, see the status note above
```

---

## Customer Sensor Integration (Future)
If customers share sensor data:
- Ingest to observations table with source="customer_sensor"
- Apply bias correction based on sensor metadata
- Use for hyper-local verification (much higher weight than gridded analysis)
- Business model: sensor sharing = service discount
- Creates network effect — more customers = better model for everyone
