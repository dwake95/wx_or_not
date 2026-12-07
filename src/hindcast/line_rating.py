"""
Steady-state overhead-line ratings for the Topic 14 hindcast (Task D-4).

Uses the open-source `linerate` package (Statnett, MIT licence) implementation of
IEEE Std 738 (steady-state heat balance). This module only sets the reference
conductor and the weather inputs. It does not copy any `linerate` code.

Reference conductor: ACSR "Drake" 795 kcmil 26/7, the conductor in the IEEE 738
worked example. Properties are from IEEE 738-2012, Annex B example:
  D = 28.14 mm, R(25 C) = 7.283e-5 ohm/m, R(75 C) = 8.688e-5 ohm/m,
  emissivity = absorptivity = 0.8.
Core 7 x 3.45 mm -> core diameter 10.4 mm; outer-layer strand 4.44 mm;
aluminium area 402.8 mm^2 (795 kcmil). The magnetic-core correction is off
(two aluminium layers, negligible effect; IEEE 738 does not apply one).

Ratings (PREREG §6):
  dynamic  : air temperature, wind speed perpendicular to the line, solar heating
             = IEEE 738 clear-sky solar x (1 - 0.75 x cloud fraction)
  ambient  : air temperature only; wind 0.61 m/s perpendicular; clear-sky full sun
Max conductor temperature 75 C. Line azimuth 90 deg (east-west), conductor
height = station elevation.
"""
from __future__ import annotations

import numpy as np
from linerate.models.ieee738 import IEEE738
from linerate.types import Conductor, Span, Tower, Weather

T_MAX_C = 75.0
AMBIENT_WIND = 0.61          # m/s, IEEE 738 "still air" convention (2 ft/s)
CLOUD_SOLAR_FACTOR = 0.75    # solar heating x (1 - 0.75 * cloud)

DRAKE = Conductor(
    core_diameter=10.4e-3,
    conductor_diameter=28.14e-3,
    outer_layer_strand_diameter=4.44e-3,
    emissivity=0.8,
    solar_absorptivity=0.8,
    temperature1=25.0,
    temperature2=75.0,
    resistance_at_temperature1=7.283e-5,
    resistance_at_temperature2=8.688e-5,
    aluminium_cross_section_area=402.8e-6,
    constant_magnetic_effect=1.0,
    current_density_proportional_magnetic_effect=0.0,
    max_magnetic_core_relative_resistance_increase=1.0,
)


class _IEEE738Cloudy(IEEE738):
    """IEEE 738 with solar heating scaled by a per-sample factor (cloud)."""

    def __init__(self, span, weather, time, solar_factor):
        super().__init__(span, weather, time)
        self.solar_factor = solar_factor

    def compute_solar_heating(self):
        return super().compute_solar_heating() * self.solar_factor


def _span(lat: float, lon: float, elev_m: float = 0.0, azimuth_deg: float = 90.0) -> Span:
    # Two towers ~1 km apart along the requested azimuth.
    d = 0.01
    dlat = d * np.cos(np.radians(azimuth_deg))
    dlon = d * np.sin(np.radians(azimuth_deg)) / max(np.cos(np.radians(lat)), 1e-6)
    t1 = Tower(latitude=lat, longitude=lon, altitude=elev_m)
    t2 = Tower(latitude=lat + dlat, longitude=lon + dlon, altitude=elev_m)
    return Span(conductor=DRAKE, start_tower=t1, end_tower=t2, num_conductors=1)


def rating(time_utc, air_temp_c, wind_ms, cloud_frac, lat, lon, elev_m=0.0,
           t_max_c=T_MAX_C, perpendicular=True, azimuth_deg=90.0, attack_deg=None):
    """Vectorised steady-state ampacity [A].

    time_utc: array of numpy datetime64 (UTC); other inputs broadcast against it.
    Wind direction is set perpendicular to the line (PREREG §6).
    """
    time_utc = np.asarray(time_utc, dtype="datetime64[ns]")
    span = _span(lat, lon, elev_m, azimuth_deg)
    line_dir = np.radians(azimuth_deg)
    if attack_deg is not None:   # angle between wind and line (90 = perpendicular)
        wdir = line_dir + np.radians(attack_deg)
    else:
        wdir = line_dir + np.pi / 2 if perpendicular else line_dir
    w = Weather(
        air_temperature=np.asarray(air_temp_c, float),
        wind_direction=np.full(np.shape(time_utc), wdir),
        wind_speed=np.maximum(np.asarray(wind_ms, float), 0.0),
        ground_albedo=0.1,
    )
    cloud = np.asarray(cloud_frac, float)
    factor = 1.0 - CLOUD_SOLAR_FACTOR * np.clip(cloud, 0, 1)
    m = _IEEE738Cloudy(span, w, time_utc, factor)
    return m.compute_steady_state_ampacity(t_max_c, tolerance=0.5)


def dynamic_rating(time_utc, t2m_k, wspd, cloud, lat, lon, elev_m=0.0, attack_deg=None):
    return rating(time_utc, np.asarray(t2m_k) - 273.15, wspd, cloud, lat, lon, elev_m, attack_deg=attack_deg)


def ambient_rating(time_utc, t2m_k, lat, lon, elev_m=0.0):
    n = np.shape(time_utc)
    return rating(time_utc, np.asarray(t2m_k) - 273.15, np.full(n, AMBIENT_WIND),
                  np.zeros(n), lat, lon, elev_m)
