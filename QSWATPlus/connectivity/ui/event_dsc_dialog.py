# -*- coding: utf-8 -*-
"""
Dialog wrapper for the Event DSC module (Phase 2 - Project Binder).
"""
import json
import os
import shutil
from datetime import datetime

from qgis.PyQt import uic
from qgis.PyQt.QtCore import QUrl, Qt
from qgis.PyQt.QtGui import QDesktopServices
from qgis.PyQt.QtWidgets import QDialog, QMessageBox, QApplication, QFileDialog, QTableWidgetItem
from qgis.core import QgsMapLayerType, QgsProject, QgsRasterLayer, QgsWkbTypes

from ..binding import detect_project_binding
from ..core.base_cache import BaseCacheBuilder
from ..core.event_registry import read_events_csv, validate_event, save_registry_json
from ..core.observations import read_outlet_q_ssc_csv, compute_syobs_by_event, write_syobs_by_event_csv
from ..core.event_summary import event_summary as build_event_summary
from ...QSWATUtils import QSWATUtils


class EventDSCDialog(QDialog):
    """Dialog for the Sediment Connectivity module."""

    def __init__(self, iface=None, parent=None, qswat_main=None):
        super().__init__(parent)
        self.iface = iface
        self.qswat_main = qswat_main
        self._binding_info = None
        self._validation_ok = False
        self._base_cache_meta = None
        self._events_csv_path = ''
        self._events = []
        self._events_validation = []
        self._obs_csv_path = ''
        self._obs_points = []
        self._obs_units = ''
        self._syobs_rows = []
        self._syobs_by_event = {}
        ui_path = os.path.join(os.path.dirname(__file__), 'event_dsc_dialog.ui')
        uic.loadUi(ui_path, self)

        self.helpButton.clicked.connect(self._show_help)
        self.closeButton.clicked.connect(self.close)
        self.bindRefreshButton.clicked.connect(self.refresh_binding)
        self.openProjectFolderButton.clicked.connect(self.open_project_folder)
        self.validateProjectButton.clicked.connect(self.validate_project)
        self.saveConfigButton.clicked.connect(self.save_config)
        self.buildBaseCacheButton.clicked.connect(self.build_base_cache)
        self.loadBaseCacheButton.clicked.connect(self.load_base_cache_layers)
        self.clearBaseCacheButton.clicked.connect(self.clear_base_cache)
        self.openEventsFolderButton.clicked.connect(self.open_events_folder)
        self.openObservationsFolderButton.clicked.connect(self.open_observations_folder)
        self.loadEventsCsvButton.clicked.connect(self.load_events_csv)
        self.validateEventsButton.clicked.connect(self.validate_events)
        self.loadObsCsvButton.clicked.connect(self.load_observations_csv)
        self.computeSyobsButton.clicked.connect(self.compute_syobs)
        self.computeEventSummaryButton.clicked.connect(self.compute_event_summary)
        self.eventsTable.itemSelectionChanged.connect(self._on_event_selection_changed)
        self.tabs.currentChanged.connect(self._on_tab_changed)

        self.refresh_binding()
        self.populate_layer_inputs()
        self._reset_base_cache_ui()
        self._reset_events_ui()
        self._ensure_phase4_dirs()

    def refresh_binding(self):
        info = detect_project_binding(self.iface, self.qswat_main)
        self._binding_info = info
        self._set_line_edit(self.qgisProjectFileLineEdit, info.qgis_project_file)
        self._set_line_edit(self.qswatProjectDirLineEdit, info.qswat_project_dir)
        self._set_line_edit(self.scenariosDirLineEdit, info.scenarios_dir)
        self._set_line_edit(self.scenarioNameLineEdit, info.scenario_name)
        self._set_line_edit(self.txtInOutDirLineEdit, info.txtinout_dir)
        self._set_line_edit(self.tablesOutDirLineEdit, info.tablesout_dir)
        if info.ok:
            self.bindingStatusLabel.setText('Estado: Vinculado')
        else:
            self.bindingStatusLabel.setText('Estado: No vinculado — {0}'.format(info.message))
        QSWATUtils.loginfo('Event DSC binder refresh: {0} - {1}'.format(
            'OK' if info.ok else 'FAIL', info.message))
        self._reset_validation()
        self._reset_base_cache_ui()
        self._reset_events_ui()
        self._ensure_phase4_dirs()

    def open_project_folder(self):
        info = self._binding_info
        if info is None or not info.ok:
            message = info.message if info is not None else 'Proyecto no vinculado.'
            QMessageBox.information(self, 'Conectividad Sedimentaria', message)
            return
        if not os.path.isdir(info.qswat_project_dir):
            QMessageBox.information(self, 'Conectividad Sedimentaria', 'Carpeta del proyecto no encontrada.')
            return
        QDesktopServices.openUrl(QUrl.fromLocalFile(info.qswat_project_dir))

    def populate_layer_inputs(self):
        project_layers = list(QgsProject.instance().mapLayers().values())
        raster_layers = [layer for layer in project_layers
                         if layer.isValid() and layer.type() == QgsMapLayerType.RasterLayer]
        point_layers = [layer for layer in project_layers
                        if layer.isValid()
                        and layer.type() == QgsMapLayerType.VectorLayer
                        and layer.geometryType() == QgsWkbTypes.PointGeometry]
        polygon_layers = [layer for layer in project_layers
                          if layer.isValid()
                          and layer.type() == QgsMapLayerType.VectorLayer
                          and layer.geometryType() == QgsWkbTypes.PolygonGeometry]
        self._populate_combo(self.demLayerCombo, raster_layers, ['dem'])
        self._populate_combo(self.outletLayerCombo, point_layers, ['outlet'])
        self._populate_combo(self.hruLayerCombo, polygon_layers, ['hru'])
        for combo in (self.demLayerCombo, self.outletLayerCombo, self.hruLayerCombo):
            if combo is not None:
                combo.currentIndexChanged.connect(self._reset_validation)

    def validate_project(self):
        info = self._binding_info
        if info is None or not info.ok:
            self._set_validation_status(False, 'Proyecto no vinculado. Ejecute Vincular / Actualizar primero.')
            return

        dem_layer = self._get_selected_layer(self.demLayerCombo)
        outlet_layer = self._get_selected_layer(self.outletLayerCombo)
        hru_layer = self._get_selected_layer(self.hruLayerCombo)

        error = self._validate_layers(dem_layer, outlet_layer, hru_layer)
        if error:
            self._set_validation_status(False, error)
            return

        dem_extent = dem_layer.extent()
        hru_extent = hru_layer.extent()
        if not dem_extent.intersects(hru_extent):
            self._set_validation_status(False, 'La extensión del DEM no intersecta la extensión de HRUs.')
            return

        outlet_point = self._get_outlet_point(outlet_layer)
        if outlet_point is None:
            self._set_validation_status(False, 'La capa de outlet no tiene geometría de punto válida.')
            return
        if not hru_extent.contains(outlet_point):
            self._set_validation_status(False, 'El outlet no cae dentro de la extensión de HRUs.')
            return

        self._set_validation_status(True, 'OK')

    def save_config(self):
        info = self._binding_info
        if info is None or not info.ok:
            QMessageBox.information(self, 'Conectividad Sedimentaria', 'Proyecto no vinculado.')
            return
        if not self._validation_ok:
            QMessageBox.information(self, 'Conectividad Sedimentaria', 'Validación no OK.')
            return

        if not info.scenario_name:
            QMessageBox.information(self, 'Conectividad Sedimentaria', 'Nombre del escenario no detectado.')
            return

        config_dir = os.path.join(info.qswat_project_dir, 'Scenarios',
                                  info.scenario_name, 'Connectivity')
        config_path = os.path.join(config_dir, 'connectivity_config.json')
        try:
            os.makedirs(config_dir, exist_ok=True)
            payload = self._build_config_payload(info)
            with open(config_path, 'w') as handle:
                json.dump(payload, handle, indent=2)
        except Exception:
            QSWATUtils.loginfo('Failed to write connectivity_config.json')
            QMessageBox.information(self, 'Conectividad Sedimentaria', 'No se pudo guardar la configuración.')
            return
        QMessageBox.information(self, 'Conectividad Sedimentaria',
                                'Configuración guardada: {0}'.format(config_path))

    def build_base_cache(self):
        info = self._binding_info
        if info is None or not info.ok:
            QMessageBox.information(self, 'Conectividad Sedimentaria', 'Proyecto no vinculado.')
            return
        if not self._validation_ok:
            QMessageBox.information(self, 'Conectividad Sedimentaria', 'Validación no OK.')
            return
        config_path = self._config_path()
        if not os.path.isfile(config_path):
            QMessageBox.information(self, 'Conectividad Sedimentaria',
                                    'Configuración no encontrada. Guarde la configuración primero.')
            return

        threshold = self.streamThresholdSpin.value()
        builder = BaseCacheBuilder(
            config_path,
            feedback_cb=self._set_cache_status,
            progress_cb=self._set_cache_progress,
            log_cb=QSWATUtils.loginfo,
        )
        result = None
        try:
            QApplication.setOverrideCursor(Qt.WaitCursor)
            self._set_cache_progress(0)
            result = builder.build(force=False, stream_threshold_cells=threshold)
        except Exception as exc:
            message = 'Caché base: ERROR — {0}'.format(str(exc))
            self._set_cache_status(message)
            QSWATUtils.loginfo(message)
        finally:
            QApplication.restoreOverrideCursor()
        if result and result.get('ok'):
            self._base_cache_meta = result.get('meta', {})
            if result.get('used_existing'):
                self._set_cache_status('Caché base: Usando caché existente')
            else:
                self._set_cache_status('Caché base: Construida (OK)')
            self._set_cache_progress(100)

    def load_base_cache_layers(self):
        meta_path = self._base_cache_meta_path()
        if not os.path.isfile(meta_path):
            QMessageBox.information(self, 'Conectividad Sedimentaria', 'Caché base no encontrada.')
            return
        meta = BaseCacheBuilder.load_meta(meta_path)
        outputs = meta.get('outputs', {})
        if not outputs:
            QMessageBox.information(self, 'Conectividad Sedimentaria',
                                    'Metadata de caché base inválida.')
            return
        root = QgsProject.instance().layerTreeRoot()
        group = root.findGroup('Event DSC / BaseCache')
        if group is not None:
            root.removeChildNode(group)
        group = root.addGroup('Event DSC / BaseCache')
        for key, path in outputs.items():
            if not path or not os.path.isfile(path):
                continue
            layer = QgsRasterLayer(path, key)
            if not layer.isValid():
                continue
            QgsProject.instance().addMapLayer(layer, False)
            group.addLayer(layer)
        self._set_cache_status('Caché base: Capas cargadas')

    def clear_base_cache(self):
        base_cache_dir = self._base_cache_dir()
        if not base_cache_dir or not os.path.isdir(base_cache_dir):
            QMessageBox.information(self, 'Conectividad Sedimentaria', 'Carpeta de caché base no encontrada.')
            return
        result = QMessageBox.question(
            self,
            'Conectividad Sedimentaria',
            '¿Eliminar carpeta de caché base y metadata?',
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.No)
        if result != QMessageBox.Yes:
            return
        try:
            shutil.rmtree(base_cache_dir)
        except Exception:
            QMessageBox.information(self, 'Conectividad Sedimentaria', 'No se pudo limpiar el caché base.')
            return
        root = QgsProject.instance().layerTreeRoot()
        group = root.findGroup('Event DSC / BaseCache')
        if group is not None:
            root.removeChildNode(group)
        self._reset_base_cache_ui()

    def _build_config_payload(self, info):
        dem_layer = self._get_selected_layer(self.demLayerCombo)
        outlet_layer = self._get_selected_layer(self.outletLayerCombo)
        hru_layer = self._get_selected_layer(self.hruLayerCombo)
        dem_extent = dem_layer.extent()
        results_dir = getattr(info, 'results_dir', '') or ''
        if results_dir and not os.path.isdir(results_dir):
            results_dir = ''
        dem_info = {
            'pixel_size_x': dem_layer.rasterUnitsPerPixelX(),
            'pixel_size_y': dem_layer.rasterUnitsPerPixelY(),
            'extent': '{0},{1},{2},{3}'.format(
                dem_extent.xMinimum(), dem_extent.yMinimum(),
                dem_extent.xMaximum(), dem_extent.yMaximum())
        }
        return {
            'version': '0.2',
            'phase': 'Phase2_ProjectBinding',
            'timestamp_utc': datetime.utcnow().isoformat() + 'Z',
            'scenario_name': info.scenario_name,
            'paths': {
                'qgis_project_file': info.qgis_project_file,
                'qswat_project_dir': info.qswat_project_dir,
                'scenarios_dir': info.scenarios_dir,
                'txtinout_dir': info.txtinout_dir,
                'tablesout_dir': info.tablesout_dir,
                'tablesout_legacy_dir': info.tablesout_dir,
                'results_dir': results_dir,
                'config_dir': os.path.join(info.qswat_project_dir, 'Scenarios',
                                           info.scenario_name, 'Connectivity'),
            },
            'layers': {
                'dem': self._layer_payload(dem_layer),
                'outlet': self._layer_payload(outlet_layer),
                'spatial_units': self._layer_payload(hru_layer),
                'hru': self._layer_payload(hru_layer),
            },
            'crs': {
                'authid': dem_layer.crs().authid(),
            },
            'dem_info': dem_info,
        }

    @staticmethod
    def _layer_payload(layer):
        return {
            'layer_id': layer.id(),
            'name': layer.name(),
            'source': layer.source(),
        }

    @staticmethod
    def _get_outlet_point(outlet_layer):
        if outlet_layer is None:
            return None
        for feat in outlet_layer.getFeatures():
            geom = feat.geometry()
            if geom is None or geom.isEmpty():
                continue
            point = geom.asPoint()
            if point:
                return point
            multipoint = geom.asMultiPoint()
            if multipoint:
                return multipoint[0]
        return None

    def _validate_layers(self, dem_layer, outlet_layer, hru_layer):
        if dem_layer is None:
            return 'Seleccione una capa DEM.'
        if dem_layer.type() != QgsMapLayerType.RasterLayer:
            return 'El DEM debe ser una capa raster.'
        if outlet_layer is None:
            return 'Seleccione una capa de outlet.'
        if outlet_layer.type() != QgsMapLayerType.VectorLayer:
            return 'El outlet debe ser una capa de puntos.'
        if outlet_layer.geometryType() != QgsWkbTypes.PointGeometry:
            return 'El outlet debe ser una capa de puntos.'
        if outlet_layer.featureCount() < 1:
            return 'La capa de outlet no tiene entidades.'
        if hru_layer is None:
            return 'Seleccione una capa de HRUs.'
        if hru_layer.type() != QgsMapLayerType.VectorLayer:
            return 'Las HRUs deben ser una capa de polígonos.'
        if hru_layer.geometryType() != QgsWkbTypes.PolygonGeometry:
            return 'Las HRUs deben ser una capa de polígonos.'
        if hru_layer.featureCount() < 1:
            return 'La capa de HRUs no tiene entidades.'

        dem_crs = dem_layer.crs().authid()
        outlet_crs = outlet_layer.crs().authid()
        hru_crs = hru_layer.crs().authid()
        if not dem_crs or not outlet_crs or not hru_crs:
            return 'Falta CRS en una o más capas.'
        if not (dem_crs == outlet_crs == hru_crs):
            return 'CRS no coincide: DEM={0}, Outlet={1}, HRUs={2}.'.format(
                dem_crs, outlet_crs, hru_crs)
        return ''

    def _get_selected_layer(self, combo):
        if combo is None:
            return None
        if hasattr(combo, 'currentLayer'):
            return combo.currentLayer()
        layer_id = combo.currentData(Qt.UserRole)
        if not layer_id:
            return None
        return QgsProject.instance().mapLayer(layer_id)

    @staticmethod
    def _populate_combo(combo, layers, preferred_tokens=None):
        if combo is None:
            return
        preferred_tokens = preferred_tokens or []
        combo.blockSignals(True)
        combo.clear()
        combo.addItem('', '')
        preferred_index = -1
        for layer in layers:
            combo.addItem(layer.name(), layer.id())
            if preferred_index < 0:
                name = layer.name().lower()
                if any(token in name for token in preferred_tokens):
                    preferred_index = combo.count() - 1
        if preferred_index > 0:
            combo.setCurrentIndex(preferred_index)
        combo.blockSignals(False)

    def _reset_validation(self):
        self._validation_ok = False
        if hasattr(self, 'saveConfigButton'):
            self.saveConfigButton.setEnabled(False)
        if hasattr(self, 'validationStatusLabel'):
            self.validationStatusLabel.setText('Validación: No ejecutada')

    def _set_validation_status(self, ok, message):
        self._validation_ok = ok
        if hasattr(self, 'saveConfigButton'):
            self.saveConfigButton.setEnabled(ok)
        status_text = 'Validación: OK' if ok else 'Validación: ERROR — {0}'.format(message)
        if hasattr(self, 'validationStatusLabel'):
            self.validationStatusLabel.setText(status_text)
        else:
            self.bindingStatusLabel.setText(status_text)
        QSWATUtils.loginfo('Event DSC validation: {0} - {1}'.format(
            'OK' if ok else 'ERROR', message))

    @staticmethod
    def _set_line_edit(line_edit, value):
        if line_edit is not None:
            line_edit.setText(value or '')

    def _show_help(self):
        QMessageBox.information(self, 'Conectividad Sedimentaria', 'Marcador de Fase 1')

    def _config_path(self):
        info = self._binding_info
        if info is None:
            return ''
        return os.path.join(info.qswat_project_dir, 'Scenarios', info.scenario_name,
                            'Connectivity', 'connectivity_config.json')

    def _base_cache_dir(self):
        config_path = self._config_path()
        if not config_path:
            return ''
        return os.path.join(os.path.dirname(config_path), 'BaseCache')

    def _base_cache_meta_path(self):
        base_cache_dir = self._base_cache_dir()
        if not base_cache_dir:
            return ''
        return os.path.join(base_cache_dir, 'base_cache_meta.json')

    def _set_cache_status(self, message):
        if hasattr(self, 'cacheStatusLabel'):
            self.cacheStatusLabel.setText(message)

    def _set_cache_progress(self, value):
        if hasattr(self, 'baseCacheProgressBar'):
            self.baseCacheProgressBar.setValue(int(value))
            QApplication.processEvents()

    def _reset_base_cache_ui(self):
        self._set_cache_status('Caché base: No construida')
        self._set_cache_progress(0)

    def _reset_events_ui(self):
        self._events_csv_path = ''
        self._events = []
        self._events_validation = []
        self._obs_csv_path = ''
        self._obs_points = []
        self._obs_units = ''
        self._syobs_rows = []
        self._syobs_by_event = {}

        if hasattr(self, 'eventsStatusLabel'):
            self.eventsStatusLabel.setText('Eventos: no cargados')
        if hasattr(self, 'obsStatusLabel'):
            self.obsStatusLabel.setText('Observaciones: no cargadas')
        if hasattr(self, 'selectedEventLabel'):
            self.selectedEventLabel.setText('Evento seleccionado: —')
        if hasattr(self, 'summaryTextBrowser'):
            self.summaryTextBrowser.setPlainText('')
        if hasattr(self, 'eventsTable'):
            self.eventsTable.setRowCount(0)

    def _on_tab_changed(self, index):
        try:
            tab = self.tabs.widget(index)
            if tab is not None and getattr(tab, 'objectName', lambda: '')() == 'tabEvents':
                self._ensure_phase4_dirs()
        except Exception:
            return

    def _on_event_selection_changed(self):
        event_id = self._selected_event_id()
        if hasattr(self, 'selectedEventLabel'):
            if event_id:
                self.selectedEventLabel.setText('Evento seleccionado: {0}'.format(event_id))
            else:
                self.selectedEventLabel.setText('Evento seleccionado: —')
        if hasattr(self, 'summaryTextBrowser'):
            self.summaryTextBrowser.setPlainText('')

    def _connectivity_dir(self):
        info = self._binding_info
        if info is None or not info.ok:
            return ''
        if not info.scenario_name:
            return ''
        return os.path.join(info.qswat_project_dir, 'Scenarios', info.scenario_name, 'Connectivity')

    def _events_dir(self):
        root = self._connectivity_dir()
        return os.path.join(root, 'Events') if root else ''

    def _observations_dir(self):
        root = self._connectivity_dir()
        return os.path.join(root, 'Observations') if root else ''

    def _events_csv_default_path(self):
        events_dir = self._events_dir()
        return os.path.join(events_dir, 'events.csv') if events_dir else ''

    def _obs_csv_default_path(self):
        obs_dir = self._observations_dir()
        return os.path.join(obs_dir, 'outlet_q_ssc.csv') if obs_dir else ''

    def _syobs_csv_path(self):
        obs_dir = self._observations_dir()
        return os.path.join(obs_dir, 'syobs_by_event.csv') if obs_dir else ''

    def _registry_json_path(self):
        root = self._connectivity_dir()
        return os.path.join(root, 'event_registry.json') if root else ''

    def _ensure_phase4_dirs(self):
        connectivity_dir = self._connectivity_dir()
        if not connectivity_dir:
            self._set_line_edit(getattr(self, 'eventsDirLineEdit', None), '')
            self._set_line_edit(getattr(self, 'eventsCsvLineEdit', None), '')
            self._set_line_edit(getattr(self, 'obsCsvLineEdit', None), '')
            return
        events_dir = os.path.join(connectivity_dir, 'Events')
        obs_dir = os.path.join(connectivity_dir, 'Observations')
        try:
            os.makedirs(events_dir, exist_ok=True)
            os.makedirs(obs_dir, exist_ok=True)
        except Exception:
            # Do not crash the dialog if the filesystem is read-only or fails.
            return

        self._set_line_edit(getattr(self, 'eventsDirLineEdit', None), events_dir)
        self._set_line_edit(getattr(self, 'eventsCsvLineEdit', None),
                            self._events_csv_path or self._events_csv_default_path())
        self._set_line_edit(getattr(self, 'obsCsvLineEdit', None),
                            self._obs_csv_path or self._obs_csv_default_path())

    @staticmethod
    def _norm_path(path):
        if not path:
            return ''
        try:
            return os.path.normcase(os.path.abspath(path))
        except Exception:
            return path

    def open_events_folder(self):
        events_dir = self._events_dir()
        if not events_dir:
            QMessageBox.information(self, 'Conectividad Sedimentaria', 'Proyecto no vinculado.')
            return
        if not os.path.isdir(events_dir):
            QMessageBox.information(self, 'Conectividad Sedimentaria', 'Carpeta Events no encontrada.')
            return
        QDesktopServices.openUrl(QUrl.fromLocalFile(events_dir))

    def open_observations_folder(self):
        obs_dir = self._observations_dir()
        if not obs_dir:
            QMessageBox.information(self, 'Conectividad Sedimentaria', 'Proyecto no vinculado.')
            return
        if not os.path.isdir(obs_dir):
            QMessageBox.information(self, 'Conectividad Sedimentaria', 'Carpeta Observations no encontrada.')
            return
        QDesktopServices.openUrl(QUrl.fromLocalFile(obs_dir))

    def load_events_csv(self):
        self._ensure_phase4_dirs()
        start_dir = self._events_dir() or ''
        path, _ = QFileDialog.getOpenFileName(
            self,
            'Seleccionar events.csv',
            start_dir,
            'CSV (*.csv);;Todos (*.*)')
        if not path:
            return

        target_path = self._events_csv_default_path()
        use_path = path
        if target_path and self._norm_path(path) != self._norm_path(target_path):
            answer = QMessageBox.question(
                self,
                'Conectividad Sedimentaria',
                'El archivo seleccionado no está en la ruta canónica.\n\n'
                '¿Desea copiarlo a?\n{0}'.format(target_path),
                QMessageBox.Yes | QMessageBox.No,
                QMessageBox.Yes,
            )
            if answer == QMessageBox.Yes:
                try:
                    os.makedirs(os.path.dirname(target_path), exist_ok=True)
                    shutil.copy2(path, target_path)
                    use_path = target_path
                except Exception:
                    QMessageBox.information(
                        self,
                        'Conectividad Sedimentaria',
                        'No se pudo copiar el archivo al proyecto.')
                    use_path = path

        try:
            events = read_events_csv(use_path)
        except Exception as exc:
            QMessageBox.information(
                self,
                'Conectividad Sedimentaria',
                'No se pudo leer events.csv.\n\nDetalle: {0}'.format(str(exc)))
            return

        self._events = events
        self._events_validation = []
        self._events_csv_path = use_path
        self._set_line_edit(getattr(self, 'eventsCsvLineEdit', None), use_path)

        self._populate_events_table(events)
        if hasattr(self, 'eventsStatusLabel'):
            self.eventsStatusLabel.setText('Eventos: cargados ({0})'.format(len(events)))
        QSWATUtils.loginfo('Event DSC: events.csv cargado ({0})'.format(len(events)))

    def validate_events(self):
        info = self._binding_info
        if info is None or not info.ok:
            QMessageBox.information(self, 'Conectividad Sedimentaria', 'Proyecto no vinculado.')
            return
        if not self._events:
            QMessageBox.information(self, 'Conectividad Sedimentaria', 'Eventos: no cargados.')
            return
        if not self._validation_ok:
            QMessageBox.information(
                self,
                'Conectividad Sedimentaria',
                'Validación del proyecto no OK.\n\n'
                'Vaya a \"Vinculación del proyecto\" y ejecute \"Validar proyecto\".')
            return
        dem_layer = self._get_selected_layer(self.demLayerCombo)
        if dem_layer is None or not isinstance(dem_layer, QgsRasterLayer) or not dem_layer.isValid():
            QMessageBox.information(self, 'Conectividad Sedimentaria', 'Seleccione un DEM válido.')
            return

        connectivity_dir = self._connectivity_dir()
        if not connectivity_dir:
            QMessageBox.information(self, 'Conectividad Sedimentaria', 'No se pudo resolver la carpeta Connectivity.')
            return

        results = []
        try:
            QApplication.setOverrideCursor(Qt.WaitCursor)
            for ev in self._events:
                results.append(validate_event(ev, dem_layer, connectivity_dir))
        except Exception as exc:
            QMessageBox.information(
                self,
                'Conectividad Sedimentaria',
                'Ocurrió un error validando eventos.\n\nDetalle: {0}'.format(str(exc)))
            return
        finally:
            QApplication.restoreOverrideCursor()

        self._events_validation = results
        self._update_events_table_validation(results)

        registry_payload = {
            'version': '0.1',
            'phase': 'Phase4_EventRegistry',
            'timestamp_utc': datetime.utcnow().isoformat() + 'Z',
            'events_csv': self._events_csv_path,
            'connectivity_dir': connectivity_dir,
            'dem': {
                'name': dem_layer.name(),
                'source': dem_layer.source(),
                'crs_authid': dem_layer.crs().authid(),
                'pixel_size_x': dem_layer.rasterUnitsPerPixelX(),
                'pixel_size_y': dem_layer.rasterUnitsPerPixelY(),
            },
            'events': results,
        }
        registry_path = self._registry_json_path()
        try:
            save_registry_json(registry_path, registry_payload)
        except Exception:
            QMessageBox.information(
                self,
                'Conectividad Sedimentaria',
                'No se pudo guardar event_registry.json.')
            return

        ok_count = 0
        error_count = 0
        warn_count = 0
        for res in results:
            if res.get('errors'):
                error_count += 1
            elif res.get('warnings'):
                warn_count += 1
            else:
                ok_count += 1
        if hasattr(self, 'eventsStatusLabel'):
            self.eventsStatusLabel.setText(
                'Eventos: validados (OK={0}, ADVERTENCIA={1}, ERROR={2})'.format(ok_count, warn_count, error_count))
        QSWATUtils.loginfo('Event DSC: eventos validados (OK={0}, WARN={1}, ERROR={2})'.format(
            ok_count, warn_count, error_count))

    def load_observations_csv(self):
        self._ensure_phase4_dirs()
        start_dir = self._observations_dir() or ''
        path, _ = QFileDialog.getOpenFileName(
            self,
            'Seleccionar CSV de Q/SSC (outlet)',
            start_dir,
            'CSV (*.csv);;Todos (*.*)')
        if not path:
            return

        target_path = self._obs_csv_default_path()
        use_path = path
        if target_path and self._norm_path(path) != self._norm_path(target_path):
            answer = QMessageBox.question(
                self,
                'Conectividad Sedimentaria',
                'El archivo seleccionado no está en la ruta canónica.\n\n'
                '¿Desea copiarlo a?\n{0}'.format(target_path),
                QMessageBox.Yes | QMessageBox.No,
                QMessageBox.Yes,
            )
            if answer == QMessageBox.Yes:
                try:
                    os.makedirs(os.path.dirname(target_path), exist_ok=True)
                    shutil.copy2(path, target_path)
                    use_path = target_path
                except Exception:
                    QMessageBox.information(
                        self,
                        'Conectividad Sedimentaria',
                        'No se pudo copiar el archivo al proyecto.')
                    use_path = path

        result = read_outlet_q_ssc_csv(use_path)
        self._obs_csv_path = use_path
        self._set_line_edit(getattr(self, 'obsCsvLineEdit', None), use_path)
        self._obs_points = result.points or []
        self._obs_units = result.ssc_units or ''

        if not result.ok:
            if hasattr(self, 'obsStatusLabel'):
                self.obsStatusLabel.setText('Observaciones: ERROR — {0}'.format(result.message))
            QMessageBox.information(
                self,
                'Conectividad Sedimentaria',
                'No se pudo cargar observaciones.\n\nDetalle: {0}'.format(result.message))
            return

        warn_text = ''
        if result.warnings:
            warn_text = ' | ADVERTENCIA: {0}'.format('; '.join(result.warnings))
        if hasattr(self, 'obsStatusLabel'):
            self.obsStatusLabel.setText(
                'Observaciones: OK (N={0}, omitidas={1}, SSC={2}){3}'.format(
                    len(self._obs_points), result.skipped_rows, result.ssc_units, warn_text))
        QSWATUtils.loginfo('Event DSC: observaciones cargadas (N={0}, omitidas={1})'.format(
            len(self._obs_points), result.skipped_rows))

    def compute_syobs(self):
        if not self._events:
            QMessageBox.information(self, 'Conectividad Sedimentaria', 'Eventos: no cargados.')
            return
        if not self._obs_points:
            QMessageBox.information(self, 'Conectividad Sedimentaria', 'Observaciones: no cargadas.')
            return
        out_path = self._syobs_csv_path()
        if not out_path:
            QMessageBox.information(
                self,
                'Conectividad Sedimentaria',
                'No se pudo resolver la ruta de salida (syobs_by_event.csv).')
            return

        try:
            rows = compute_syobs_by_event(self._events, self._obs_points)
            write_syobs_by_event_csv(out_path, rows)
        except Exception as exc:
            QMessageBox.information(
                self,
                'Conectividad Sedimentaria',
                'No se pudo calcular SY observado.\n\nDetalle: {0}'.format(str(exc)))
            return

        self._syobs_rows = rows
        self._syobs_by_event = {row.get('event_id', ''): row for row in rows if row.get('event_id')}
        QMessageBox.information(
            self,
            'Conectividad Sedimentaria',
            'SY observado guardado: {0}'.format(out_path))
        if hasattr(self, 'obsStatusLabel'):
            self.obsStatusLabel.setText('Observaciones: SY observado calculado (OK)')
        QSWATUtils.loginfo('Event DSC: SY observado calculado ({0} eventos)'.format(len(rows)))

    def compute_event_summary(self):
        if not self._events:
            QMessageBox.information(self, 'Conectividad Sedimentaria', 'Eventos: no cargados.')
            return
        event_id = self._selected_event_id()
        if not event_id:
            QMessageBox.information(self, 'Conectividad Sedimentaria', 'Seleccione un evento en la tabla.')
            return

        event = next((ev for ev in self._events if ev.event_id == event_id), None)
        if event is None:
            QMessageBox.information(self, 'Conectividad Sedimentaria', 'No se encontró el evento seleccionado.')
            return

        info = self._binding_info
        if info is None or not info.ok:
            QMessageBox.information(self, 'Conectividad Sedimentaria', 'Proyecto no vinculado.')
            return
        dem_layer = self._get_selected_layer(self.demLayerCombo)
        if dem_layer is None or not isinstance(dem_layer, QgsRasterLayer) or not dem_layer.isValid():
            QMessageBox.information(self, 'Conectividad Sedimentaria', 'Seleccione un DEM válido.')
            return

        connectivity_dir = self._connectivity_dir()
        if not connectivity_dir:
            QMessageBox.information(self, 'Conectividad Sedimentaria', 'No se pudo resolver la carpeta Connectivity.')
            return

        # Resolve raster paths using the same logic as validation.
        validation = None
        for res in self._events_validation or []:
            if res.get('event_id') == event_id:
                validation = res
                break
        if validation is None:
            try:
                validation = validate_event(event, dem_layer, connectivity_dir)
            except Exception:
                validation = {'paths': {'R_event': '', 'RI_event': ''}, 'warnings': [], 'errors': []}

        paths = validation.get('paths', {}) if isinstance(validation, dict) else {}
        r_path = paths.get('R_event', '') or ''
        ri_path = paths.get('RI_event', '') or ''

        syobs_row = self._syobs_by_event.get(event_id)
        summary = build_event_summary(
            event,
            r_path,
            ri_path,
            obs_points=self._obs_points or None,
            syobs_row=syobs_row,
        )
        text = self._format_event_summary(summary, validation=validation)
        if hasattr(self, 'summaryTextBrowser'):
            self.summaryTextBrowser.setPlainText(text)
        if hasattr(self, 'selectedEventLabel'):
            self.selectedEventLabel.setText('Evento seleccionado: {0}'.format(event_id))
        QSWATUtils.loginfo('Event DSC: resumen calculado para {0}'.format(event_id))

    def _populate_events_table(self, events):
        if not hasattr(self, 'eventsTable'):
            return
        table = self.eventsTable
        table.setSortingEnabled(False)
        table.setRowCount(0)
        for ev in events:
            row = table.rowCount()
            table.insertRow(row)
            dur_h = (ev.t1 - ev.t0).total_seconds() / 3600.0
            values = [
                ev.event_id,
                ev.t0.isoformat(sep=' '),
                ev.t1.isoformat(sep=' '),
                '{0:.2f}'.format(dur_h),
                '',
                '',
                '',
                '',
                '',
            ]
            for col, val in enumerate(values):
                item = QTableWidgetItem(str(val))
                table.setItem(row, col, item)
        table.setSortingEnabled(True)
        if table.rowCount() > 0:
            table.selectRow(0)

    def _update_events_table_validation(self, validations):
        if not hasattr(self, 'eventsTable'):
            return
        table = self.eventsTable
        table.setSortingEnabled(False)
        row_by_event = {}
        for r in range(table.rowCount()):
            item = table.item(r, 0)
            if item:
                row_by_event[item.text()] = r
        for res in validations:
            event_id = res.get('event_id', '')
            row = row_by_event.get(event_id, -1)
            if row < 0:
                continue
            checks = res.get('checks', {}) or {}
            errors = res.get('errors', []) or []
            warnings = res.get('warnings', []) or []

            def _cell(col, text, tooltip=''):
                item = table.item(row, col)
                if item is None:
                    item = QTableWidgetItem('')
                    table.setItem(row, col, item)
                item.setText(text)
                if tooltip:
                    item.setToolTip(tooltip)

            _cell(4, 'OK' if checks.get('R_ok') else 'NO')
            _cell(5, 'OK' if checks.get('RI_ok') else 'NO')
            _cell(6, 'OK' if checks.get('crs_ok') else 'NO')
            _cell(7, 'OK' if checks.get('grid_ok') else 'NO')

            status = 'OK'
            tooltip = ''
            if errors:
                status = 'ERROR'
                tooltip = 'Errores: {0}'.format('; '.join(errors))
            elif warnings:
                status = 'WARN'
                tooltip = 'Advertencias: {0}'.format('; '.join(warnings))
            _cell(8, status, tooltip=tooltip)
        table.setSortingEnabled(True)

    def _selected_event_id(self):
        if not hasattr(self, 'eventsTable'):
            return ''
        table = self.eventsTable
        row = table.currentRow()
        if row < 0:
            return ''
        item = table.item(row, 0)
        return item.text().strip() if item is not None else ''

    @staticmethod
    def _format_event_summary(summary, validation=None):
        if not isinstance(summary, dict):
            return ''
        lines = []
        lines.append('Evento: {0}'.format(summary.get('event_id', '')))
        lines.append('Inicio: {0}'.format(summary.get('t0', '')))
        lines.append('Fin: {0}'.format(summary.get('t1', '')))
        dur = summary.get('duration_h', None)
        if dur is not None:
            try:
                lines.append('Duración (h): {0:.2f}'.format(float(dur)))
            except Exception:
                lines.append('Duración (h): {0}'.format(dur))
        lines.append('')

        if validation and isinstance(validation, dict):
            errors = validation.get('errors', []) or []
            warnings = validation.get('warnings', []) or []
            if errors:
                lines.append('Validación: ERROR')
                for msg in errors:
                    lines.append('- {0}'.format(msg))
                lines.append('')
            elif warnings:
                lines.append('Validación: ADVERTENCIA')
                for msg in warnings:
                    lines.append('- {0}'.format(msg))
                lines.append('')

        rmean = summary.get('Rmean', None)
        rmax = summary.get('Rmax', None)
        imean = summary.get('Imean', None)
        imax = summary.get('Imax', None)
        rasters = summary.get('rasters', {}) if isinstance(summary.get('rasters', {}), dict) else {}
        r_stats = rasters.get('R_event', {}) if isinstance(rasters.get('R_event', {}), dict) else {}
        ri_stats = rasters.get('RI_event', {}) if isinstance(rasters.get('RI_event', {}), dict) else {}

        if r_stats and not r_stats.get('ok'):
            lines.append('Lluvia (R_event.tif): {0}'.format(r_stats.get('message', 'ERROR')))
            lines.append('')
        elif rmean is not None or rmax is not None:
            lines.append('Lluvia (R_event.tif)')
            if rmean is not None:
                lines.append('  Rmean: {0}'.format(rmean))
            if rmax is not None:
                lines.append('  Rmax: {0}'.format(rmax))
            lines.append('')
        if ri_stats and not ri_stats.get('ok'):
            lines.append('Intensidad (RI_event.tif): {0}'.format(ri_stats.get('message', 'ERROR')))
            lines.append('')
        elif imean is not None or imax is not None:
            lines.append('Intensidad (RI_event.tif)')
            if imean is not None:
                lines.append('  Imean: {0}'.format(imean))
            if imax is not None:
                lines.append('  Imax: {0}'.format(imax))
            lines.append('')

        obs = summary.get('obs', {}) if isinstance(summary.get('obs', {}), dict) else {}
        if obs:
            lines.append('Observaciones (outlet)')
            if 'Qpeak_m3s' in obs:
                lines.append('  Qpeak (m3/s): {0}'.format(obs.get('Qpeak_m3s')))
            if 'SSCpeak_kgm3' in obs:
                lines.append('  SSCpeak (kg/m3): {0}'.format(obs.get('SSCpeak_kgm3')))
            if 'SYobs_ton' in obs:
                lines.append('  SYobs (ton): {0}'.format(obs.get('SYobs_ton')))
            if 'SYobs_kg' in obs and 'SYobs_ton' not in obs:
                lines.append('  SYobs (kg): {0}'.format(obs.get('SYobs_kg')))
            if obs.get('message'):
                lines.append('  Nota: {0}'.format(obs.get('message')))
            lines.append('')

        if not lines:
            return ''
        return '\n'.join(lines).strip() + '\n'
