# -*- coding: utf-8 -*-
"""
Snippet minimo para probar un boton de conectividad sedimentaria desde QSWATPlus IGP.

Adaptar dentro de initGui(), toolbar o el punto donde QSWATPlus IGP registra acciones.
No ejecuta el runner cientifico: solo intenta importar y abrir EventDSCDialog.
"""
import os
import sys
import traceback

from qgis.PyQt.QtGui import QIcon
from qgis.PyQt.QtWidgets import QAction, QMessageBox


AVANCE_MINIMO_DIR = r"C:\IGP\versiones_laptop\ref_princip_laptop\avance_minimo_connectivity_igp"
#referencia de la ubicación de los archivos del avance v1 de ser necesario

def registrar_boton_conectividad(plugin):
    """plugin debe tener al menos plugin._iface y, si existe, plugin._gv."""
    if AVANCE_MINIMO_DIR not in sys.path:
        sys.path.insert(0, AVANCE_MINIMO_DIR)

    plugin._event_dsc_dialog = None
    plugin._event_dsc_action = QAction(
        QIcon(":/plugins/QSWATPlus/QSWAT-Icon/swatplus97.png"),
        "Probar conectividad sedimentaria",
        plugin._iface.mainWindow(),
    )
    plugin._event_dsc_action.triggered.connect(lambda: abrir_dialogo_conectividad(plugin))
    plugin._iface.addToolBarIcon(plugin._event_dsc_action)
    plugin._iface.addPluginToMenu("&QSWAT+", plugin._event_dsc_action)


def abrir_dialogo_conectividad(plugin):
    try:
        from QSWATPlus.connectivity.ui.event_dsc_dialog import EventDSCDialog

        if plugin._event_dsc_dialog is None:
            plugin._event_dsc_dialog = EventDSCDialog(
                plugin._iface,
                plugin._iface.mainWindow(),
                plugin,
            )
        plugin._event_dsc_dialog.exec_()
    except Exception:
        QMessageBox.critical(
            plugin._iface.mainWindow(),
            "Conectividad sedimentaria",
            "No se pudo importar o abrir EventDSCDialog:\n\n{0}".format(traceback.format_exc()),
        )


# Para unload(), si se usa este snippet:
# plugin._iface.removePluginMenu("&QSWAT+", plugin._event_dsc_action)
# plugin._iface.removeToolBarIcon(plugin._event_dsc_action)
