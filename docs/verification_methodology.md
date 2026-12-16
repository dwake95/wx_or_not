# Verification Methodology: Forecast Quality for Decision-Making

*Source: the Wx or Not project document of Nov 19, 2025, copied into the repo on Dec 16, 2026, so the code and its method live together. Text unchanged except for character-encoding fixes. P2-8 (ranking by customer criterion) implements the "Decision Matrix" section.*

## Executive Summary

This system measures **forecast quality** (decision utility) rather than just **model quality** (statistical accuracy). We care whether forecasts help people make better decisions, not just whether they're mathematically close to observations.

---

## The Fundamental Problem with Traditional Metrics

### Traditional Approach (Model Quality)

Most forecast verification uses metrics like:
- **MAE** (Mean Absolute Error): Average difference between forecast and observation
- **RMSE** (Root Mean Squared Error): Penalizes large errors more
- **Correlation**: How well forecast and observation vary together

**Problem:** These treat all errors equally.

### Why This Fails for Decision-Making

**Example 1: Road Treatment Decision**

Threshold: 32°F (0°C) - below this, roads need treatment

| Scenario | Forecast | Observed | Error | Decision Result |
|----------|----------|----------|-------|-----------------|
| A | 35°F | 31°F | 4°F | **MISS** - Roads freeze, no treatment applied. Accidents occur. |
| B | 33°F | 31°F | 2°F | **CORRECT** - Both below freezing, treatment applied correctly. |
| C | 30°F | 28°F | 2°F | **CORRECT** - Both below freezing, treatment applied correctly. |

Traditional metrics say:
- Scenario A is WORST (error = 4°F)
- Scenarios B and C are EQUAL (error = 2°F)

Decision quality perspective:
- Scenario A is **CATASTROPHIC** (wrong side of threshold - people get hurt)
- Scenario B is **PERFECT** (correct decision - road gets treated)
- Scenario C is **PERFECT** (correct decision - road gets treated)

**The 2°F forecast with larger absolute error (B) led to a better decision than the 4°F forecast (A).**

### Example 2: Maritime Operations

Threshold: 34 knots - above this, port operations suspended

| Scenario | Forecast | Observed | Error | Decision Result |
|----------|----------|----------|-------|-----------------|
| A | 32 kt | 36 kt | 4 kt | **MISS** - Port stayed open, equipment damaged |
| B | 36 kt | 36 kt | 0 kt | **HIT** - Port closed, operations safe |
| C | 38 kt | 32 kt | 6 kt | **FALSE ALARM** - Port closed unnecessarily, lost revenue |

Traditional MAE: A=4, B=0, C=6 (B is best, C is worst)

Decision value:
- **B is best** (correct decision)
- **A is dangerous** (equipment damage, safety risk)
- **C is expensive** (lost revenue) but **safer than A**

For a port manager: Better to have false alarms than misses. But traditional metrics don't capture this.

---

## Our Approach: Dual Metric System

### 1. Statistical Metrics (For Model Diagnosis)

**MAE (Mean Absolute Error)**
```
MAE = mean(|forecast - observed|)
```

**What it tells us:**
- Average magnitude of errors
- Useful for comparing models generally
- Good for detecting if a model is "close"

**When to use:**
- Comparing overall model performance
- Detecting systematic biases
- Research and model development

**Limitations:**
- Doesn't care about decision impact
- A 5°F error at 80°F is treated same as at 32°F
- Can't tell us if forecast helped the decision

---

**RMSE (Root Mean Squared Error)**
```
RMSE = sqrt(mean((forecast - observed)²))
```

**What it tells us:**
- Penalizes large errors more than small ones
- Sensitive to outliers

**When to use:**
- When large errors are particularly harmful
- Comparing models where consistency matters
- Academic research

**Limitations:**
- Still doesn't consider decision thresholds
- Harder to interpret than MAE
- Can be dominated by a few large errors

---

**Bias (Mean Error)**
```
Bias = mean(forecast - observed)
```

**What it tells us:**
- Systematic over-prediction (positive bias) or under-prediction (negative bias)
- Can often be corrected with calibration

**When to use:**
- Diagnosing model tendencies
- Deciding if bias correction is needed
- Understanding model behavior

**Why it matters:**
- A model with -2°F cold bias can be corrected
- Unbiased models are more trustworthy

---

### 2. Decision Metrics (For Operational Value)

These are built on **contingency tables** for each threshold:

|  | **Event Occurred** | **Event Did Not Occur** |
|---|---|---|
| **Forecast Event** | HIT (a) | FALSE ALARM (b) |
| **Did Not Forecast Event** | MISS (c) | CORRECT NEGATIVE (d) |

---

**Hit Rate (Probability of Detection - POD)**
```
Hit Rate = hits / (hits + misses)
```

**What it tells us:**
"When the dangerous event happened, did we warn about it?"

**Range:** 0 to 1 (1 = perfect)

**Example:**
- Hit Rate = 0.85 means "We successfully warned about 85% of freezing events"
- We missed 15% of freezing events (these are dangerous failures)

**When to prioritize:**
- Safety-critical decisions
- High-consequence events (severe weather, freezing, high winds)
- When missing an event is unacceptable
- Emergency management

**Target values:**
- Safety-critical: > 0.90
- Important warnings: > 0.80
- Routine operations: > 0.70

**Why it matters:**
- Every miss is a potential accident, injury, or damage
- For road treatment: miss = untreated road = accidents
- For aviation: miss = aircraft encounters unexpected conditions

---

**False Alarm Rate**
```
False Alarm Rate = false_alarms / (false_alarms + correct_negatives)
```

**What it tells us:**
"When the event didn't happen, how often did we incorrectly warn?"

**Range:** 0 to 1 (0 = perfect)

**Example:**
- FAR = 0.20 means "On 20% of non-freezing days, we issued unnecessary warnings"

**When to care:**
- Cost-sensitive operations
- When false alarms erode credibility
- Limited resources (can't respond to every warning)

**Why it matters:**
- False alarms waste money and resources
- Too many false alarms and people stop trusting forecasts ("cry wolf" effect)
- Need to balance with hit rate

---

**False Alarm Ratio**
```
False Alarm Ratio = false_alarms / (false_alarms + hits)
```

**What it tells us:**
"Of all our warnings, what fraction were false alarms?"

**Range:** 0 to 1 (0 = perfect)

**Example:**
- FAR = 0.30 means "30% of our freezing warnings were false alarms"

**Difference from False Alarm Rate:**
- FAR: Of all warnings issued, how many were wrong?
- False Alarm Rate: Of all non-events, how many did we incorrectly warn about?

**When to use:**
- Assessing forecast credibility
- Understanding "warning fatigue"
- Decision-makers ask: "If you warn me, what's the chance you're wrong?"

**Target values:**
- Excellent: < 0.20
- Good: 0.20 - 0.35
- Acceptable: 0.35 - 0.50
- Poor: > 0.50

---

**Critical Success Index (CSI)**
```
CSI = hits / (hits + misses + false_alarms)
```

**What it tells us:**
"Overall, how good are we at getting these threshold-based decisions right?"

**Range:** 0 to 1 (1 = perfect)

**Why it's our PRIMARY metric:**
- Penalizes BOTH misses AND false alarms
- Doesn't give credit for correct negatives (which are usually common)
- Best single metric for rare but important events
- Used extensively in weather forecasting operations

**Example:**
- CSI = 0.70 for freezing forecasts means "We got the freezing/not-freezing decision right 70% of the time when it mattered"

**Interpretation:**
- 0.70 - 1.00: Excellent
- 0.50 - 0.70: Good
- 0.30 - 0.50: Fair
- < 0.30: Poor

**When to use:**
- Comparing models for specific decision thresholds
- Primary metric for model selection
- Operational performance assessment

**Why it matters:**
- Directly measures operational skill
- Can't be gamed (improving one aspect at expense of another hurts CSI)
- Industry standard for event-based verification

---

**Bias Score**
```
Bias Score = (hits + false_alarms) / (hits + misses)
```

**What it tells us:**
"Do we over-forecast or under-forecast this event?"

**Interpretation:**
- = 1.0: Unbiased (forecast event frequency matches observed)
- > 1.0: Over-forecasting (too many warnings)
- < 1.0: Under-forecasting (missing events)

**Example:**
- Bias = 1.3 means "We forecast 30% more events than actually occurred"
- Bias = 0.8 means "We forecast 20% fewer events than occurred"

**Why it matters:**
- Helps diagnose forecast tendency
- Over-forecasting: too many false alarms, wasted resources
- Under-forecasting: missing dangerous events
- Target is usually 1.0, but depends on decision context

**Decision context:**
- Safety-critical: Slight over-forecast (bias = 1.1-1.3) is acceptable
- Cost-sensitive: Target bias = 1.0

---

## When to Use Which Metric

### Decision Matrix

| Decision Context | Primary Metric | Secondary Metrics | Reasoning |
|-----------------|----------------|-------------------|-----------|
| **Safety-Critical** (road ice, severe weather, aviation) | Hit Rate > 0.90 | CSI > 0.60 | Cannot afford to miss events. False alarms acceptable. |
| **Cost-Sensitive** (port operations, construction) | CSI > 0.60 | FAR < 0.35 | Balance between safety and cost |
| **Routine Operations** (logistics, scheduling) | CSI > 0.50 | Accuracy > 0.75 | Moderate skill sufficient |
| **Model Development** | RMSE, MAE | Bias | Understanding model behavior |
| **Forecast Credibility** | FAR < 0.30 | Bias ≈ 1.0 | User trust and confidence |

---

## Real-World Application Examples

### Example 1: Winter Road Treatment

**Threshold:** 32°F (0°C)

**Decision:** Apply de-icing chemicals to roads?

**Consequences:**
- **Miss** (forecast warm, actually freeze): Roads not treated → accidents, injuries, deaths
- **False Alarm** (forecast freeze, actually warm): Unnecessary treatment → wasted chemicals ($), environmental impact

**Metric Priorities:**
1. **Hit Rate** (primary): Must warn about 90%+ of freezing events
2. **CSI** (secondary): Overall skill matters for resource planning
3. **False Alarm Ratio** (acceptable up to 40%): Better safe than sorry

**Model Selection:**
- Choose model with highest Hit Rate for this threshold
- Accept higher false alarm rate
- GFS might have 0.88 hit rate, NAM 0.92 → Choose NAM even if GFS has better MAE

---

### Example 2: Wind Warnings for High-Rise Construction

**Threshold:** 25 knots at crane height

**Decision:** Shut down crane operations?

**Consequences:**
- **Miss**: Crane operates in high winds → structural failure, deaths
- **False Alarm**: Crane unnecessarily shut down → lost productivity (~$10,000/day)

**Metric Priorities:**
1. **Hit Rate** (primary): Must catch 95%+ of dangerous wind events
2. **False Alarm Ratio** (secondary): Too many false alarms = lost money
3. **Lead Time**: Early warning allows rescheduling

**Model Selection:**
- Safety is paramount, so prioritize hit rate
- Among models with hit rate > 0.95, choose best CSI
- Track false alarms for cost monitoring

---

### Example 3: Agricultural Frost Protection

**Threshold:** 32°F (0°C) at crop height

**Decision:** Run wind machines or sprinklers?

**Consequences:**
- **Miss**: Crops not protected → entire harvest lost ($50,000+)
- **False Alarm**: Protection run unnecessarily → wasted fuel/water (~$500)

**Metric Priorities:**
1. **Hit Rate** (primary): Losing a harvest is catastrophic
2. **False Alarm Ratio** (monitor): Need to keep operational costs reasonable
3. **Bias Score**: Slight over-forecast acceptable (bias = 1.2-1.3)

**Model Selection:**
- Micro-scale models preferred (HRRR over GFS)
- Hit rate > 0.95 required
- Accept false alarm ratio up to 0.50

---

## Integration with Asset-Specific Thresholds

Our system links verification metrics to actual asset thresholds:

```sql
-- Example: Link verification to asset thresholds
SELECT
    at.asset_type,
    at.threshold_value,
    tv.model_name,
    AVG(CASE WHEN tv.outcome = 'hit' THEN 1.0 ELSE 0.0 END) as hit_rate,
    SUM(CASE WHEN tv.outcome = 'hit' THEN 1 ELSE 0 END) as hits,
    SUM(CASE WHEN tv.outcome = 'miss' THEN 1 ELSE 0 END) as misses,
    SUM(CASE WHEN tv.outcome = 'false_alarm' THEN 1 ELSE 0 END) as false_alarms
FROM asset_thresholds at
JOIN threshold_verification tv ON tv.threshold_value = at.threshold_value
WHERE at.variable = 'temperature'
GROUP BY at.asset_type, at.threshold_value, tv.model_name;
```

This allows us to say:
- "For heavy truck operations (35 kt wind threshold), NAM has a 0.87 hit rate"
- "For marine operations (34 kt threshold), GFS has CSI of 0.68"
- "Choose NAM for trucking decisions, GFS for marine decisions"

---

## Conditional Skill: Same Model, Different Performance

Key insight: **Model performance varies by:**

1. **Lead Time**
   - 6-hour forecast might have CSI = 0.75
   - 48-hour forecast might have CSI = 0.45
   - We need to know this for decision-making

2. **Location**
   - GFS may perform better in plains (CSI = 0.68)
   - NAM may perform better in mountains (CSI = 0.71)

3. **Weather Regime**
   - Model A excels in frontal passages
   - Model B excels in convective situations

4. **Time of Day**
   - Morning vs afternoon performance may differ
   - Diurnal heating effects

5. **Season**
   - Winter vs summer skill differences

This is why we build a **Conditional Skill Database** that stores:
```
(model, variable, threshold, lead_time, region, weather_regime) → metrics
```

---

## Verification Workflow

### Daily Operations

1. **Data Collection** (hourly)
   - Collect model forecasts
   - Collect observations

2. **Verification Run** (hourly, 6-hour lag)
   - Match forecasts to observations
   - Calculate both statistical and decision metrics
   - Store results by threshold

3. **Skill Aggregation** (daily)
   - Update 7-day, 30-day rolling statistics
   - Update conditional skill database
   - Flag performance degradation

4. **Model Selection** (real-time)
   - Query skill database
   - Select best model for each decision context
   - Confidence scoring

### Quality Monitoring

**Red Flags to Watch:**
- Hit rate < 0.70 for safety-critical thresholds
- CSI declining over time (model degradation)
- Bias drifting away from 1.0 (needs recalibration)
- False alarm ratio > 0.50 (losing credibility)

---

## Why This Approach Matters

### Traditional Approach Fails Because:

1. **Ignores decision context**: All errors treated equally
2. **Optimizes wrong thing**: Minimizing MAE ≠ better decisions
3. **Misses threshold behavior**: 32.1°F vs 31.9°F matters more than 75°F vs 73°F
4. **No economic value**: Can't estimate cost/benefit

### Our Approach Succeeds Because:

1. **Decision-focused**: Metrics directly measure operational value
2. **Threshold-aware**: Understands what matters for each decision
3. **Context-sensitive**: Different metrics for different situations
4. **Economically meaningful**: Can estimate ROI of forecast improvements

---

## Bottom Line

**Traditional metrics answer:** "How close was the forecast to reality?"

**Our metrics answer:** "Did this forecast help me make a better decision?"

The second question is what actually matters in operations.

---

## References & Further Reading

- **Murphy, A.H. (1993)**: "What Is a Good Forecast? An Essay on the Nature of Goodness in Weather Forecasting"
  - Establishes three types of "goodness": consistency, quality, value

- **Richardson, D.S. (2000)**: "Skill and relative economic value of the ECMWF ensemble prediction system"
  - Economic value framework for forecasts

- **Wilks, D.S. (2011)**: "Statistical Methods in the Atmospheric Sciences"
  - Comprehensive verification methodology reference

- **WMO (2014)**: "Forecast Verification - Issues, Methods and FAQ"
  - World Meteorological Organization standards

---

## Future Enhancements (Phase 1+)

1. **Economic Value Metrics**
   - Cost-loss model implementation
   - ROI calculations for forecast improvements

2. **Probabilistic Verification**
   - Ensemble spread-skill relationships
   - Reliability diagrams
   - Brier Skill Score

3. **Advanced Decision Metrics**
   - User-specific cost functions
   - Multi-threshold optimization
   - Time-window verification (event duration)

4. **Spatial Verification**
   - Object-based methods
   - Pattern correlation
   - Scale-dependent verification
