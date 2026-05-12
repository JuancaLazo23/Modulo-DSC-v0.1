# -*- coding: utf-8 -*-
"""
Base cache builder for Event DSC (Phase 3).
Creates slope/flowacc/flowdir/streams/hru_id/mask rasters from connectivity_config.json.
"""
import json
import os
from datetime import datetime

from qgis import processing
from qgis.core import (
    QgsApplication,
    QgsRectangle,
    QgsRasterLayer,
    QgsVectorLayer,
)


class BaseCacheBuilder:
    """Build and manage base cache rasters for connectivity analysis."""

    def __init__(self, config_path, feedback_cb=None, progress_cb=None, log_cb=None):
        self.config_path = config_path
        self.feedback_cb = feedback_cb
        self.progress_cb = progress_cb
        self.log_cb = log_cb

    def build(self, force=False, stream_threshold_cells=1000):
        config = self._load_config()
        config_dir = os.path.dirname(self.config_path)
        base_cache_dir = os.path.join(config_dir, 'BaseCache')
        meta_path = os.path.join(base_cache_dir, 'base_cache_meta.json')

        if not force and self.cache_is_valid(meta_path, config, stream_threshold_cells):
            meta = self.load_meta(meta_path)
            return {'ok': True, 'used_existing': True, 'meta': meta}

        os.makedirs(base_cache_dir, exist_ok=True)
        outputs = self._output_paths(base_cache_dir)
        algorithms_used = {}

        dem_source = self._layer_source(config, 'dem')
        units_source = self._spatial_units_source(config)
        outlet_source = self._layer_source(config, 'outlet')
        dem_info = config.get('dem_info', {})
        crs_authid = self._crs_authid(config)

        self._feedback('Preparing base cache...')
        self._progress(2)

        base_dem_source = dem_source
        translate_alg = self.pick_algorithm(['gdal:translate'])
        if translate_alg:
            self._feedback('Copying DEM...')
            self._progress(5)
            processing.run(translate_alg, {
                'INPUT': dem_source,
                'TARGET_CRS': None,
                'NODATA': None,
                'COPY_SUBDATASETS': False,
                'OPTIONS': '',
                'EXTRA': '',
                'DATA_TYPE': 0,
                'OUTPUT': outputs['base_dem'],
            })
            base_dem_source = outputs['base_dem']
            algorithms_used['base_dem'] = translate_alg
        else:
            outputs['base_dem'] = dem_source
            algorithms_used['base_dem'] = ''

        slope_alg = self.pick_algorithm(['qgis:slope', 'native:slope', 'gdal:slope'])
        if not slope_alg:
            raise RuntimeError('No slope algorithm found (qgis/native/gdal).')
        self._feedback('Computing slope...')
        self._progress(15)
        processing.run(slope_alg, self._slope_params(slope_alg, base_dem_source, outputs['base_slope']))
        algorithms_used['slope'] = slope_alg

        watershed_alg = self.pick_algorithm(['grass7:r.watershed'])
        if not watershed_alg:
            raise RuntimeError('No flow direction/accumulation algorithm found (grass7:r.watershed).')
        self._feedback('Computing flow direction/accumulation...')
        self._progress(40)
        processing.run(watershed_alg, {
            'elevation': base_dem_source,
            'threshold': int(stream_threshold_cells),
            'convergence': 5,
            'memory': 300,
            '-s': True,
            'accumulation': outputs['base_flowacc'],
            'drainage': outputs['base_flowdir'],
            'stream': outputs['base_streams'],
        })
        algorithms_used['flowdir'] = watershed_alg
        algorithms_used['flowacc'] = watershed_alg
        algorithms_used['streams'] = watershed_alg

        self._feedback('Rasterizing spatial units...')
        self._progress(65)
        extent_rect, pixel_x, pixel_y = self._dem_grid(dem_source, dem_info)
        hru_field = self._pick_hru_field(units_source)
        rasterize_alg = self.pick_algorithm(['gdal:rasterize'])
        if not rasterize_alg:
            raise RuntimeError('No rasterize algorithm found (gdal:rasterize).')
        processing.run(rasterize_alg, self._rasterize_params(
            units_source, outputs['base_hru_id'], extent_rect, pixel_x, pixel_y,
            field=hru_field, burn=None, data_type=4))
        algorithms_used['hru_rasterize'] = rasterize_alg

        self._feedback('Building HRU mask...')
        self._progress(80)
        processing.run(rasterize_alg, self._rasterize_params(
            units_source, outputs['base_mask'], extent_rect, pixel_x, pixel_y,
            field=None, burn=1, data_type=0))

        meta_payload = {
            'version': '0.1',
            'phase': 'Phase3_BaseCache',
            'timestamp_utc': datetime.utcnow().isoformat() + 'Z',
            'stream_threshold_cells': int(stream_threshold_cells),
            'inputs': {
                'dem_source': dem_source,
                'hru_source': units_source,
                'outlet_source': outlet_source,
                'crs_authid': crs_authid,
                'pixel_size_x': pixel_x,
                'pixel_size_y': pixel_y,
            },
            'algorithms': {
                'slope': algorithms_used.get('slope', ''),
                'flowdir': algorithms_used.get('flowdir', ''),
                'flowacc': algorithms_used.get('flowacc', ''),
                'streams': algorithms_used.get('streams', ''),
                'hru_rasterize': algorithms_used.get('hru_rasterize', ''),
            },
            'outputs': {
                'base_dem': outputs['base_dem'],
                'base_slope': outputs['base_slope'],
                'base_flowdir': outputs['base_flowdir'],
                'base_flowacc': outputs['base_flowacc'],
                'base_streams': outputs['base_streams'],
                'base_hru_id': outputs['base_hru_id'],
                'base_mask': outputs['base_mask'],
            },
        }
        self.save_meta(meta_path, meta_payload)
        self._progress(100)
        self._feedback('Base cache complete.')
        return {'ok': True, 'used_existing': False, 'meta': meta_payload}

    def cache_is_valid(self, meta_path, current_config, threshold):
        if not meta_path or not os.path.isfile(meta_path):
            return False
        meta = self.load_meta(meta_path)
        if not meta:
            return False
        if int(meta.get('stream_threshold_cells', -1)) != int(threshold):
            return False
        inputs = meta.get('inputs', {})
        if inputs.get('dem_source') != self._layer_source(current_config, 'dem'):
            return False
        if inputs.get('hru_source') != self._spatial_units_source(current_config):
            return False
        if inputs.get('outlet_source') != self._layer_source(current_config, 'outlet'):
            return False
        if inputs.get('crs_authid') != self._crs_authid(current_config):
            return False
        if not self._pixel_match(inputs, current_config):
            return False
        outputs = meta.get('outputs', {})
        required = ['base_slope', 'base_flowdir', 'base_flowacc',
                    'base_streams', 'base_hru_id', 'base_mask']
        for key in required:
            if not os.path.isfile(outputs.get(key, '')):
                return False
        return True

    @staticmethod
    def load_meta(meta_path):
        try:
            with open(meta_path, 'r') as handle:
                return json.load(handle)
        except Exception:
            return {}

    @staticmethod
    def save_meta(meta_path, payload):
        os.makedirs(os.path.dirname(meta_path), exist_ok=True)
        with open(meta_path, 'w') as handle:
            json.dump(payload, handle, indent=2)

    @staticmethod
    def pick_algorithm(candidates):
        registry = QgsApplication.processingRegistry()
        for alg_id in candidates:
            if registry.algorithmById(alg_id) is not None:
                return alg_id
        return None

    @staticmethod
    def _output_paths(base_cache_dir):
        return {
            'base_dem': os.path.join(base_cache_dir, 'base_dem.tif'),
            'base_slope': os.path.join(base_cache_dir, 'base_slope.tif'),
            'base_flowdir': os.path.join(base_cache_dir, 'base_flowdir.tif'),
            'base_flowacc': os.path.join(base_cache_dir, 'base_flowacc.tif'),
            'base_streams': os.path.join(base_cache_dir, 'base_streams.tif'),
            'base_hru_id': os.path.join(base_cache_dir, 'base_hru_id.tif'),
            'base_mask': os.path.join(base_cache_dir, 'base_mask.tif'),
        }

    @staticmethod
    def _slope_params(alg_id, dem_source, output_path):
        if alg_id == 'gdal:slope':
            return {
                'INPUT': dem_source,
                'BAND': 1,
                'SCALE': 1.0,
                'AS_PERCENT': False,
                'COMPUTE_EDGES': True,
                'ZEVENBERGEN': False,
                'OPTIONS': '',
                'EXTRA': '',
                'OUTPUT': output_path,
            }
        return {
            'INPUT': dem_source,
            'OUTPUT': output_path,
        }

    def _dem_grid(self, dem_source, dem_info):
        pixel_x = dem_info.get('pixel_size_x')
        pixel_y = dem_info.get('pixel_size_y')
        extent = dem_info.get('extent', '')
        extent_rect = self._parse_extent(extent)
        if pixel_x is None or pixel_y is None or extent_rect is None:
            raster = QgsRasterLayer(dem_source, 'DEM')
            if raster.isValid():
                pixel_x = raster.rasterUnitsPerPixelX()
                pixel_y = raster.rasterUnitsPerPixelY()
                extent_rect = raster.extent()
        if pixel_x is None or pixel_y is None or extent_rect is None:
            raise RuntimeError('DEM grid info missing or invalid.')
        return extent_rect, abs(float(pixel_x)), abs(float(pixel_y))

    @staticmethod
    def _parse_extent(extent_text):
        if not extent_text:
            return None
        parts = [p.strip() for p in extent_text.split(',')]
        if len(parts) != 4:
            return None
        try:
            x_min = float(parts[0])
            y_min = float(parts[1])
            x_max = float(parts[2])
            y_max = float(parts[3])
        except ValueError:
            return None
        return QgsRectangle(x_min, y_min, x_max, y_max)

    def _pick_hru_field(self, hru_source):
        layer = QgsVectorLayer(hru_source, 'HRUs', 'ogr')
        if not layer.isValid():
            raise RuntimeError('HRU layer is not valid: {0}'.format(hru_source))
        candidate_names = ['HRUS', 'HRUGIS', 'HRU_ID', 'HRU', 'hru_id', 'hru', 'Id', 'ID', 'OBJECTID']
        fields = layer.fields()
        for name in candidate_names:
            if fields.indexFromName(name) >= 0:
                return name
        for field in fields:
            if field.isNumeric():
                return field.name()
        raise RuntimeError('No numeric HRU ID field found for rasterization.')

    @staticmethod
    def _rasterize_params(source, output, extent_rect, pixel_x, pixel_y, field=None, burn=None, data_type=0):
        params = {
            'INPUT': source,
            'FIELD': field,
            'BURN': burn if burn is not None else 0,
            'USE_Z': False,
            'UNITS': 1,
            'WIDTH': float(pixel_x),
            'HEIGHT': float(pixel_y),
            'NODATA': 0,
            'EXTENT': extent_rect,
            'INIT': None,
            'INVERT': False,
            'ALL_TOUCH': False,
            'OPTIONS': '',
            'DATA_TYPE': data_type,
            'EXTRA': '',
            'OUTPUT': output,
        }
        if field:
            params['BURN'] = 0
        return params

    @staticmethod
    def _layer_source(config, key):
        layers = config.get('layers', {})
        layer = layers.get(key, {})
        return layer.get('source', '')

    @classmethod
    def _spatial_units_source(cls, config):
        layers = config.get('layers', {}) or {}
        spatial = layers.get('spatial_units')
        if isinstance(spatial, dict):
            src = spatial.get('source', '')
            if src:
                return src
        for key in ('hru', 'lsu', 'subbasin'):
            src = cls._layer_source(config, key)
            if src:
                return src
        return ''

    @staticmethod
    def _crs_authid(config):
        crs = config.get('crs', {})
        return crs.get('authid', '')

    @staticmethod
    def _pixel_match(meta_inputs, config):
        dem_info = config.get('dem_info', {})
        current_x = dem_info.get('pixel_size_x')
        current_y = dem_info.get('pixel_size_y')
        if current_x is None or current_y is None:
            return True
        meta_x = meta_inputs.get('pixel_size_x')
        meta_y = meta_inputs.get('pixel_size_y')
        if meta_x is None or meta_y is None:
            return False
        return abs(float(meta_x) - float(current_x)) < 1e-6 and abs(float(meta_y) - float(current_y)) < 1e-6

    def _feedback(self, message):
        if self.feedback_cb:
            self.feedback_cb(message)
        self._log(message)

    def _progress(self, value):
        if self.progress_cb:
            self.progress_cb(int(value))

    def _log(self, message):
        if self.log_cb:
            self.log_cb(message)

    def _load_config(self):
        if not os.path.isfile(self.config_path):
            raise RuntimeError('Config not found: {0}'.format(self.config_path))
        with open(self.config_path, 'r') as handle:
            return json.load(handle)
