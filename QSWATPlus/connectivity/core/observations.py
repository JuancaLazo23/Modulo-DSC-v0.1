# -*- coding: utf-8 -*-
"""
Observed outlet Q/SSC parsing and SYobs skeleton (Phase 4).

This module intentionally keeps formats flexible and avoids strict ISO date
requirements. It does not implement DSC/FCI; it only integrates observed
sediment mass for event windows.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
import csv
import os
from statistics import median
from typing import Any, Dict, List, Optional, Tuple

from .event_registry import EventRecord, parse_datetime_flexible


@dataclass
class ObsPoint:
    t: datetime
    q_m3s: float
    ssc_kgm3: float


@dataclass
class ObsLoadResult:
    ok: bool
    message: str
    ssc_units: str  # "mg/L" or "g/L" or "unknown"
    total_rows: int
    skipped_rows: int
    points: List[ObsPoint]
    warnings: List[str]


def read_outlet_q_ssc_csv(path: str) -> ObsLoadResult:
    if not path or not os.path.isfile(path):
        return ObsLoadResult(
            ok=False,
            message='CSV no encontrado: {0}'.format(path),
            ssc_units='unknown',
            total_rows=0,
            skipped_rows=0,
            points=[],
            warnings=[],
        )

    warnings: List[str] = []
    points: List[ObsPoint] = []
    total_rows = 0
    skipped = 0
    with open(path, 'r', newline='', encoding='utf-8-sig') as handle:
        reader = csv.DictReader(handle)
        if not reader.fieldnames:
            return ObsLoadResult(False, 'CSV sin cabecera.', 'unknown', 0, 0, [], [])
        fieldnames = list(reader.fieldnames)
        norm = {name: _norm(name) for name in fieldnames}

        ts_field = _pick_timestamp_field(fieldnames, norm)
        q_field = _pick_q_field(fieldnames, norm)
        ssc_field, ssc_units = _pick_ssc_field(fieldnames, norm)
        if not q_field or not ssc_field:
            return ObsLoadResult(
                ok=False,
                message='No se detectó columna Q y/o SSC en el CSV.',
                ssc_units=ssc_units or 'unknown',
                total_rows=0,
                skipped_rows=0,
                points=[],
                warnings=[],
            )
        if ts_field is None:
            return ObsLoadResult(
                ok=False,
                message='No se detectó columna de fecha/hora (timestamp).',
                ssc_units=ssc_units or 'unknown',
                total_rows=0,
                skipped_rows=0,
                points=[],
                warnings=[],
            )

        if ssc_units == 'unknown':
            warnings.append('Unidades SSC no detectadas; asumiendo mg/L.')
            ssc_units = 'mg/L'

        for row in reader:
            total_rows += 1
            t_text = (row.get(ts_field, '') or '').strip()
            q_text = (row.get(q_field, '') or '').strip()
            ssc_text = (row.get(ssc_field, '') or '').strip()
            try:
                t = parse_datetime_flexible(t_text)
            except Exception:
                skipped += 1
                continue
            q = _try_float(q_text)
            ssc = _try_float(ssc_text)
            if q is None or ssc is None:
                skipped += 1
                continue
            ssc_kgm3 = _ssc_to_kgm3(ssc, ssc_units)
            points.append(ObsPoint(t=t, q_m3s=float(q), ssc_kgm3=float(ssc_kgm3)))

    if not points:
        return ObsLoadResult(
            ok=False,
            message='CSV sin datos válidos (Q/SSC).',
            ssc_units=ssc_units,
            total_rows=total_rows,
            skipped_rows=skipped,
            points=[],
            warnings=warnings,
        )

    sorted_points = sorted(points, key=lambda p: p.t)
    if sorted_points != points:
        warnings.append('Timestamps no monotónicos: se ordenó la serie.')
    points = sorted_points
    return ObsLoadResult(
        ok=True,
        message='OK',
        ssc_units=ssc_units,
        total_rows=total_rows,
        skipped_rows=skipped,
        points=points,
        warnings=warnings,
    )


def compute_syobs_by_event(events: List[EventRecord], obs_points: List[ObsPoint]) -> List[Dict[str, Any]]:
    """Compute observed sediment yield per event, integrating Q * SSC * dt."""
    results: List[Dict[str, Any]] = []
    if not events:
        return results
    if not obs_points:
        for ev in events:
            results.append(_empty_syobs_row(ev, reason='Sin observaciones.'))
        return results

    for ev in events:
        window = [p for p in obs_points if ev.t0 <= p.t <= ev.t1]
        if not window:
            results.append(_empty_syobs_row(ev, reason='Sin datos en la ventana del evento.'))
            continue
        dts = []
        for i in range(len(window) - 1):
            dt = (window[i + 1].t - window[i].t).total_seconds()
            if dt > 0:
                dts.append(dt)
        last_dt = median(dts) if dts else 0.0
        sy_kg = 0.0
        for i, p in enumerate(window):
            if i < len(window) - 1:
                dt = (window[i + 1].t - p.t).total_seconds()
                if dt < 0:
                    dt = 0.0
            else:
                dt = float(last_dt)
            sy_kg += float(p.q_m3s) * float(p.ssc_kgm3) * float(dt)
        qpeak = max(p.q_m3s for p in window)
        sscpeak_kgm3 = max(p.ssc_kgm3 for p in window)
        results.append({
            'event_id': ev.event_id,
            't0': ev.t0.isoformat(),
            't1': ev.t1.isoformat(),
            'n_points': len(window),
            'syobs_kg': sy_kg,
            'syobs_ton': sy_kg / 1000.0,
            'qpeak_m3s': qpeak,
            'sscpeak_kgm3': sscpeak_kgm3,
            'message': 'OK',
        })
    return results


def write_syobs_by_event_csv(path: str, rows: List[Dict[str, Any]]) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    fieldnames = [
        'event_id',
        't0',
        't1',
        'n_points',
        'syobs_kg',
        'syobs_ton',
        'qpeak_m3s',
        'sscpeak_kgm3',
        'message',
    ]
    with open(path, 'w', newline='', encoding='utf-8') as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames)
        writer.writeheader()
        for row in rows:
            writer.writerow({k: row.get(k, '') for k in fieldnames})


def _ssc_to_kgm3(value: float, units: str) -> float:
    # mg/L == g/m3, so kg/m3 = mg/L * 1e-3
    if units.lower().startswith('mg'):
        return float(value) * 1e-3
    if units.lower().startswith('g'):
        return float(value) * 1.0
    return float(value) * 1e-3


def _try_float(text: str) -> Optional[float]:
    if text is None:
        return None
    t = str(text).strip()
    if not t:
        return None
    # Accept comma decimals.
    if t.count(',') == 1 and t.count('.') == 0:
        t = t.replace(',', '.')
    try:
        return float(t)
    except Exception:
        return None


def _norm(name: str) -> str:
    t = (name or '').strip().lower()
    for ch in (' ', '\t', '\r', '\n', '-', '_', '/', '\\', '(', ')', '[', ']'):
        t = t.replace(ch, '')
    return t


def _pick_timestamp_field(fieldnames: List[str], norm: Dict[str, str]) -> Optional[str]:
    for name in fieldnames:
        n = norm.get(name, '')
        if n in ('timestamp', 'datetime', 'date', 'fecha', 'fechahora', 'time'):
            return name
    return fieldnames[0] if fieldnames else None


def _pick_q_field(fieldnames: List[str], norm: Dict[str, str]) -> str:
    candidates = []
    for name in fieldnames:
        n = norm.get(name, '')
        if n in ('q', 'qm3s', 'qm3s1', 'q_m3s', 'caudal', 'flow'):
            return name
        if n.startswith('q') and ('m3' in n or 'm3s' in n):
            candidates.append(name)
    return candidates[0] if candidates else ''


def _pick_ssc_field(fieldnames: List[str], norm: Dict[str, str]) -> Tuple[str, str]:
    best = ''
    units = 'unknown'
    for name in fieldnames:
        n = norm.get(name, '')
        if 'ssc' not in n and 'sed' not in n:
            continue
        best = name
        if 'mgl' in n or 'mg' in n:
            units = 'mg/L'
        elif 'gl' in n or (n.startswith('ssc') and 'g' in n):
            units = 'g/L'
        else:
            units = 'unknown'
        break
    return best, units


def _empty_syobs_row(ev: EventRecord, reason: str) -> Dict[str, Any]:
    return {
        'event_id': ev.event_id,
        't0': ev.t0.isoformat(),
        't1': ev.t1.isoformat(),
        'n_points': 0,
        'syobs_kg': '',
        'syobs_ton': '',
        'qpeak_m3s': '',
        'sscpeak_kgm3': '',
        'message': reason,
    }

