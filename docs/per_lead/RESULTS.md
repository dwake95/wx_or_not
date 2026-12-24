# Best model or blend at every lead time: results

**Scored:** 2026-12-24, to the plan in [`PREREG_PER_LEAD_BLEND.md`](../PREREG_PER_LEAD_BLEND.md),
which was committed first. Public archives only; nothing was read from
`weather_dev`. Every number is in `results/`.

## What it says

1. **Picking a different single model at each lead does not help.** Against one
   pick per run it is -0.1% [-0.4, +0.1] on temperature and -0.4% [-0.6, -0.2]
   on wind. One model, ECMWF AIFS, is the best single at almost every lead, so
   re-choosing mostly adds noise.
2. **Blending helps wind at every lead** (17 of 17, +4.2% over the per-lead
   pick). On temperature it is worth +1.1%, wins 6 leads, ties 8 and loses 3.
   Most of the gain comes from blending at all: weights fitted per lead add
   0.1 to 0.2% over one set of weights for the run.
3. **Our blend beats NBM and the GEFS mean on both variables** by the rule set in
   advance, and the ECMWF ensemble mean on temperature. Against NBM: +7.5% on
   temperature, +4.0% on wind.
4. **It does not beat every ensemble.** On temperature it ties the AIFS ensemble
   mean (+0.4% [-0.3, +1.1]). On wind it beats the ECMWF and AIFS ensembles to
   about 4 days and loses to them at 2 or 3 leads from 144 h.
5. **Taking those ensembles in as inputs fixes the wind.** `blend_tau_plus` beats all
   four on wind (no lead lost to any). On temperature it still only ties AIFS ENS.
6. **For strong wind (18 kt and up) the blend as issued is worse than NBM**, badly:
   CSI 0.20 against 0.26, catching 21% of events against 31%. An average smooths the
   peaks away. *Exploratory:* with an action threshold learned from the previous 90
   days, for every arm alike, it catches 46% and ties NBM (CSI 0.30 against 0.29).
7. **Local bias correction is the largest single gain**: 7 to 19% on temperature and 8 to
   19% on wind for our blend, more than choosing or weighting.

"Our blend" here is GFS, ECMWF IFS, ECMWF AIFS and, to 48 h, HRRR. Repeating it with nine
singles on Nov 1 to Dec 20 gives the same order, with wider intervals: +13.7% on
temperature and +7.5% on wind against NBM.

## What this does not test

- **The trained selector.** The pick here is by recent skill, not by the
  selector's 19 features. It is evidence about picking, not a score of that model.
- **Buoys, precipitation, snow, gusts and offshore wind.** For storm planning,
  gusts and precipitation matter most and are the next variables to add.
- **Leads past 48 h at midday.** NBM's longer bulletins give 00Z and 12Z only.
- **Prospective skill.** This is a replay with no look-ahead, not a logged record.
- **Other ensembles found and not yet scored:** NOAA's HGEFS (about 90 days archived in Open-Meteo's
  run archive); the CMC, UKMO and ICON ensemble means and WeatherNext 2, which that
  bucket does not keep by past run, so they have to be collected from now on.

## Fairness checks

| check | temperature | wind |
|---|---|---|
| NBM's **13Z** issue, 6 h newer than the 07Z one and later than our decision time (nine singles, Nov 1 on) | +10.1% [+8.7, +11.8] | +6.7% [+4.4, +8.9] |
| NBM **as issued**, without our correction, which hurts it at long range | +6.9% [+5.8, +8.1] | +5.6% [+4.6, +6.7] |
| Core 26 sites only | +8.5% [+7.5, +9.6] | +5.2% [+4.5, +5.8] |
| December to March only | +5.4% [+4.2, +6.7] | +3.3% [+1.9, +4.6] |

All are our four- or nine-model blend against NBM. In winter the temperature result at 12 to 24 h is a tie.

## Strong wind, observed at or above 9 m/s (10,190 cases, all leads)

| arm | trigger | caught (POD) | false alarms (FAR) | CSI | CSI against NBM |
|---|---|---:|---:|---:|---|
| our blend | as forecast | 0.21 | 0.27 | 0.199 | -0.056 [-0.070, -0.044] |
| our blend + ensembles | as forecast | 0.19 | 0.24 | 0.178 | -0.077 [-0.093, -0.062] |
| pick per lead | as forecast | 0.22 | 0.35 | 0.196 | -0.059 [-0.073, -0.045] |
| NBM | as forecast | 0.31 | 0.41 | 0.255 |  |
| ECMWF ENS | as forecast | 0.18 | 0.26 | 0.170 | -0.085 [-0.099, -0.074] |
| AIFS ENS | as forecast | 0.13 | 0.21 | 0.124 | -0.131 [-0.149, -0.113] |
| GEFS | as forecast | 0.24 | 0.41 | 0.206 | -0.049 [-0.068, -0.030] |
| our blend | calibrated (exploratory) | 0.46 | 0.54 | 0.299 | +0.006 [-0.003, +0.014] |
| our blend + ensembles | calibrated (exploratory) | 0.46 | 0.54 | 0.297 | +0.004 [-0.005, +0.012] |
| pick per lead | calibrated (exploratory) | 0.43 | 0.57 | 0.275 | -0.019 [-0.029, -0.009] |
| NBM | calibrated (exploratory) | 0.47 | 0.56 | 0.293 |  |
| ECMWF ENS | calibrated (exploratory) | 0.44 | 0.56 | 0.282 | -0.012 [-0.020, -0.003] |
| AIFS ENS | calibrated (exploratory) | 0.44 | 0.57 | 0.277 | -0.017 [-0.027, -0.007] |
| GEFS | calibrated (exploratory) | 0.41 | 0.59 | 0.259 | -0.035 [-0.045, -0.025] |

## Two things for the pipeline

- **ECMWF forecasts can be re-fetched.** `P2_MODEL_ROSTER.md` says only the last 12 runs
  exist and pins `archive_available = false`. That is ECMWF's own server. The public AWS copy
  (`ecmwf-forecasts`) lists runs back to 2023, and dynamical.org's archive goes back further
  for the ensemble. The IFS and AIFS rows can be backfilled.
- **P2-5 can be filled with true init times, but the window is closing.** Open-Meteo's
  run archive (`s3://openmeteo/data_run`) stores each run under its own init time for about 90
  days. On 2026-12-24 its oldest day was Sep 21 or 22, and it loses one a day. Rows
  already in the database from before Dec 22 carry approximate init times, so
  a per-lead test on them would put errors in the wrong lead.

## Rerun it

    pip install numpy pandas pyarrow xarray zarr icechunk omfiles s3fs fsspec
    export PER_LEAD_DATA=/some/dir/with/200MB
    cd scripts/per_lead
    for s in gfs aifs hrrr gefs ifs_ens aifs_ens; do python fetch_dynamical.py $s; done
    for m in CMC_GDPS DWD_ICON_GLOBAL UKMO_GLOBAL JMA_GSM MF_ARPEGE_WORLD; do python fetch_open_meteo_runs.py $m; done
    python fetch_nbm_text.py; python fetch_nbm_text.py --hour 13 --start 2026-09-22
    python fetch_obs.py
    python score.py long; python score.py full; python score.py full --nbm-hour 13; python score.py long --core-only
    python tables.py $PER_LEAD_DATA/results long full

The whole 17 months took about 25 minutes and 300 GB of download, and stores about 90 MB. One
day is about 0.6 GB down and under 200 KB kept. Archives: NOAA and ECMWF data processed by dynamical.org
(CC BY 4.0), Open-Meteo, NOAA NBM, NOAA GHCN-Hourly.

## Scorecards

Mark on an opponent's or pick's figure: none, our blend is better; `=`, a tie; `*`, our blend is
worse (95% interval, 7-day blocks). All arms are bias-corrected the same way. `+ ensembles` is not compared here; see the second table.

### long: scorecard

**Temperature, deg C** (mean absolute error)

| lead, h | best single | one pick per run | pick per lead | **our blend** | our blend + ensembles | NBM | ECMWF ENS | AIFS ENS | GEFS |
|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| 12 | ECMWF_AIFS 1.20 | 1.20 | 1.16 = | 1.17 | 1.19 | 1.15 = | 1.32 | 1.20 | 1.56 |
| 18 | ECMWF_AIFS 1.08 | 1.08 | 1.06 | 1.03 | 1.05 | 1.09 | 1.19 | 1.09 | 1.38 |
| 24 | ECMWF_AIFS 1.08 | 1.08 | 1.07 | 1.03 | 1.05 | 1.13 | 1.23 | 1.10 | 1.35 |
| 30 | ECMWF_AIFS 1.17 | 1.17 = | 1.17 = | 1.17 | 1.18 | 1.18 = | 1.32 | 1.19 | 1.47 |
| 36 | ECMWF_AIFS 1.26 | 1.26 = | 1.24 * | 1.26 | 1.27 | 1.29 | 1.42 | 1.26 = | 1.64 |
| 42 | ECMWF_AIFS 1.17 | 1.17 = | 1.17 = | 1.16 | 1.17 | 1.26 | 1.36 | 1.18 | 1.54 |
| 48 | ECMWF_AIFS 1.18 | 1.18 | 1.18 | 1.15 | 1.16 | 1.28 | 1.37 | 1.19 | 1.47 |
| 60 | ECMWF_AIFS 1.33 | 1.33 * | 1.33 * | 1.37 | 1.36 | 1.39 | 1.50 | 1.33 * | 1.72 |
| 72 | ECMWF_AIFS 1.28 | 1.28 = | 1.28 = | 1.29 | 1.29 | 1.43 | 1.49 | 1.29 = | 1.61 |
| 84 | ECMWF_AIFS 1.42 | 1.42 * | 1.43 * | 1.45 | 1.44 | 1.53 | 1.59 | 1.42 * | 1.82 |
| 96 | ECMWF_AIFS 1.43 | 1.43 = | 1.43 = | 1.42 | 1.43 | 1.63 | 1.63 | 1.43 = | 1.79 |
| 108 | ECMWF_AIFS 1.57 | 1.57 = | 1.58 = | 1.58 | 1.58 | 1.69 | 1.72 | 1.57 = | 1.96 |
| 120 | ECMWF_AIFS 1.64 | 1.64 = | 1.65 = | 1.64 | 1.63 | 1.87 | 1.83 | 1.64 = | 2.02 |
| 132 | ECMWF_AIFS 1.77 | 1.77 = | 1.79 = | 1.77 | 1.76 | 1.92 | 1.90 | 1.76 = | 2.15 |
| 144 | ECMWF_AIFS 1.94 | 1.94 = | 1.96 | 1.92 | 1.89 | 2.16 | 2.09 | 1.90 = | 2.27 |
| 156 | ECMWF_AIFS 2.05 | 2.05 | 2.07 | 1.99 | 1.96 | 2.13 | 2.10 | 1.97 = | 2.33 |
| 168 | ECMWF_AIFS 2.26 | 2.27 | 2.30 | 2.21 | 2.16 | 2.45 | 2.33 | 2.16 * | 2.53 |

**Wind speed, m/s** (mean absolute error)

| lead, h | best single | one pick per run | pick per lead | **our blend** | our blend + ensembles | NBM | ECMWF ENS | AIFS ENS | GEFS |
|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| 12 | ECMWF_IFS 1.10 | 1.11 | 1.10 | 1.06 | 1.07 | 1.07 | 1.09 | 1.12 | 1.14 |
| 18 | ECMWF_IFS 1.23 | 1.21 | 1.20 | 1.15 | 1.16 | 1.20 | 1.20 | 1.23 | 1.26 |
| 24 | ECMWF_AIFS 1.20 | 1.19 | 1.19 | 1.13 | 1.13 | 1.18 | 1.17 | 1.19 | 1.24 |
| 30 | ECMWF_AIFS 1.16 | 1.15 | 1.16 | 1.11 | 1.11 | 1.16 | 1.14 | 1.16 | 1.19 |
| 36 | ECMWF_AIFS 1.15 | 1.14 | 1.14 | 1.11 | 1.11 | 1.12 = | 1.13 | 1.15 | 1.18 |
| 42 | ECMWF_AIFS 1.26 | 1.25 | 1.26 | 1.20 | 1.20 | 1.25 | 1.24 | 1.26 | 1.31 |
| 48 | ECMWF_AIFS 1.23 | 1.22 | 1.23 | 1.17 | 1.17 | 1.23 | 1.21 | 1.22 | 1.28 |
| 60 | ECMWF_AIFS 1.18 | 1.18 | 1.18 | 1.15 | 1.14 | 1.17 | 1.16 | 1.18 | 1.21 |
| 72 | ECMWF_AIFS 1.27 | 1.27 | 1.28 | 1.22 | 1.21 | 1.29 | 1.25 | 1.26 | 1.32 |
| 84 | ECMWF_AIFS 1.22 | 1.21 | 1.22 | 1.18 | 1.18 | 1.23 | 1.19 | 1.21 | 1.26 |
| 96 | ECMWF_AIFS 1.33 | 1.33 | 1.34 | 1.28 | 1.26 | 1.37 | 1.30 | 1.30 | 1.37 |
| 108 | ECMWF_AIFS 1.28 | 1.28 | 1.29 | 1.24 | 1.23 | 1.30 | 1.24 = | 1.26 | 1.31 |
| 120 | ECMWF_AIFS 1.41 | 1.41 | 1.42 | 1.36 | 1.33 | 1.44 | 1.36 = | 1.36 = | 1.44 |
| 132 | ECMWF_AIFS 1.35 | 1.35 | 1.37 | 1.31 | 1.29 | 1.37 | 1.31 = | 1.32 = | 1.37 |
| 144 | ECMWF_AIFS 1.50 | 1.51 | 1.52 | 1.45 | 1.40 | 1.51 | 1.43 * | 1.42 * | 1.49 |
| 156 | ECMWF_AIFS 1.43 | 1.44 | 1.47 | 1.38 | 1.35 | 1.43 | 1.37 * | 1.37 * | 1.42 |
| 168 | ECMWF_AIFS 1.57 | 1.59 | 1.59 | 1.50 | 1.46 | 1.56 | 1.49 = | 1.47 * | 1.55 |

### long: every comparison

| variable | arm | against | all leads, % | leads won / tied / lost | meets the rule |
|---|---|---|---:|---:|---|
| temperature_2m | blend_tau | blend_equal | +2.3 [+2.2, +2.5] | 17 / 0 / 0 | yes |
| temperature_2m | blend_tau | blend_run | +0.2 [+0.1, +0.3] | 11 / 4 / 2 | no |
| temperature_2m | blend_tau | ens:AIFS_ENS_MEAN | +0.4 [-0.3, +1.1] | 6 / 8 / 3 | no |
| temperature_2m | blend_tau | ens:ECMWF_ENS_MEAN | +10.2 [+9.5, +10.8] | 17 / 0 / 0 | yes |
| temperature_2m | blend_tau | ens:GEFS_MEAN | +19.7 [+19.0, +20.4] | 17 / 0 / 0 | yes |
| temperature_2m | blend_tau | ens:NBM | +7.5 [+6.5, +8.5] | 15 / 2 / 0 | yes |
| temperature_2m | blend_tau | ens:NBM as issued | +6.9 [+5.8, +8.1] | 16 / 1 / 0 | yes |
| temperature_2m | blend_tau | pick_run | +1.0 [+0.2, +1.6] | 6 / 9 / 2 | no |
| temperature_2m | blend_tau | pick_tau | +1.1 [+0.4, +1.7] | 6 / 8 / 3 | no |
| temperature_2m | blend_tau_all | ens:NBM | +7.7 [+6.8, +8.5] | 16 / 1 / 0 | yes |
| temperature_2m | blend_tau_plus | ens:AIFS_ENS_MEAN | +0.4 [-0.2, +1.0] | 4 / 10 / 3 | no |
| temperature_2m | blend_tau_plus | ens:ECMWF_ENS_MEAN | +10.2 [+9.5, +10.9] | 17 / 0 / 0 | yes |
| temperature_2m | blend_tau_plus | ens:GEFS_MEAN | +19.7 [+19.1, +20.3] | 17 / 0 / 0 | yes |
| temperature_2m | blend_tau_plus | ens:NBM | +7.5 [+6.6, +8.4] | 15 / 1 / 1 | no |
| temperature_2m | blend_tau_plus | ens:NBM as issued | +7.0 [+5.9, +8.1] | 16 / 1 / 0 | yes |
| temperature_2m | pick_tau | ens:AIFS_ENS_MEAN | -0.7 [-1.4, +0.0] | 6 / 7 / 4 | no |
| temperature_2m | pick_tau | ens:ECMWF_ENS_MEAN | +9.2 [+8.1, +10.2] | 15 / 2 / 0 | yes |
| temperature_2m | pick_tau | ens:GEFS_MEAN | +18.8 [+17.8, +19.9] | 17 / 0 / 0 | yes |
| temperature_2m | pick_tau | ens:NBM | +6.5 [+5.2, +7.8] | 15 / 2 / 0 | yes |
| temperature_2m | pick_tau | ens:NBM as issued | +5.9 [+4.5, +7.3] | 15 / 2 / 0 | yes |
| temperature_2m | pick_tau | pick_run | -0.1 [-0.4, +0.1] | 4 / 5 / 8 | no |
| wind_speed_10m | blend_tau | blend_equal | +0.4 [+0.3, +0.4] | 17 / 0 / 0 | yes |
| wind_speed_10m | blend_tau | blend_run | +0.1 [+0.1, +0.2] | 12 / 5 / 0 | yes |
| wind_speed_10m | blend_tau | ens:AIFS_ENS_MEAN | +2.1 [+1.8, +2.5] | 12 / 2 / 3 | no |
| wind_speed_10m | blend_tau | ens:ECMWF_ENS_MEAN | +1.3 [+0.9, +1.6] | 11 / 4 / 2 | no |
| wind_speed_10m | blend_tau | ens:GEFS_MEAN | +6.0 [+5.6, +6.5] | 17 / 0 / 0 | yes |
| wind_speed_10m | blend_tau | ens:NBM | +4.0 [+3.4, +4.7] | 16 / 1 / 0 | yes |
| wind_speed_10m | blend_tau | ens:NBM as issued | +5.6 [+4.6, +6.7] | 17 / 0 / 0 | yes |
| wind_speed_10m | blend_tau | pick_run | +3.8 [+3.5, +4.2] | 17 / 0 / 0 | yes |
| wind_speed_10m | blend_tau | pick_tau | +4.2 [+4.0, +4.5] | 17 / 0 / 0 | yes |
| wind_speed_10m | blend_tau_all | ens:NBM | +5.4 [+4.8, +5.9] | 17 / 0 / 0 | yes |
| wind_speed_10m | blend_tau_plus | ens:AIFS_ENS_MEAN | +3.1 [+2.8, +3.4] | 17 / 0 / 0 | yes |
| wind_speed_10m | blend_tau_plus | ens:ECMWF_ENS_MEAN | +2.3 [+2.0, +2.5] | 17 / 0 / 0 | yes |
| wind_speed_10m | blend_tau_plus | ens:GEFS_MEAN | +7.0 [+6.6, +7.3] | 17 / 0 / 0 | yes |
| wind_speed_10m | blend_tau_plus | ens:NBM | +5.0 [+4.4, +5.6] | 15 / 2 / 0 | yes |
| wind_speed_10m | blend_tau_plus | ens:NBM as issued | +6.5 [+5.5, +7.6] | 17 / 0 / 0 | yes |
| wind_speed_10m | pick_tau | ens:AIFS_ENS_MEAN | -2.2 [-2.6, -1.8] | 3 / 5 / 9 | no |
| wind_speed_10m | pick_tau | ens:ECMWF_ENS_MEAN | -3.1 [-3.5, -2.7] | 0 / 1 / 16 | no |
| wind_speed_10m | pick_tau | ens:GEFS_MEAN | +1.9 [+1.4, +2.4] | 13 / 1 / 3 | no |
| wind_speed_10m | pick_tau | ens:NBM | -0.2 [-0.9, +0.5] | 1 / 12 / 4 | no |
| wind_speed_10m | pick_tau | ens:NBM as issued | +1.4 [+0.3, +2.5] | 8 / 9 / 0 | no |
| wind_speed_10m | pick_tau | pick_run | -0.4 [-0.6, -0.2] | 2 / 6 / 9 | no |

### full: scorecard

**Temperature, deg C** (mean absolute error)

| lead, h | best single | one pick per run | pick per lead | **our blend** | our blend + ensembles | NBM | ECMWF ENS | AIFS ENS | GEFS |
|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| 12 | ECMWF_AIFS 1.27 | 1.24 | 1.16 = | 1.17 | 1.20 | 1.38 | 1.40 | 1.28 | 1.74 |
| 18 | ECMWF_AIFS 1.06 | 1.03 | 1.01 = | 0.98 | 1.00 | 1.17 | 1.16 | 1.05 | 1.29 |
| 24 | ECMWF_AIFS 1.05 | 1.05 = | 1.05 | 1.01 | 1.01 | 1.13 | 1.18 | 1.04 = | 1.21 |
| 30 | ECMWF_AIFS 1.23 | 1.21 = | 1.21 = | 1.18 | 1.19 | 1.28 | 1.39 | 1.23 | 1.56 |
| 36 | ECMWF_AIFS 1.36 | 1.32 = | 1.26 * | 1.30 | 1.32 | 1.49 | 1.53 | 1.36 | 1.82 |
| 42 | ECMWF_AIFS 1.14 | 1.12 = | 1.10 = | 1.10 | 1.11 | 1.26 | 1.29 | 1.12 = | 1.43 |
| 48 | ECMWF_AIFS 1.10 | 1.10 | 1.11 | 1.06 | 1.07 | 1.21 | 1.27 | 1.09 = | 1.30 |
| 60 | ECMWF_AIFS 1.46 | 1.44 = | 1.38 = | 1.37 | 1.39 | 1.56 | 1.57 | 1.43 | 1.89 |
| 72 | ECMWF_AIFS 1.14 | 1.14 = | 1.14 = | 1.13 | 1.14 | 1.28 | 1.34 | 1.14 = | 1.39 |
| 84 | ECMWF_AIFS 1.56 | 1.54 = | 1.51 = | 1.48 | 1.49 | 1.78 | 1.67 | 1.55 | 2.03 |
| 96 | ECMWF_AIFS 1.32 | 1.32 = | 1.33 = | 1.32 | 1.33 | 1.53 | 1.50 | 1.30 = | 1.60 |
| 108 | ECMWF_AIFS 1.70 | 1.68 = | 1.69 = | 1.65 | 1.67 | 1.96 | 1.83 | 1.71 | 2.17 |
| 120 | ECMWF_AIFS 1.42 | 1.42 = | 1.42 = | 1.48 | 1.48 | 1.76 | 1.64 | 1.44 = | 1.83 |
| 132 | ECMWF_AIFS 2.02 | 2.01 = | 2.04 | 1.89 | 1.92 | 2.22 | 2.08 | 1.97 | 2.46 |
| 144 | ECMWF_AIFS 1.63 | 1.64 = | 1.66 = | 1.64 | 1.64 | 1.95 | 1.82 | 1.59 = | 2.03 |
| 156 | ECMWF_AIFS 2.32 | 2.30 | 2.33 | 2.13 | 2.15 | 2.50 | 2.32 | 2.20 | 2.73 |
| 168 | ECMWF_AIFS 1.92 | 1.94 = | 1.93 = | 1.94 | 1.92 | 2.18 | 2.11 | 1.78 * | 2.31 |

**Wind speed, m/s** (mean absolute error)

| lead, h | best single | one pick per run | pick per lead | **our blend** | our blend + ensembles | NBM | ECMWF ENS | AIFS ENS | GEFS |
|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| 12 | ECMWF_IFS 1.12 | 1.13 | 1.09 | 1.06 | 1.07 | 1.07 = | 1.10 | 1.14 | 1.16 |
| 18 | UKMO_GLOBAL 1.25 | 1.23 | 1.23 | 1.17 | 1.17 | 1.19 = | 1.23 | 1.26 | 1.28 |
| 24 | ECMWF_AIFS 1.12 | 1.11 | 1.14 | 1.08 | 1.08 | 1.17 | 1.11 | 1.13 | 1.20 |
| 30 | ECMWF_AIFS 1.19 | 1.18 | 1.20 | 1.15 | 1.15 | 1.20 = | 1.19 | 1.18 | 1.25 |
| 36 | ECMWF_IFS 1.16 | 1.18 | 1.19 | 1.11 | 1.12 | 1.13 | 1.14 | 1.18 | 1.23 |
| 42 | ECMWF_AIFS 1.30 | 1.28 | 1.28 | 1.22 | 1.23 | 1.25 | 1.29 | 1.30 | 1.35 |
| 48 | ECMWF_AIFS 1.14 | 1.14 | 1.18 | 1.10 | 1.10 | 1.23 | 1.13 = | 1.15 | 1.24 |
| 60 | ECMWF_IFS 1.23 | 1.25 | 1.24 | 1.18 | 1.18 | 1.20 = | 1.19 = | 1.23 | 1.30 |
| 72 | ECMWF_AIFS 1.22 | 1.23 | 1.24 | 1.19 | 1.19 | 1.34 | 1.22 = | 1.22 = | 1.33 |
| 84 | ECMWF_AIFS 1.27 | 1.28 | 1.28 | 1.22 | 1.22 | 1.30 | 1.23 = | 1.25 | 1.37 |
| 96 | ECMWF_AIFS 1.27 | 1.28 | 1.31 | 1.23 | 1.22 | 1.42 | 1.23 = | 1.24 = | 1.38 |
| 108 | ECMWF_AIFS 1.35 | 1.36 | 1.37 | 1.31 | 1.31 | 1.41 | 1.33 = | 1.34 = | 1.43 |
| 120 | ECMWF_AIFS 1.34 | 1.36 | 1.39 | 1.30 | 1.29 | 1.55 | 1.31 = | 1.30 = | 1.48 |
| 132 | ECMWF_AIFS 1.44 | 1.45 | 1.47 | 1.38 | 1.37 | 1.49 | 1.40 = | 1.40 = | 1.49 |
| 144 | ECMWF_AIFS 1.47 | 1.50 | 1.52 | 1.42 | 1.41 | 1.66 | 1.44 | 1.41 = | 1.56 |
| 156 | ECMWF_AIFS 1.50 | 1.51 | 1.55 | 1.44 | 1.43 | 1.52 | 1.46 = | 1.45 = | 1.52 |
| 168 | ECMWF_AIFS 1.55 | 1.58 | 1.65 | 1.51 | 1.49 | 1.70 | 1.52 = | 1.47 = | 1.61 |

### full: every comparison

| variable | arm | against | all leads, % | leads won / tied / lost | meets the rule |
|---|---|---|---:|---:|---|
| temperature_2m | blend_tau | blend_equal | +1.8 [+1.6, +2.0] | 17 / 0 / 0 | yes |
| temperature_2m | blend_tau | blend_run | +0.3 [+0.2, +0.4] | 9 / 8 / 0 | yes |
| temperature_2m | blend_tau | ens:AIFS_ENS_MEAN | +2.0 [+0.5, +3.7] | 9 / 7 / 1 | no |
| temperature_2m | blend_tau | ens:ECMWF_ENS_MEAN | +12.1 [+10.0, +14.2] | 17 / 0 / 0 | yes |
| temperature_2m | blend_tau | ens:GEFS_MEAN | +22.7 [+19.8, +25.5] | 17 / 0 / 0 | yes |
| temperature_2m | blend_tau | ens:NBM | +13.7 [+11.7, +15.8] | 17 / 0 / 0 | yes |
| temperature_2m | blend_tau | ens:NBM as issued | +13.5 [+11.9, +15.3] | 17 / 0 / 0 | yes |
| temperature_2m | blend_tau | pick_run | +2.8 [-0.5, +6.3] | 4 / 13 / 0 | no |
| temperature_2m | blend_tau | pick_tau | +1.9 [-0.5, +4.7] | 4 / 12 / 1 | no |
| temperature_2m | blend_tau_all | ens:NBM | +12.8 [+11.2, +14.5] | 17 / 0 / 0 | yes |
| temperature_2m | blend_tau_plus | ens:AIFS_ENS_MEAN | +1.2 [+0.1, +2.6] | 5 / 11 / 1 | no |
| temperature_2m | blend_tau_plus | ens:ECMWF_ENS_MEAN | +11.4 [+9.5, +13.6] | 17 / 0 / 0 | yes |
| temperature_2m | blend_tau_plus | ens:GEFS_MEAN | +22.1 [+19.6, +24.5] | 17 / 0 / 0 | yes |
| temperature_2m | blend_tau_plus | ens:NBM | +13.0 [+11.2, +14.9] | 17 / 0 / 0 | yes |
| temperature_2m | blend_tau_plus | ens:NBM as issued | +12.9 [+11.5, +14.3] | 17 / 0 / 0 | yes |
| temperature_2m | pick_tau | ens:AIFS_ENS_MEAN | +0.0 [-2.4, +2.3] | 5 / 9 / 3 | no |
| temperature_2m | pick_tau | ens:ECMWF_ENS_MEAN | +10.4 [+7.7, +13.2] | 14 / 3 / 0 | yes |
| temperature_2m | pick_tau | ens:GEFS_MEAN | +21.2 [+18.3, +24.0] | 17 / 0 / 0 | yes |
| temperature_2m | pick_tau | ens:NBM | +12.0 [+8.5, +15.5] | 16 / 1 / 0 | yes |
| temperature_2m | pick_tau | ens:NBM as issued | +11.9 [+8.4, +14.8] | 15 / 2 / 0 | yes |
| temperature_2m | pick_tau | pick_run | +0.9 [-0.1, +2.0] | 4 / 13 / 0 | no |
| wind_speed_10m | blend_tau | blend_equal | +0.3 [+0.2, +0.3] | 14 / 3 / 0 | yes |
| wind_speed_10m | blend_tau | blend_run | +0.1 [+0.0, +0.1] | 6 / 11 / 0 | no |
| wind_speed_10m | blend_tau | ens:AIFS_ENS_MEAN | +2.7 [+1.2, +4.4] | 9 / 8 / 0 | yes |
| wind_speed_10m | blend_tau | ens:ECMWF_ENS_MEAN | +2.1 [+0.8, +3.4] | 7 / 10 / 0 | no |
| wind_speed_10m | blend_tau | ens:GEFS_MEAN | +9.1 [+7.7, +10.6] | 17 / 0 / 0 | yes |
| wind_speed_10m | blend_tau | ens:NBM | +7.5 [+5.7, +9.2] | 13 / 4 / 0 | yes |
| wind_speed_10m | blend_tau | ens:NBM as issued | +11.4 [+9.9, +13.3] | 15 / 2 / 0 | yes |
| wind_speed_10m | blend_tau | pick_run | +4.4 [+3.4, +6.1] | 17 / 0 / 0 | yes |
| wind_speed_10m | blend_tau | pick_tau | +5.5 [+4.5, +7.0] | 17 / 0 / 0 | yes |
| wind_speed_10m | blend_tau_all | ens:NBM | +8.1 [+6.5, +9.6] | 14 / 3 / 0 | yes |
| wind_speed_10m | blend_tau_plus | ens:AIFS_ENS_MEAN | +3.0 [+1.7, +4.3] | 11 / 6 / 0 | yes |
| wind_speed_10m | blend_tau_plus | ens:ECMWF_ENS_MEAN | +2.3 [+1.3, +3.4] | 11 / 6 / 0 | yes |
| wind_speed_10m | blend_tau_plus | ens:GEFS_MEAN | +9.4 [+8.2, +10.6] | 17 / 0 / 0 | yes |
| wind_speed_10m | blend_tau_plus | ens:NBM | +7.8 [+6.2, +9.3] | 11 / 6 / 0 | yes |
| wind_speed_10m | blend_tau_plus | ens:NBM as issued | +11.7 [+10.2, +13.5] | 15 / 2 / 0 | yes |
| wind_speed_10m | pick_tau | ens:AIFS_ENS_MEAN | -3.0 [-4.7, -1.5] | 2 / 7 / 8 | no |
| wind_speed_10m | pick_tau | ens:ECMWF_ENS_MEAN | -3.7 [-5.2, -2.5] | 0 / 6 / 11 | no |
| wind_speed_10m | pick_tau | ens:GEFS_MEAN | +3.8 [+1.8, +5.4] | 12 / 5 / 0 | yes |
| wind_speed_10m | pick_tau | ens:NBM | +2.1 [+0.7, +3.6] | 5 / 10 / 2 | no |
| wind_speed_10m | pick_tau | ens:NBM as issued | +6.3 [+4.9, +7.6] | 12 / 3 / 2 | no |
| wind_speed_10m | pick_tau | pick_run | -1.2 [-2.3, +0.1] | 1 / 11 / 5 | no |
