#!/usr/bin/env python3
"""Offline Sun-only celestial position fixing on a *spherical* Earth.

Two supported field observations:
  * 'shadow': height of a vertical pole and length of its level-ground shadow
  * 'sextant': measured altitude of the Sun's limb against the sea horizon

Also accepts 'altitude' as an advanced input for an already-corrected geometric
Sun-center altitude, useful for instrument integrations and validation.

No external packages, GPS, internet services, or sight-reduction tables.
This is an educational/experimental tool, NOT a primary navigation instrument.

Solar ephemeris: US Naval Observatory, Computing Approximate Solar Coordinates
https://aa.usno.navy.mil/faq/sun_approx
Solar altitude corrections: US Naval Observatory celestial navigation notes
https://aa.usno.navy.mil/data/celnav
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass
from datetime import datetime, timezone
import json
import math
from pathlib import Path
import sys
from typing import Any

D2R = math.pi / 180.0
R2D = 180.0 / math.pi
Vector = tuple[float, float, float]


def clamp(x: float, lower: float = -1.0, upper: float = 1.0) -> float:
    return min(max(x, lower), upper)


def norm_lon(degrees: float) -> float:
    """East-positive longitude in [-180, 180)."""
    return (degrees + 180.0) % 360.0 - 180.0


def dot(a: Vector, b: Vector) -> float:
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


def cross(a: Vector, b: Vector) -> Vector:
    return (a[1] * b[2] - a[2] * b[1],
            a[2] * b[0] - a[0] * b[2],
            a[0] * b[1] - a[1] * b[0])


def length(a: Vector) -> float:
    return math.sqrt(dot(a, a))


def scale(a: Vector, k: float) -> Vector:
    return (a[0] * k, a[1] * k, a[2] * k)


def add(a: Vector, b: Vector) -> Vector:
    return (a[0] + b[0], a[1] + b[1], a[2] + b[2])


def unit(a: Vector) -> Vector:
    n = length(a)
    if n < 1e-14:
        raise ValueError('Cannot normalize a zero-length vector.')
    return scale(a, 1.0 / n)


def ll_to_vector(lat: float, lon: float) -> Vector:
    p, l = lat * D2R, lon * D2R
    return (math.cos(p) * math.cos(l),
            math.cos(p) * math.sin(l),
            math.sin(p))


def vector_to_ll(p: Vector) -> tuple[float, float]:
    p = unit(p)
    return (math.atan2(p[2], math.hypot(p[0], p[1])) * R2D,
            norm_lon(math.atan2(p[1], p[0]) * R2D))


def angular_distance(a: Vector, b: Vector) -> float:
    return math.atan2(length(cross(a, b)), dot(a, b))


def parse_utc(value: str) -> datetime:
    """Require an explicitly UTC timestamp (Z or +00:00); reject local time."""
    if not isinstance(value, str):
        raise ValueError('time_utc must be a string in ISO-8601 UTC format.')
    value = value.strip()
    if value.endswith(('Z', 'z')):
        value = value[:-1] + '+00:00'
    try:
        dt = datetime.fromisoformat(value)
    except ValueError as exc:
        raise ValueError(f'Invalid time_utc: {value!r}; use 2026-06-21T13:00:00Z') from exc
    if dt.tzinfo is None or dt.utcoffset().total_seconds() != 0:
        raise ValueError('time_utc must explicitly specify UTC with Z or +00:00.')
    if not 1800 <= dt.year <= 2199:
        raise ValueError('The approximate solar model is intended for years 1800-2199.')
    return dt.astimezone(timezone.utc)


def angle(value: Any) -> float:
    """Parse signed decimal degrees or degrees:arcminutes, e.g. 42:18.6."""
    if isinstance(value, bool):
        raise ValueError('An angle must be a number or degrees:minutes.')
    if isinstance(value, (int, float)):
        result = float(value)
    elif isinstance(value, str):
        s = value.strip()
        if ':' in s:
            parts = s.split(':')
            if len(parts) != 2:
                raise ValueError('Use degrees:minutes, e.g. 42:18.6')
            a, b = float(parts[0]), float(parts[1])
            if not 0 <= b < 60:
                raise ValueError('Arcminutes must be 0 to less than 60.')
            sign = -1.0 if parts[0].strip().startswith('-') else 1.0
            result = sign * (abs(a) + b / 60.0)
        else:
            result = float(s)
    else:
        raise ValueError('An angle must be a number or degrees:minutes.')
    if not math.isfinite(result):
        raise ValueError('Angles must be finite.')
    return result


def finite_number(obj: dict[str, Any], key: str, default: float | None = None) -> float:
    if key not in obj:
        if default is None:
            raise ValueError(f'Missing required field {key!r}.')
        return default
    try:
        val = float(obj[key])
    except (ValueError, TypeError) as exc:
        raise ValueError(f'{key} must be a number.') from exc
    if not math.isfinite(val):
        raise ValueError(f'{key} must be finite.')
    return val


@dataclass(frozen=True)
class SolarPosition:
    latitude: float
    longitude: float
    distance_au: float
    semidiameter_deg: float
    equation_of_time_minutes: float


def sun_position(dt: datetime) -> SolarPosition:
    """Approximate *geocentric* Sun declination and subsolar longitude.

    USNO model: about 1 arcminute angular accuracy within 1800-2200.
    Julian date uses UTC as a practical approximation to UT1; the ephemeris
    is approximate and not a high-precision TT/UT1 astronomical almanac.
    """
    jd = dt.timestamp() / 86400.0 + 2440587.5
    days = jd - 2451545.0
    g = (357.529 + 0.98560028 * days) % 360.0
    q = (280.459 + 0.98564736 * days) % 360.0
    g_r = g * D2R
    ecl_lon = (q + 1.915 * math.sin(g_r) + 0.020 * math.sin(2 * g_r)) % 360.0
    e = (23.439 - 0.00000036 * days) * D2R
    l_r = ecl_lon * D2R
    declination = math.asin(math.sin(e) * math.sin(l_r)) * R2D
    ra = (math.atan2(math.cos(e) * math.sin(l_r), math.cos(l_r)) * R2D) % 360.0
    eqt = norm_lon(q - ra) * 4.0  # minutes of time, apparent minus mean
    utc_minutes = (dt.hour * 60.0 + dt.minute + dt.second / 60.0
                   + dt.microsecond / 60_000_000.0)
    # Local solar noon occurs when 720 = UTC_min + EqT + 4 * east_longitude.
    subsolar_lon = norm_lon((720.0 - utc_minutes - eqt) / 4.0)
    r_au = 1.00014 - 0.01671 * math.cos(g_r) - 0.00014 * math.cos(2 * g_r)
    return SolarPosition(declination, subsolar_lon, r_au, 0.2666 / r_au, eqt)


def atmospheric_refraction_minutes(apparent_center_altitude: float,
                                    pressure_hpa: float = 1010.0,
                                    temperature_c: float = 10.0) -> float:
    """Bennett approximate astronomical refraction (positive arcminutes).

    Approximation used only from 1 to 90 degrees. Near the horizon refraction
    is especially variable; altitude below 1 degree is deliberately refused.
    """
    h = apparent_center_altitude
    if not 1.0 <= h <= 90.0:
        raise ValueError('Apparent Sun-center altitude must be 1° to 90° for the refraction model.')
    if pressure_hpa <= 0 or not -90.0 <= temperature_c <= 60.0:
        raise ValueError('Unphysical atmospheric pressure or temperature.')
    r_arcmin = (1.0 / math.tan((h + 7.31 / (h + 4.4)) * D2R)
                * (pressure_hpa / 1010.0) * (283.0 / (273.0 + temperature_c)))
    return max(0.0, r_arcmin)


def altitude_from_shadow(obj: dict[str, Any], solar: SolarPosition) -> tuple[float, str]:
    h = finite_number(obj, 'pole_height_m')
    l = finite_number(obj, 'shadow_length_m')
    if h <= 0 or l < 0:
        raise ValueError('Pole height must be positive and shadow length nonnegative.')
    if l == 0:
        raise ValueError('Zero shadow length is too close to zenith for a reliable fix.')
    apparent = math.degrees(math.atan2(h, l))
    return center_to_geocentric(apparent, obj, solar), f'shadow {h:g} m / {l:g} m'


def center_to_geocentric(apparent: float, obj: dict[str, Any],
                          solar: SolarPosition) -> float:
    pressure = finite_number(obj, 'pressure_hpa', 1010.0)
    temp = finite_number(obj, 'temperature_c', 10.0)
    refr = atmospheric_refraction_minutes(apparent, pressure, temp) / 60.0
    # Solar horizontal parallax: 8.794 arcseconds / Earth-Sun distance (AU).
    parallax = (8.794 / 3600.0) / solar.distance_au * math.cos(apparent * D2R)
    geom = apparent - refr + parallax
    if not 0 < geom <= 90:
        raise ValueError('Corrected geometric altitude must be between 0° and 90°.')
    return geom


def altitude_from_sextant(obj: dict[str, Any], solar: SolarPosition) -> tuple[float, str]:
    hs = angle(obj.get('sextant_altitude_deg', None))
    if not 0 <= hs <= 90:
        raise ValueError('Sextant altitude must be from 0° to 90°.')
    limb = str(obj.get('limb', 'lower')).lower()
    if limb not in ('lower', 'upper', 'center'):
        raise ValueError('limb must be lower, upper, or center.')
    if str(obj.get('horizon', 'sea')).lower() != 'sea':
        raise ValueError('Raw sextant mode requires a visible sea horizon; use altitude mode otherwise.')
    eye = finite_number(obj, 'height_of_eye_m', 0.0)
    if eye < 0:
        raise ValueError('height_of_eye_m cannot be negative.')
    correction = finite_number(obj, 'index_correction_minutes', 0.0)
    dip = 1.76 * math.sqrt(eye) / 60.0
    limb_alt = hs + correction / 60.0 - dip
    # Convert the measured upper/lower limb to the optical center of the Sun.
    adjust = {'lower': solar.semidiameter_deg,
              'upper': -solar.semidiameter_deg, 'center': 0.0}[limb]
    apparent_center = limb_alt + adjust
    geom = center_to_geocentric(apparent_center, obj, solar)
    return geom, f'sextant {hs:.4f}° ({limb} limb)'


@dataclass(frozen=True)
class Observation:
    timestamp: datetime
    method: str
    altitude_deg: float  # geometric geocentric Sun-center altitude
    sun_lat: float
    sun_lon: float
    descriptor: str

    @property
    def sun_vector(self) -> Vector:
        return ll_to_vector(self.sun_lat, self.sun_lon)


def parse_observation(obj: dict[str, Any]) -> Observation:
    if not isinstance(obj, dict):
        raise ValueError('Each observation must be a JSON object.')
    dt = parse_utc(obj.get('time_utc', ''))
    solar = sun_position(dt)
    have_lat = 'sun_latitude_deg' in obj
    have_lon = 'sun_longitude_deg' in obj
    if have_lat != have_lon:
        raise ValueError('Manual subsolar override needs BOTH latitude and longitude.')
    if have_lat:
        sunlat = finite_number(obj, 'sun_latitude_deg')
        sunlon = finite_number(obj, 'sun_longitude_deg')
        if not -90 <= sunlat <= 90 or not -180 <= sunlon <= 180:
            raise ValueError('Invalid subsolar latitude or longitude.')
    else:
        sunlat, sunlon = solar.latitude, solar.longitude
    method = str(obj.get('method', '')).lower()
    if method == 'shadow':
        alt, descriptor = altitude_from_shadow(obj, solar)
    elif method == 'sextant':
        alt, descriptor = altitude_from_sextant(obj, solar)
    elif method == 'altitude':
        alt = angle(obj.get('geometric_altitude_deg', None))
        if not 0 <= alt <= 90:
            raise ValueError('Already-corrected geometric altitude must be 0° to 90°.')
        descriptor = f'already-corrected altitude {alt:.4f}°'
    else:
        raise ValueError('method must be "shadow" or "sextant" (or advanced "altitude").')
    return Observation(dt, method, alt, sunlat, norm_lon(sunlon), descriptor)


def predicted_altitude(v: Vector, sun: Vector) -> float:
    return math.asin(clamp(dot(v, sun)))


def exact_two_circle_intersections(a: Observation, b: Observation) -> list[Vector]:
    """Intersection of two planes and the unit sphere; exactly 0, 1, or 2 fixes."""
    n1, n2 = a.sun_vector, b.sun_vector
    t1, t2 = math.sin(a.altitude_deg * D2R), math.sin(b.altitude_deg * D2R)
    cossep = dot(n1, n2)
    den = 1.0 - cossep * cossep
    if den < 1e-10:
        raise ValueError('Subsolar points are coincident or antipodal; observations are degenerate.')
    alpha = (t1 - cossep * t2) / den
    beta = (t2 - cossep * t1) / den
    base = add(scale(n1, alpha), scale(n2, beta))
    q = 1.0 - dot(base, base)
    if q < -1e-10:
        return []  # no exact common position on the Earth sphere
    if q < 1e-12:
        return [unit(base)]
    along = scale(unit(cross(n1, n2)), math.sqrt(q))
    return [unit(add(base, along)), unit(add(base, scale(along, -1.0)))]


def rms_residual_rad(v: Vector, obs: list[Observation]) -> float:
    return math.sqrt(sum((predicted_altitude(v, o.sun_vector) - o.altitude_deg * D2R) ** 2
                         for o in obs) / len(obs))


def tangent_basis(v: Vector) -> tuple[Vector, Vector]:
    east = cross((0, 0, 1), v)
    if length(east) < 1e-8:
        east = cross((0, 1, 0), v)
    east = unit(east)
    north = unit(cross(v, east))
    return east, north


def residual_and_jacobian(v: Vector, obs: list[Observation]):
    t1, t2 = tangent_basis(v)
    residuals = []
    jac = []
    for o in obs:
        n = o.sun_vector
        dp = clamp(dot(n, v))
        residuals.append(math.asin(dp) - o.altitude_deg * D2R)
        gain = 1.0 / max(1e-7, math.sqrt(max(0.0, 1.0 - dp * dp)))
        jac.append((dot(n, t1) * gain, dot(n, t2) * gain))
    return residuals, jac, t1, t2


def refine_position(v: Vector, obs: list[Observation]) -> Vector:
    """Damped nonlinear least-squares minimizing *altitude-angle* errors."""
    v = unit(v)
    damping = 1e-5
    for _ in range(100):
        residuals, jac, t1, t2 = residual_and_jacobian(v, obs)
        cost = sum(x * x for x in residuals)
        aa = sum(x * x for x, _ in jac)
        bb = sum(x * y for x, y in jac)
        cc = sum(y * y for _, y in jac)
        ga = sum(j[0] * r for j, r in zip(jac, residuals))
        gb = sum(j[1] * r for j, r in zip(jac, residuals))
        accepted = False
        for _ in range(16):
            A, C = aa + damping, cc + damping
            det = A * C - bb * bb
            if det <= 0:
                damping *= 10
                continue
            dx = (-C * ga + bb * gb) / det
            dy = (bb * ga - A * gb) / det
            step = math.hypot(dx, dy)
            if step < 1e-12:
                return v
            if step > 0.4:
                dx *= 0.4 / step
                dy *= 0.4 / step
            proposed = unit(add(v, add(scale(t1, dx), scale(t2, dy))))
            new_cost = sum((predicted_altitude(proposed, o.sun_vector) - o.altitude_deg * D2R) ** 2
                           for o in obs)
            if new_cost < cost - 1e-17:
                v = proposed
                damping = max(damping * 0.25, 1e-12)
                accepted = True
                break
            damping *= 10.0
        if not accepted:
            break
    return v


def pair_candidates(obs: list[Observation]) -> list[Vector]:
    seeds: list[Vector] = []
    for i in range(len(obs)):
        for j in range(i + 1, len(obs)):
            if len(seeds) >= 80:
                return seeds
            try:
                seeds.extend(exact_two_circle_intersections(obs[i], obs[j]))
            except ValueError:
                pass
    return seeds


def location_candidates(obs: list[Observation]) -> list[tuple[Vector, float]]:
    if len(obs) < 2:
        return []
    if len(obs) == 2:
        raw = exact_two_circle_intersections(*obs)
        return [(v, rms_residual_rad(v, obs)) for v in raw]
    seeds = pair_candidates(obs)
    # Wide multistart avoids prematurely selecting a wrong hemisphere/local minimum.
    for lat in (-80, -55, -30, -5, 20, 45, 70, 89):
        for lon in range(-180, 180, 45):
            seeds.append(ll_to_vector(lat, lon))
    solutions: list[tuple[Vector, float]] = []
    for seed in seeds:
        v = refine_position(seed, obs)
        score = rms_residual_rad(v, obs)
        if any(angular_distance(v, other) < 0.002 for other, _ in solutions):
            continue
        solutions.append((v, score))
    solutions.sort(key=lambda it: it[1])
    if not solutions:
        return []
    best = solutions[0][1]
    # Keep competing statistically plausible locations, not remote bad local minima.
    plausible = [s for s in solutions if s[1] <= max(0.12 * D2R, 3.0 * best + 0.01 * D2R)]
    return plausible[:8] if plausible else solutions[:1]


def geometry_ratio(v: Vector, obs: list[Observation]) -> float:
    """Ratio of weak/strong eigenvalues' square roots (0 = no 2-D information)."""
    _, j, _, _ = residual_and_jacobian(v, obs)
    a = sum(p * p for p, _ in j)
    b = sum(p * q for p, q in j)
    c = sum(q * q for _, q in j)
    rad = math.sqrt((a-c)**2 + 4*b*b)
    maximum = (a+c+rad)/2
    minimum = (a+c-rad)/2
    return math.sqrt(max(0.0, minimum) / maximum) if maximum > 0 else 0.0


def angular_sep_deg(a: tuple[float, float], b: tuple[float, float]) -> float:
    return angular_distance(ll_to_vector(*a), ll_to_vector(*b)) * R2D


def solve_observations(obj: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(obj, dict):
        raise ValueError('Root JSON must be an object with "observations".')
    raw = obj.get('observations')
    if not isinstance(raw, list) or not raw:
        raise ValueError('Please supply a nonempty observations array.')
    obs: list[Observation] = []
    for i, x in enumerate(raw, 1):
        try:
            obs.append(parse_observation(x))
        except (ValueError, TypeError, KeyError) as exc:
            raise ValueError(f'Observation {i}: {exc}') from exc
    info = [{'time_utc': o.timestamp.isoformat().replace('+00:00', 'Z'),
             'method': o.method, 'details': o.descriptor,
             'corrected_altitude_deg': round(o.altitude_deg, 6),
             'subsolar_latitude_deg': round(o.sun_lat, 6),
             'subsolar_longitude_deg': round(o.sun_lon, 6)} for o in obs]
    out: dict[str, Any] = {'observations': info, 'candidates': [], 'warnings': [],
                           'spherical_earth': True, 'stationary_observer': True}
    if len(obs) < 2:
        out['status'] = 'insufficient_observations'
        out['warnings'].append('A single altitude defines a circle, not a unique latitude/longitude.')
        return out
    times = [o.timestamp for o in obs]
    if (max(times)-min(times)).total_seconds() < 15 * 60:
        out['warnings'].append('Observations are less than 15 minutes apart; geometry may be weak.')
    approx = obj.get('approximate_position')
    approx_ll = None
    if approx is not None:
        if not isinstance(approx, dict):
            raise ValueError('approximate_position must be an object with latitude/longitude.')
        approx_ll = (finite_number(approx, 'latitude'), finite_number(approx, 'longitude'))
        if not -90 <= approx_ll[0] <= 90 or not -180 <= approx_ll[1] <= 180:
            raise ValueError('approximate_position is not valid latitude/longitude.')
    try:
        results = location_candidates(obs)
    except ValueError as exc:
        out['status'] = 'degenerate_geometry'
        out['warnings'].append(str(exc))
        return out
    if not results:
        out['status'] = 'no_exact_fix'
        out['warnings'].append('These two altitude circles do not intersect on the sphere. Check time and readings, or add observations.')
        return out
    if len(obs) >= 3 and results[0][1] > 10.0 / 60.0 * D2R:
        out['warnings'].append('Best fit misses observed solar altitudes by more than 10 arcminutes RMS; check inputs and movement.')
    candidates = []
    for v, error in results:
        lat, lon = vector_to_ll(v)
        candidates.append({'latitude': round(lat, 7), 'longitude': round(lon, 7),
                           'rms_altitude_error_arcmin': round(error * R2D * 60.0, 3),
                           'geometry_ratio': round(geometry_ratio(v, obs), 4)})
    if approx_ll is not None:
        candidates.sort(key=lambda c: angular_sep_deg((c['latitude'], c['longitude']), approx_ll))
        out['warnings'].append('Candidates ordered by proximity to approximate_position, not just best fit.')
    else:
        if len(candidates) > 1:
            out['warnings'].append('Multiple plausible fixes: use a rough region or additional, well-spaced observations.')
    if candidates[0]['geometry_ratio'] < 0.04:
        out['warnings'].append('Weak observation geometry: latitude/longitude may be especially sensitive to error.')
    out['candidates'] = candidates
    out['status'] = 'candidate_fixes' if len(candidates) > 1 else 'fix'
    return out


def format_dms(value: float, latitude: bool) -> str:
    cardinal = ('N' if value >= 0 else 'S') if latitude else ('E' if value >= 0 else 'W')
    amount = abs(value)
    deg = int(amount)
    minutes_total = (amount - deg) * 60
    minutes = int(minutes_total)
    seconds = round((minutes_total - minutes) * 60, 1)
    if seconds >= 60:
        seconds -= 60
        minutes += 1
    if minutes >= 60:
        minutes -= 60
        deg += 1
    return f'{deg}°{minutes:02d}\'{seconds:04.1f}"{cardinal}'


def print_report(result: dict[str, Any]) -> None:
    print('\nSOLAR POSITION FIX — SPHERICAL EARTH')
    print('===================================')
    for i, o in enumerate(result['observations'], 1):
        print(f"{i}. {o['time_utc']} | {o['details']}")
        print(f"   Corrected altitude: {o['corrected_altitude_deg']:.5f}°; "
              f"subsolar lat/lon: {o['subsolar_latitude_deg']:+.5f}°, "
              f"{o['subsolar_longitude_deg']:+.5f}°")
    if result['candidates']:
        print('\nCANDIDATE POSITIONS (north/east positive decimal degrees)')
        for idx, c in enumerate(result['candidates'], 1):
            lat, lon = c['latitude'], c['longitude']
            print(f'  {idx}. Latitude: {abs(lat):.5f}° {"N" if lat>=0 else "S"}, '
                  f'Longitude: {abs(lon):.5f}° {"E" if lon>=0 else "W"}')
            print(f'     Signed decimal: {lat:+.6f}, {lon:+.6f}')
            print(f'     DMS: {format_dms(lat, True)}, {format_dms(lon, False)}')
            print(f"     Altitude fit RMS: {c['rms_altitude_error_arcmin']:.3f}' | "
                  f"geometry ratio: {c['geometry_ratio']:.3f}")
    for w in result['warnings']:
        print(f'\nWARNING: {w}')
    print('\nExperimental only; do not use as the sole means of real-world navigation.')


def prompt_float(prompt: str, default: float | None = None) -> float:
    while True:
        raw = input(f'{prompt}' + (f' [{default}]' if default is not None else '') + ': ').strip()
        try:
            value = float(raw) if raw else (float(default) if default is not None else None)
            if value is None or not math.isfinite(value):
                raise ValueError()
            return value
        except ValueError:
            print('Please enter a valid number.')


def interactive() -> dict[str, Any]:
    print('SUN FIX: Sun-only navigation (stationary observer; UTC time required)')
    print('Sextant angles: decimal degrees or degrees:minutes (e.g., 42:18.6).')
    observations = []
    while True:
        mode = input('\nObservation method [s]hadow / [x] sextant / [d]one: ').strip().lower()
        if mode in ('d', 'done', ''):
            break
        if mode not in ('s', 'shadow', 'x', 'sextant'):
            print('Choose s, x, or d.')
            continue
        obj: dict[str, Any] = {'method': 'shadow' if mode.startswith('s') else 'sextant'}
        obj['time_utc'] = input('Exact observation time UTC [YYYY-MM-DDTHH:MM:SSZ]: ').strip()
        if obj['method'] == 'shadow':
            obj['pole_height_m'] = prompt_float('Pole height in metres')
            obj['shadow_length_m'] = prompt_float('Horizontal shadow length in metres')
        else:
            obj['sextant_altitude_deg'] = input('Sextant angle [42.5 or 42:30.0]: ').strip()
            obj['limb'] = input('Observed Sun limb [lower/upper/center, default lower]: ').strip().lower() or 'lower'
            obj['height_of_eye_m'] = prompt_float('Height of eye above sea surface (m)', 2.0)
            obj['index_correction_minutes'] = prompt_float('Signed correction to ADD (arcmin)', 0.0)
        obj['pressure_hpa'] = prompt_float('Air pressure in hPa', 1010.0)
        obj['temperature_c'] = prompt_float('Air temperature in Celsius', 10.0)
        manual = input('Manually enter subsolar lat/lon? [y/N]: ').strip().lower()
        if manual in ('y', 'yes'):
            obj['sun_latitude_deg'] = prompt_float('Subsolar latitude, N positive')
            obj['sun_longitude_deg'] = prompt_float('Subsolar longitude, E positive')
        try:
            check = parse_observation(obj)
        except ValueError as exc:
            print(f'Invalid observation: {exc}. Please reenter it.')
            continue
        observations.append(obj)
        print(f'Added observation {len(observations)}. Geometric Sun altitude: {check.altitude_deg:.4f}°')
    data: dict[str, Any] = {'observations': observations}
    if len(observations) >= 2 and input('Do you have a rough latitude/longitude to choose among fixes? [y/N]: ').strip().lower() == 'y':
        data['approximate_position'] = {'latitude': prompt_float('Rough latitude N+'),
                                        'longitude': prompt_float('Rough longitude E+')}
    return data


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--input', '-i', type=Path, help='JSON observations file; default is interactive mode')
    parser.add_argument('--output', '-o', type=Path, help='Optionally save results as JSON')
    args = parser.parse_args(argv)
    try:
        if args.input is None:
            data = interactive()
        else:
            data = json.loads(args.input.read_text(encoding='utf-8'))
        if not data.get('observations'):
            print('No observations were supplied.')
            return 1
        result = solve_observations(data)
        print_report(result)
        if args.output:
            args.output.write_text(json.dumps(result, indent=2) + '\n', encoding='utf-8')
            print(f'\nSaved results to {args.output}')
        return 0 if result['candidates'] or result['status'] == 'insufficient_observations' else 2
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        print(f'ERROR: {exc}', file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print('\nStopped.', file=sys.stderr)
        return 130


if __name__ == '__main__':
    sys.exit(main())
