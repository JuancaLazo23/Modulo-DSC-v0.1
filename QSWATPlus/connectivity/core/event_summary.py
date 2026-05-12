# -*- coding: utf-8 -*-
"""
Quick event summary helpers (Phase 4).

Computes lightweight raster stats (mean/max) for event rasters and extracts
basic peaks from observed outlet time series for the selected event.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
import os
from typing import Any, Dict, List, Optional

from qgis.core import QgsRasterBandStats, QgsRasterLayer

from .event_registry import EventRecord
from .observations import ObsPoint


def raster_stats(path: str) -> Dict[str, Any]:
    """Return lightweight stats for a GeoTIFF (band 1)."""
    if not path or not os.path.isfile(path):
        return {'ok': False, 'message': 'Raster no encontrado.', 'path': path}
    layer = QgsRasterLayer(path, os.path.basename(path))
    if not layer.isValid():
        return {'ok': False, 'message': 'Raster inválido.', 'path': path}
    provider = layer.dataProvider()
    stats = provider.bandStatistics(1, QgsRasterBandStats.All, layer.extent(), 0)
    return {
        'ok': True,
        'path': path,
        'mean': getattr(stats, 'mean', None),
        'max': getattr(stats, 'maximumValue', None),
        'p95': None,
        'nodata_count': getattr(stats, 'noDataCount', None),
    }


def event_summary(event: EventRecord,
                  r_path: str,
                  ri_path: str,
                  obs_points: Optional[List[ObsPoint]] = None,
                  syobs_row: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    summary: Dict[str, Any] = {
        'event_id': event.event_id,
        't0': event.t0.isoformat(),
        't1': event.t1.isoformat(),
        'duration_h': (event.t1 - event.t0).total_seconds() / 3600.0,
        'rasters': {},
        'obs': {},
    }
    r_stats = raster_stats(r_path)
    ri_stats = raster_stats(ri_path)
    summary['rasters']['R_event'] = r_stats
    summary['rasters']['RI_event'] = ri_stats
    if r_stats.get('ok'):
        summary['Rmean'] = r_stats.get('mean')
        summary['Rmax'] = r_stats.get('max')
    if ri_stats.get('ok'):
        summary['Imean'] = ri_stats.get('mean')
        summary['Imax'] = ri_stats.get('max')

    if obs_points:
        window = [p for p in obs_points if event.t0 <= p.t <= event.t1]
        if window:
            summary['obs']['Qpeak_m3s'] = max(p.q_m3s for p in window)
            summary['obs']['SSCpeak_kgm3'] = max(p.ssc_kgm3 for p in window)
            summary['obs']['n_points'] = len(window)
        else:
            summary['obs']['message'] = 'Sin datos en ventana del evento.'
    if syobs_row:
        # pass-through of computed values
        summary['obs']['SYobs_kg'] = syobs_row.get('syobs_kg')
        summary['obs']['SYobs_ton'] = syobs_row.get('syobs_ton')
    return summary

