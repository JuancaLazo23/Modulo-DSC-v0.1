# -*- coding: utf-8 -*-
"""
Event Registry (Phase 4) for the Event DSC module.

This module is intentionally lightweight: it reads events.csv, parses datetimes in a
flexible way, validates per-event rasters against the DEM grid, and persists an
event_registry.json summary.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
import csv
import json
import os
from typing import Any, Dict, List, Optional, Tuple

from qgis.core import QgsRasterLayer


@dataclass
class EventRecord:
    event_id: str
    t0: datetime
    t1: datetime
    r_path: str = ''
    ri_path: str = ''
    raw: Optional[Dict[str, Any]] = None


def parse_datetime_flexible(value: str) -> datetime:
    """Parse datetimes from common formats used in event forcing CSVs.

    Supported examples:
      - 2026-01-31T06:00:00Z
      - 2026-01-31T06:00:00-05:00
      - 2026-01-31 06:00
      - 2026/01/31 06:00:00

    If timezone is absent, result is naive and left as-is (no conversion).
    """
    text = (value or '').strip()
    if not text:
        raise ValueError('Fecha/hora vacía')
    # Normalise common variants.
    text = text.replace('\\', '/')
    if text.endswith('Z'):
        text = text[:-1] + '+00:00'
    # Try Python ISO first.
    try:
        return datetime.fromisoformat(text)
    except Exception:
        pass
    candidates = [
        '%Y-%m-%d %H:%M:%S',
        '%Y-%m-%d %H:%M',
        '%Y/%m/%d %H:%M:%S',
        '%Y/%m/%d %H:%M',
        '%Y-%m-%dT%H:%M:%S',
        '%Y-%m-%dT%H:%M',
        '%Y/%m/%dT%H:%M:%S',
        '%Y/%m/%dT%H:%M',
    ]
    for fmt in candidates:
        try:
            return datetime.strptime(text, fmt)
        except Exception:
            continue
    raise ValueError('Formato de fecha/hora no soportado: {0}'.format(value))


def read_events_csv(path: str) -> List[EventRecord]:
    """Read events CSV and return EventRecord list.

    Minimal required columns:
      - event_id
      - t0
      - t1

    Optional columns:
      - R_event (path to raster)
      - RI_event (path to raster)
    """
    if not path or not os.path.isfile(path):
        raise FileNotFoundError('events.csv no encontrado: {0}'.format(path))
    records: List[EventRecord] = []
    with open(path, 'r', newline='', encoding='utf-8-sig') as handle:
        sample = handle.read(2048)
        handle.seek(0)
        dialect = None
        try:
            dialect = csv.Sniffer().sniff(sample, delimiters=',;\t')
        except Exception:
            dialect = None
        reader = csv.DictReader(handle, dialect=dialect) if dialect is not None else csv.DictReader(handle)
        if reader.fieldnames is None:
            return records
        fieldnames = [name for name in reader.fieldnames if name]
        norm = {name: _norm(name) for name in fieldnames}
        event_field = _pick_field(fieldnames, norm, ('event_id', 'eventid', 'evento', 'idevento', 'id'))
        t0_field = _pick_field(fieldnames, norm, ('t0', 'inicio', 'start', 'tstart', 'starttime', 't_inicio'))
        t1_field = _pick_field(fieldnames, norm, ('t1', 'fin', 'end', 'tend', 'endtime', 't_fin'))
        r_field = _pick_field(fieldnames, norm, ('r_event', 'revent', 'rasterr', 'rasterrain', 'rain_event'))
        ri_field = _pick_field(fieldnames, norm, ('ri_event', 'rievent', 'rasterri', 'intensity_event', 'ri'))

        if not event_field or not t0_field or not t1_field:
            raise ValueError('events.csv debe incluir columnas: event_id, t0, t1')
        for row in reader:
            event_id = (row.get(event_field, '') or '').strip()
            if not event_id:
                continue
            t0_text = row.get(t0_field, '') or ''
            t1_text = row.get(t1_field, '') or ''
            t0 = parse_datetime_flexible(t0_text)
            t1 = parse_datetime_flexible(t1_text)
            r_path = (row.get(r_field, '') or '').strip() if r_field else ''
            ri_path = (row.get(ri_field, '') or '').strip() if ri_field else ''
            records.append(EventRecord(
                event_id=event_id,
                t0=t0,
                t1=t1,
                r_path=r_path,
                ri_path=ri_path,
                raw=dict(row),
            ))
    return records


def validate_event(event: EventRecord, dem_layer: QgsRasterLayer,
                   connectivity_dir: str, tolerance: float = 1e-6) -> Dict[str, Any]:
    """Validate a single event forcing entry against DEM grid properties."""
    result: Dict[str, Any] = {
        'event_id': event.event_id,
        't0': event.t0.isoformat(),
        't1': event.t1.isoformat(),
        'duration_hours': _duration_hours(event.t0, event.t1),
        'warnings': [],
        'errors': [],
        'paths': {},
        'checks': {
            'R_ok': False,
            'RI_ok': False,
            'crs_ok': False,
            'grid_ok': False,
        },
    }
    if dem_layer is None or not dem_layer.isValid():
        result['errors'].append('DEM inválido.')
        return result

    if event.t1 <= event.t0:
        result['errors'].append('Ventana de tiempo inválida: t1 <= t0.')

    dur_h = result['duration_hours']
    if dur_h <= 0:
        pass
    elif dur_h < 4 or dur_h > 8:
        result['warnings'].append('Duración fuera del rango recomendado (4–8 h).')

    events_dir = os.path.join(connectivity_dir, 'Events')
    default_r = os.path.join(events_dir, event.event_id, 'R_event.tif')
    default_ri = os.path.join(events_dir, event.event_id, 'RI_event.tif')
    r_value = event.r_path or default_r
    ri_value = event.ri_path or default_ri
    r_path = _resolve_path(r_value, connectivity_dir, events_dir, event_id=event.event_id)
    ri_path = _resolve_path(ri_value, connectivity_dir, events_dir, event_id=event.event_id)
    result['paths']['R_event'] = r_path
    result['paths']['RI_event'] = ri_path

    r_layer = _try_raster_layer(r_path, 'R_event')
    ri_layer = _try_raster_layer(ri_path, 'RI_event')
    result['checks']['R_ok'] = r_layer is not None
    result['checks']['RI_ok'] = ri_layer is not None
    if r_layer is None:
        result['errors'].append('Raster R_event faltante o inválido.')
    if ri_layer is None:
        result['errors'].append('Raster RI_event faltante o inválido.')

    if r_layer is None and ri_layer is None:
        return result

    ref_layer = r_layer if r_layer is not None else ri_layer
    assert ref_layer is not None
    crs_ok = ref_layer.crs().authid() == dem_layer.crs().authid()
    result['checks']['crs_ok'] = crs_ok
    if not crs_ok:
        result['errors'].append('CRS no coincide con el DEM.')

    grid_ok = _grid_matches(ref_layer, dem_layer, tolerance=tolerance)
    if r_layer is not None:
        grid_ok = grid_ok and _grid_matches(r_layer, dem_layer, tolerance=tolerance)
    if ri_layer is not None:
        grid_ok = grid_ok and _grid_matches(ri_layer, dem_layer, tolerance=tolerance)
    result['checks']['grid_ok'] = bool(grid_ok)
    if not grid_ok:
        result['errors'].append('Tamaño de píxel / extensión no alineados al DEM.')

    # Extent intersection (allow clipping).
    if r_layer is not None and not r_layer.extent().intersects(dem_layer.extent()):
        result['errors'].append('La extensión de R_event no intersecta la extensión del DEM.')
    if ri_layer is not None and not ri_layer.extent().intersects(dem_layer.extent()):
        result['errors'].append('La extensión de RI_event no intersecta la extensión del DEM.')

    return result


def save_registry_json(path: str, payload: Dict[str, Any]) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, 'w', encoding='utf-8') as handle:
        json.dump(payload, handle, indent=2, ensure_ascii=False)


def _duration_hours(t0: datetime, t1: datetime) -> float:
    return (t1 - t0).total_seconds() / 3600.0


def _resolve_path(value: str, connectivity_dir: str, events_dir: str, event_id: str = '') -> str:
    text = (value or '').strip()
    if not text:
        return ''
    if os.path.isabs(text):
        return text
    # Try relative to Connectivity/ then to Connectivity/Events.
    cand1 = os.path.normpath(os.path.join(connectivity_dir, text))
    if os.path.exists(cand1):
        return cand1
    cand2 = os.path.normpath(os.path.join(events_dir, text))
    if os.path.exists(cand2):
        return cand2
    # If only filename was provided, try Events/<event_id>/<filename>.
    if event_id and os.path.sep not in text and '/' not in text and '\\' not in text:
        return os.path.normpath(os.path.join(events_dir, event_id, text))
    return cand2


def _try_raster_layer(path: str, name: str) -> Optional[QgsRasterLayer]:
    if not path or not os.path.isfile(path):
        return None
    layer = QgsRasterLayer(path, name)
    return layer if layer.isValid() else None


def _grid_matches(a: QgsRasterLayer, b: QgsRasterLayer, tolerance: float) -> bool:
    try:
        ax = float(a.rasterUnitsPerPixelX())
        ay = abs(float(a.rasterUnitsPerPixelY()))
        bx = float(b.rasterUnitsPerPixelX())
        by = abs(float(b.rasterUnitsPerPixelY()))
    except Exception:
        return False
    if abs(ax - bx) > tolerance or abs(ay - by) > tolerance:
        return False
    # Extent alignment is tricky; we check that origins match within tolerance.
    ae = a.extent()
    be = b.extent()
    return abs(ae.xMinimum() - be.xMinimum()) <= max(tolerance, bx) and abs(ae.yMaximum() - be.yMaximum()) <= max(tolerance, by)


def _norm(name: str) -> str:
    text = (name or '').strip().lower()
    for ch in (' ', '\t', '\r', '\n', '-', '_', '/', '\\', '(', ')', '[', ']'):
        text = text.replace(ch, '')
    return text


def _pick_field(fieldnames: List[str], norm: Dict[str, str], tokens: Tuple[str, ...]) -> str:
    token_set = set(tokens)
    for name in fieldnames:
        n = norm.get(name, '')
        if n in token_set:
            return name
    # Partial match fallback
    for name in fieldnames:
        n = norm.get(name, '')
        if any(tok in n for tok in token_set if len(tok) > 2):
            return name
    return ''
