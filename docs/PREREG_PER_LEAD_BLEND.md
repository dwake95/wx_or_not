# Pre-registration: best model or blend at every lead time

**Written:** 2026-12-24, before any forecast in this test was scored.
**Branch:** `feature/per-lead-blend`. **Overlaps:** P2-5 (archive backfill),
P2-7 (matched cases, always-NBM, bias-corrected NBM), P2-10 (scorecard by tau).
This is a stand-alone test on public archives. It reads nothing from
`weather_dev` and changes nothing the pipeline runs.

## The question

Dean, 2026-12-24: pick the best model per tau, not just per run; and if the
blend of our available models is best, see whether it beats other ensemble
forecasts.

- **Q1.** Does choosing the best single model separately at each tau beat
  choosing one model for the whole run?
- **Q2.** Does a weighted blend, with weights fitted per tau, beat the per-tau
  pick?
- **Q3.** Does the blend of *our single models* beat each outside ensemble?
- **Q4.** Does a blend that also takes the outside ensembles as inputs beat the
  best of them?

## Data

| | Source | Used as |
|---|---|---|
| GFS 0.25 deg | dynamical.org archive | single |
| ECMWF IFS, control run | dynamical.org IFS ENS, member 0 | single |
| ECMWF AIFS single | dynamical.org archive | single |
| HRRR (to 48 h) | dynamical.org archive | single |
| CMC GDPS, ICON global, UKMO global, JMA GSM, ARPEGE world (to its range) | Open-Meteo `data_run` archive, true init time | single, **full-roster test only** |
| GEFS mean (31 members) | dynamical.org archive | outside ensemble |
| ECMWF ENS mean (51) | dynamical.org archive | outside ensemble |
| AIFS ENS mean (51) | dynamical.org archive | outside ensemble |
| NBM station bulletins (NBS, NBE), 07Z | `noaa-nbm-grib2-pds` | outside blend |
| Observations | GHCN-Hourly | truth |

**Ensemble-mean wind is the mean of the members' speeds**, not the speed of the
mean vector. The second shrinks as members disagree and would hand us an
artificially weak opponent. The vector form is kept as a diagnostic only.

**Sites:** the 26 core METAR stations and the 26 further ASOS sites of the DOE
hindcast (52). Coordinates from the GHCN-Hourly station list. Buoys are out of scope:
neither the bulletins nor GHCN-Hourly cover them consistently.

**Extraction:** bilinear from regular grids, nearest cell from HRRR and ICON's
native grids, for every site. Same rule for our models and for opponents.

**Runs:** 00Z only. The decision is taken at 10Z, when every 00Z run used here
had been published. NBM is the 07Z issue, the newest of its four main cycles at
that time. **Tau is counted from 00Z for everyone.**

**Taus:** 12, 18, 24, 30, 36, 42, 48, 60, 72, 84, 96, 108, 120, 132, 144, 156,
168 h. The bulletins are 3-hourly to about 72 h and 12-hourly after.

**Variables:** `temperature_2m` (deg C), `wind_speed_10m` (m/s).

**Truth:** the routine report nearest the valid hour within -20 to +10 minutes,
unflagged and physically plausible.

## Two tests

- **Long test:** inits 2025-07-15 to 2026-12-20; singles are GFS, IFS, AIFS and
  HRRR. Scored from 2025-09-15, after warm-up. Covers a full winter.
- **Full-roster test:** inits 2026-09-22 (the oldest the archive keeps) to
  2026-12-20; all nine singles. Scored from 2026-11-01. Short, so its
  intervals will be wide.

A case is (init, site, tau, variable). **Every arm is scored on the same cases:**
a case counts only if every model in the test that reaches that tau, every
outside ensemble and the observation are present.

## No look-ahead

At init date D, anything fitted uses only errors whose **valid time is at or
before D 00Z**. For tau = 168 h that means the newest usable run is 7 days old.
The rules below have no parameter tuned on results. All constants are set here.

- **Bias correction, identical for every model and every opponent, NBM
  included:** subtract the mean error of the last 30 eligible inits at that site,
  tau and variable, shrunk by n/(n+5). Speeds are clipped at zero.
- **Skill:** mean absolute and mean squared error of the bias-corrected value
  over the last 45 eligible inits at that tau, shrunk to the all-site figure with
  weight n/(n+30). The corrected values used here are the ones served at the
  time, not re-corrected in hindsight.

## Arms

| arm | definition |
|---|---|
| `single:<m>` | each single model |
| `pick_run` | one single model per site for the whole run: lowest skill MAE averaged over the taus that every single reaches |
| `pick_tau` | lowest skill MAE at that tau |
| `blend_equal` | plain mean of the singles that reach that tau |
| `blend_run` | inverse-MSE weights, one set for the whole run |
| `blend_tau` | inverse-MSE weights fitted at that tau. **Primary "our blend".** |
| `blend_tau_plus` | as `blend_tau`, with GEFS, ECMWF ENS and AIFS ENS means added as inputs |
| `blend_tau_all` | as above, with NBM added too |
| `ens:<e>` | each outside ensemble |

Every arm is also reported from uncorrected values, so the reader can see how much is
bias correction and how much is choice.

## Scoring

- **Primary:** MAE per tau, and the paired % difference against the opponent.
- **Interval:** 95%, bootstrap over 7-day blocks of init dates, 1,000 resamples.
- **Words:** *win* if the interval is entirely in our favour, *loss* if entirely against
  us, otherwise *tie*. Every one is reported, including the losses.
- **Secondary:** strong-wind events, observed or forecast speed at or above 9 m/s
  (about 20 mph): POD, false-alarm ratio and CSI. A mean smooths peaks, so a
  blend can win on MAE and lose here. Also: December to March alone.
- 17 taus by 2 variables gives 34 comparisons per opponent; one or two would
  read as wins by chance. No single tau is quoted as a finding on its own.

**Our blend "beats" an opponent** for a variable if it wins at more than half
the taus and loses at none.

## Sensitivity checks fixed in advance

- **S1.** NBM's **13Z** issue in place of 07Z in the full-roster period, at tau >= 24 h.
  It is issued after our decision time, so it is a harder opponent than is fair.
- **S2.** Core sites only.

Anything else done after seeing scores is labelled exploratory.

## Known limits

- The bulletins give whole degrees F and whole knots. That adds about 0.16 deg C and
  0.15 m/s of rounding noise (standard deviation) to NBM, which slightly helps us.
- NBM already contains GFS, GEFS and ECMWF inputs. Beating it with a blend of
  those inputs is a statement about site-level correction and weighting, not
  about new information.
- NBM changed version inside the long test.
- Two valid hours a day beyond 48 h (00Z and 12Z): late afternoon and early
  morning over the US. Midday is not tested.

## Clarifications made before scoring (2026-12-24)

Settled while writing the code, before any arm was scored. The only errors seen by then
were raw single-model MAEs on four inits (Dec 1-4), used to check units and times.

- `pick_run` must serve the whole run, so its candidates are the singles that
  reach 168 h. `blend_run` takes its weights from the taus that every single reaches and
  re-normalises over the models present at each tau.
- "Last 30 / 45 eligible inits" are the last 30 / 45 calendar days ending at the newest
  verified run, averaged over the days present.
- A model "reaches" a tau if it is present in more than half of all cases there.
- Observations: codes 2, 3, 4, 6 and 7 are dropped, and so is a report more than 12 (deg C or
  m/s) from both neighbouring hours. The archive has unflagged 30-45 m/s spikes.
- ICON is read from its native grid, because the archive's regular-grid copy ends on
  2026-11-30.
