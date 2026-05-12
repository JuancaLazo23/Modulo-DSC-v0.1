# -*- coding: utf-8 -*-
"""
Project binding detection for the Event DSC module (Phase 2).
"""
from dataclasses import dataclass
from typing import Optional
import os

from qgis.core import QgsProject


@dataclass
class ProjectBindingInfo:
    ok: bool = False
    message: str = ''
    qgis_project_file: str = ''
    qswat_project_dir: str = ''
    scenarios_dir: str = ''
    scenario_name: str = ''
    txtinout_dir: str = ''
    tablesout_dir: str = ''
    results_dir: str = ''


def detect_project_binding(iface=None, qswat_main=None) -> ProjectBindingInfo:
    """Detect QSWAT+ project folders and basic inputs."""
    info = ProjectBindingInfo()
    gv = getattr(qswat_main, '_gv', None) if qswat_main is not None else None
    info.qgis_project_file = QgsProject.instance().fileName() or ''

    if gv is not None and getattr(gv, 'projDir', ''):
        info.qswat_project_dir = getattr(gv, 'projDir', '') or ''
        info.scenarios_dir = getattr(gv, 'scenariosDir', '') or ''
        default_dir = getattr(gv, 'defaultDir', '') or ''
        if default_dir:
            info.scenario_name = os.path.basename(os.path.normpath(default_dir))
        else:
            info.scenario_name = 'Default'
        scenario_dir = os.path.join(info.scenarios_dir, info.scenario_name) if info.scenarios_dir else ''
        info.txtinout_dir = getattr(gv, 'txtInOutDir', '') or (
            os.path.join(scenario_dir, 'TxtInOut') if scenario_dir else '')
        info.tablesout_dir = os.path.join(scenario_dir, 'TablesOut') if scenario_dir else ''
        info.results_dir = getattr(gv, 'resultsDir', '') or (
            os.path.join(scenario_dir, 'Results') if scenario_dir else '')
        return _validate_binding(info)

    if not info.qgis_project_file:
        info.message = 'No hay proyecto QGIS guardado/abierto. Guarde/abra un proyecto QSWAT+ primero.'
        return info

    proj_dir = os.path.dirname(info.qgis_project_file)
    base_name = os.path.splitext(os.path.basename(info.qgis_project_file))[0]
    info.qswat_project_dir = os.path.join(proj_dir, base_name)
    info.scenarios_dir = os.path.join(info.qswat_project_dir, 'Scenarios')
    scenario_name = ''
    default_dir = os.path.join(info.scenarios_dir, 'Default')
    if os.path.isdir(default_dir):
        scenario_name = 'Default'
    else:
        scenario_name = _first_subdir(info.scenarios_dir)
    info.scenario_name = scenario_name
    if scenario_name:
        scenario_dir = os.path.join(info.scenarios_dir, scenario_name)
        info.txtinout_dir = os.path.join(scenario_dir, 'TxtInOut')
        info.tablesout_dir = os.path.join(scenario_dir, 'TablesOut')
        info.results_dir = os.path.join(scenario_dir, 'Results')
    return _validate_binding(info)


def _first_subdir(parent_dir: str) -> str:
    if not parent_dir or not os.path.isdir(parent_dir):
        return ''
    for name in sorted(os.listdir(parent_dir)):
        full_path = os.path.join(parent_dir, name)
        if os.path.isdir(full_path):
            return name
    return ''


def _validate_binding(info: ProjectBindingInfo) -> ProjectBindingInfo:
    if not info.qswat_project_dir or not os.path.isdir(info.qswat_project_dir):
        info.message = 'Falta directorio del proyecto: {0}'.format(info.qswat_project_dir)
        return info
    if not info.scenarios_dir or not os.path.isdir(info.scenarios_dir):
        info.message = 'Falta carpeta Scenarios: {0}'.format(info.scenarios_dir)
        return info
    if not info.scenario_name:
        info.message = 'No se encontró escenario en: {0}'.format(info.scenarios_dir)
        return info
    if not info.txtinout_dir or not os.path.isdir(info.txtinout_dir):
        info.message = 'Falta carpeta TxtInOut: {0}'.format(info.txtinout_dir)
        return info
    info.ok = True
    info.message = 'Vinculado'
    return info
