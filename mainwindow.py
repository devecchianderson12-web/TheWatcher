"""The Watcher - ventana principal."""
import os

from qt import (QButtonGroup, QCursor, QEvent, qexec, QGridLayout, QHBoxLayout, QMessageBox, QPushButton, QSize,
               Qt, QTimer, QVBoxLayout, QWidget)

import config
import layout as L
import theme
from camfps_dialog import CameraFpsDialog
from discovery_dialogs import NetScanDialog, OnvifDialog
from layout_editor import LayoutDialog
from security import Security
from settings_dialog import SettingsDialog, gear_icon
from stream_manager import QUALITY_MAIN
from ui import CamerasDialog, PerfBadge, VideoWidget, fill_perf_menu, perf_items
from fpsunlock import Guardian
from update_ui import Updater, UpdateToast

MODES = [
    ("grid", "Cuadrícula", "Todas las cámaras en cuadrícula automática, sin huecos"),
    ("focus", "Destacada", "Una cámara grande y las demás a un costado"),
    ("pano", "Panorámica", "Una cámara grande arriba y las demás en fila debajo"),
    ("custom", "Mi planilla", "Tu propia distribución. Clic: aplicar · otro clic: editarla"),
]

EXIT_STYLE = f"""
QPushButton {{ background: {theme.PANEL}; color: {theme.TEXT}; border: 1px solid {theme.BORDER};
              border-radius: 16px; }}
QPushButton:hover {{ background: {theme.ACCENT}; border-color: {theme.ACCENT_HOVER}; color: white; }}
"""

BAR_STYLE = f"""
#bar {{ background: {theme.PANEL}; border: 1px solid {theme.BORDER}; border-radius: 14px; }}
#bar QPushButton {{ padding: 6px 14px; border-radius: 10px; }}
"""


class MainWindow(QWidget):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("The Watcher")
        self.setMinimumSize(480, 260)
        theme.apply()                             # tema oscuro azul grisáceo, todo redondeado
        self.setStyleSheet(f"MainWindow {{ background: {theme.BG}; }}")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)    # pinta el fondo entre cámaras
        self.cfg = config.load()
        self.widgets, self.zoomed, self._saved_q, self._mini = [], None, None, False
        self._dims, self._unassigned = (0, 0), []
        self._fs = False

        self.security = None                      # grabación continua + alarma de sabotaje
        self.stage = QWidget()
        self.grid = QGridLayout(self.stage)
        self.grid.setContentsMargins(0, 0, 0, 0)
        self.grid.setSpacing(6)
        self._build_toolbar()

        root = QVBoxLayout(self)
        root.setContentsMargins(6, 6, 6, 6)          # las cámaras y la barra «flotan» sobre el fondo
        root.setSpacing(6)
        root.addWidget(self.stage, 1)
        root.addWidget(self.toolbar)
        self._build_exit_button()
        self.perf = PerfBadge(self, float(self.cfg.get("perf_opacity", 0.85)),
                              float(self.cfg.get("perf_interval", 2.0)))
        self.perf.menu_provider = lambda m: fill_perf_menu(m, self)
        self._configure_perf()
        self._update_perf()

        self.security = Security(self)
        self.toolbar.layout().insertWidget(self._status_pos, self.security.status_label)
        self.rebuild()
        if os.environ.get("QT_QPA_PLATFORM") != "offscreen":     # en el autodiagnóstico no se graba
            self.security.start()
        if not self.cfg["cameras"]:
            QTimer.singleShot(300, self.manage_cameras)
        self.cam_toast = UpdateToast(self)        # avisos del guardián de FPS/luz
        self.cam_toast.go.hide()
        self.cam_toast.close_btn.clicked.connect(self.cam_toast.fade)
        self.guardian = Guardian(self)            # vuelve a aplicar FPS y luz si una cámara se restablece
        self.guardian.bridge.fixed.connect(lambda name, what: self._cam_notice(
            f"Ajustes reaplicados · {name}",
            "La cámara había perdido sus ajustes (¿restablecimiento?). Se volvió a poner: " + ", ".join(what) + "."))
        self.guardian.bridge.auth.connect(lambda name: self._cam_notice(
            f"No pude entrar a {name}",
            "La contraseña de control ya no sirve, así que no reviso sus FPS ni su luz. Cargala de nuevo en "
            "«Desbloquear FPS…» (clic derecho sobre la cámara)."))
        self.updater = Updater(self)              # cartel «Hay una actualización» (abajo a la derecha)
        if os.environ.get("QT_QPA_PLATFORM") != "offscreen":     # no en el autodiagnóstico
            self.updater.start()
            self.guardian.start()

    # ---- barra inferior ----
    def _build_toolbar(self):
        self.toolbar = QWidget()
        self.toolbar.setObjectName("bar")
        self.toolbar.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.toolbar.setStyleSheet(BAR_STYLE)
        h = QHBoxLayout(self.toolbar)
        h.setContentsMargins(8, 6, 8, 6)
        h.setSpacing(6)
        group = QButtonGroup(self)
        group.setExclusive(True)
        self.mode_btns = {}
        for mode, label, tip in MODES:
            b = QPushButton(label)
            b.setCheckable(True)
            b.setToolTip(tip)
            b.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            b.clicked.connect(lambda _=False, m=mode: self._on_mode_click(m))
            group.addButton(b)
            h.addWidget(b)
            self.mode_btns[mode] = b
        h.addStretch(1)
        self._status_pos = h.count()              # acá va «● Grabando …»
        for label, tip, fn in (
                ("Buscar ONVIF", "Busca dispositivos ONVIF (como VMS Lite)", lambda: self.discover("onvif")),
                ("Buscar en red", "Escanea la red IPv4 buscando cámaras", lambda: self.discover("net")),
                ("Pantalla completa", "Pantalla completa (F11)", self.toggle_fullscreen),
                ("Cámaras", "Agregar, editar o quitar cámaras", self.manage_cameras)):
            b = QPushButton(label)
            b.setToolTip(tip)
            b.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            b.clicked.connect(lambda _=False, f=fn: f())
            h.addWidget(b)
        gear = QPushButton()                       # todos los ajustes del programa
        gear.setIcon(gear_icon(18))
        gear.setIconSize(QSize(18, 18))
        gear.setToolTip("Ajustes: vista, monitor, controles PTZ, grabación y alarmas")
        gear.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        gear.setCursor(Qt.CursorShape.PointingHandCursor)
        gear.setStyleSheet("padding: 6px 10px;")
        gear.clicked.connect(lambda: self.open_settings())
        h.addWidget(gear)
        self._sync_modes()

    def _build_exit_button(self):
        """Botón discreto arriba a la derecha: solo aparece al acercar el mouse (en pantalla completa)."""
        self.exit_btn = QPushButton("✕  Salir", self)
        self.exit_btn.setToolTip("Salir de pantalla completa (Esc)")
        self.exit_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.exit_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.exit_btn.setStyleSheet(EXIT_STYLE)
        self.exit_btn.setFixedSize(92, 32)
        self.exit_btn.clicked.connect(lambda: self._set_fullscreen(False))
        self.exit_btn.hide()
        # consulta la posición del mouse 10 veces/s, solo mientras hay pantalla completa
        self._edge_timer = QTimer(self)
        self._edge_timer.setInterval(100)
        self._edge_timer.timeout.connect(self._edge_tick)

    def _edge_tick(self):
        p = self.mapFromGlobal(QCursor.pos())
        near = 0 <= p.y() <= 90 and self.width() - 260 <= p.x() <= self.width()
        if near != self.exit_btn.isVisible():
            self.exit_btn.setVisible(near)
            if near:
                self.exit_btn.raise_()

    def _apply_fs(self, on):
        if on == self._fs:
            return
        self._fs = on
        self.toolbar.setVisible(not on)
        self.exit_btn.hide()
        if hasattr(self, "updater"):
            QTimer.singleShot(0, self.updater.reposition)
            QTimer.singleShot(0, self.cam_toast.reposition)
        if on:
            self._edge_timer.start()
        else:
            self._edge_timer.stop()

    def resizeEvent(self, e):
        super().resizeEvent(e)
        if hasattr(self, "perf"):
            self.perf.reposition()
        if hasattr(self, "exit_btn"):
            self.exit_btn.move(self.width() - self.exit_btn.width() - 12, 12)
        if hasattr(self, "updater"):
            self.updater.reposition()
            if self.cam_toast.isVisible():
                self.cam_toast.reposition()
        if getattr(self, "security", None) is not None:
            self.security.reposition()

    def _sync_modes(self):
        mode = self.cfg.get("layout_mode", "grid")
        for m, b in self.mode_btns.items():
            b.setChecked(m == mode)

    def _on_mode_click(self, mode):
        if mode == "custom" and (self.cfg.get("layout_mode") == "custom" or not self.cfg.get("layout")):
            self.customize_layout()           # sin planilla guardada, o 2.º clic: editar
            return
        self.cfg["layout_mode"] = mode
        self.save()
        self.rebuild()
        self._sync_modes()

    # ---- config ----
    def save(self):
        try:
            config.save(self.cfg)
        except OSError:
            pass

    # ---- cuadrícula ----
    def _set_stretch(self, on):
        rows, cols = self._dims
        for i in range(8):
            self.grid.setRowStretch(i, 1 if on and i < rows else 0)
            self.grid.setColumnStretch(i, 1 if on and i < cols else 0)

    def rebuild(self):
        self.zoomed = None
        for w in self.widgets:
            w.shutdown()
            self.grid.removeWidget(w)
            w.hide()                          # no queda dibujada hasta que Qt la borre
            w.deleteLater()
        self.widgets = []
        cams = self.cfg["cameras"]
        mode = self.cfg.get("layout_mode", "grid")
        lay, self._unassigned = None, []
        if mode == "custom" and self.cfg.get("layout"):
            lay = L.normalize(self.cfg["layout"], cams)
            if lay:
                self._unassigned = L.fill_unassigned(lay, cams)
        if lay is None:
            lay = L.preset(mode, cams)
        self._dims = (lay["rows"], lay["cols"])
        self._set_stretch(True)
        by_id = {c["id"]: c for c in cams}
        for cell in lay["cells"]:
            if cell["cam"]:
                w = VideoWidget(by_id[cell["cam"]], self)
                self.grid.addWidget(w, cell["r"], cell["c"], cell["rs"], cell["cs"])
                self.widgets.append(w)
        if self.security is not None:
            self.security.attach()            # alarma y «● REC» en las cámaras nuevas

    def _update_perf(self):
        self.perf.set_active(bool(self.cfg.get("perf_monitor", True)) and not self._mini)

    def _fps_zoom(self):
        """Al maximizar una cámara nunca baja de la fluidez elegida para la cuadrícula."""
        g = self.cfg.get("fps_grid", 12)
        return 0 if g == 0 else max(self.cfg.get("fps_zoom", 25), g)

    def set_fps(self, value):
        """Fluidez máxima mostrada (0 = todos los fotogramas). Más fps = más CPU."""
        self.cfg["fps_grid"] = value
        self.save()
        for w in self.widgets:
            w.worker.fps = self._fps_zoom() if w is self.zoomed else value

    def camera_fps(self, cam, light=False):
        """Desbloquear FPS / luz de la cámara (por su protocolo nativo). Lo elegido lo mantiene self.guardian."""
        qexec(CameraFpsDialog(cam, self, focus_light=light))

    def _cam_notice(self, title, text):
        """Aviso breve abajo a la derecha (reusa el cartel de actualización si no está ocupado)."""
        toast = self.cam_toast
        toast.title.setText(title)
        toast.text.setText(text)
        toast.pop()
        QTimer.singleShot(20_000, toast.fade)

    def set_fps_zoom(self, value):
        self.cfg["fps_zoom"] = value
        self.save()
        if self.zoomed is not None:
            self.zoomed.worker.fps = self._fps_zoom()

    def set_hwaccel(self, on):
        """Decodificar por GPU: se reconectan las cámaras para aplicarlo."""
        self.cfg["hwaccel"] = bool(on)
        self.save()
        self.rebuild()

    def set_ptz_style(self, raw, cam=None):
        """Aspecto de los controles PTZ (perfil, tamaño, opacidad, posición).
        cam=None: para todas las cámaras (se quitan los ajustes propios); si no, solo para esa cámara."""
        if cam is None:
            self.cfg["ptz_style"] = dict(raw)
            for c in self.cfg["cameras"]:
                c.pop("ptz_style", None)
        else:
            cam["ptz_style"] = dict(raw)
        self.save()
        for w in self.widgets:
            if cam is None or w.cam is cam:
                w.apply_ptz_style()

    def save_ptz_profile(self, name, values):
        """Guarda (o reemplaza) un perfil propio de controles con ese nombre."""
        profiles = [p for p in self.cfg.get("ptz_profiles") or [] if p.get("name") != name]
        profiles.append(dict(values, name=name))
        self.cfg["ptz_profiles"] = profiles
        self.save()
        for w in self.widgets:                    # quien lo usa ve los valores nuevos
            w.apply_ptz_style()

    def delete_ptz_profile(self, name):
        self.cfg["ptz_profiles"] = [p for p in self.cfg.get("ptz_profiles") or [] if p.get("name") != name]
        self.save()
        for w in self.widgets:
            w.apply_ptz_style()

    def toggle_show_fps(self):
        self.cfg["show_fps"] = not self.cfg.get("show_fps", False)
        self.save()
        for w in self.widgets:
            w.update()

    def set_perf_opacity(self, value):
        value = max(0.1, min(1.0, round(float(value), 2)))
        self.cfg["perf_opacity"] = value
        self.save()
        self.perf.set_opacity(value)

    def step_perf_opacity(self, delta):
        self.set_perf_opacity(float(self.cfg.get("perf_opacity", 0.85)) + delta)

    def set_perf_interval(self, seconds):
        self.cfg["perf_interval"] = seconds
        self.save()
        self.perf.set_interval(seconds)

    def _configure_perf(self):
        self.perf.configure(perf_items(self.cfg), self.cfg.get("perf_net_unit", "auto_B"),
                            self.cfg.get("perf_net_dir", "both"))

    def set_perf_item(self, key, on):
        """Muestra u oculta CPU / RAM / GPU / red en el monitor (siempre queda al menos uno)."""
        items = perf_items(self.cfg)
        if on and key not in items:
            items.append(key)
        elif not on and key in items and len(items) > 1:
            items.remove(key)
        self.cfg["perf_items"] = perf_items({"perf_items": items})
        self.save()
        self._configure_perf()

    def set_perf_net(self, unit=None, direction=None):
        """Unidad (bytes/bits, auto o fija) y dirección (bajada/subida) del tráfico de red."""
        if unit:
            self.cfg["perf_net_unit"] = unit
        if direction:
            self.cfg["perf_net_dir"] = direction
        items = perf_items(self.cfg)
        if "net" not in items:                    # elegir una unidad implica querer ver la red
            items.append("net")
            self.cfg["perf_items"] = perf_items({"perf_items": items})
        self.save()
        self._configure_perf()

    def toggle_perf(self):
        self.cfg["perf_monitor"] = not self.cfg.get("perf_monitor", True)
        self.save()
        self._update_perf()

    def set_fit_mode(self, mode):
        """Estirar / llenar / original: se aplica a todas las cámaras al instante."""
        self.cfg["fit_mode"] = mode
        self.save()
        for w in self.widgets:
            w.worker.fit_mode = mode
            w.update()

    def make_primary(self, cam):
        cams = self.cfg["cameras"]
        if cam in cams:
            cams.remove(cam)
            cams.insert(0, cam)
            self.save()
            self.rebuild()

    def swap_cameras(self, id_a, id_b):
        """Intercambia dos cámaras de lugar moviendo sus widgets: los streams no se tocan."""
        if id_a == id_b or self.zoomed is not None:
            return
        wa = next((w for w in self.widgets if w.cam["id"] == id_a), None)
        wb = next((w for w in self.widgets if w.cam["id"] == id_b), None)
        if not (wa and wb):
            return
        pa = self.grid.getItemPosition(self.grid.indexOf(wa))   # (fila, col, filas, cols)
        pb = self.grid.getItemPosition(self.grid.indexOf(wb))
        self.grid.removeWidget(wa)
        self.grid.removeWidget(wb)
        self.grid.addWidget(wa, *pb)
        self.grid.addWidget(wb, *pa)
        cams = self.cfg["cameras"]
        lay = None
        if self.cfg.get("layout_mode") == "custom" and self.cfg.get("layout"):
            lay = L.normalize(self.cfg["layout"], cams)
        if lay:                                  # planilla propia: se intercambian las celdas
            L.fill_unassigned(lay, cams)
            if L.swap_cams(lay, id_a, id_b):
                self.cfg["layout"] = lay
        else:                                    # vistas automáticas: el orden de la lista manda
            ia = next(i for i, c in enumerate(cams) if c["id"] == id_a)
            ib = next(i for i, c in enumerate(cams) if c["id"] == id_b)
            cams[ia], cams[ib] = cams[ib], cams[ia]
        self.save()

    def customize_layout(self):
        cams = self.cfg["cameras"]
        if not cams:
            QMessageBox.information(self, "The Watcher", "Primero agrega al menos una cámara.")
            return
        lay = L.normalize(self.cfg["layout"], cams) if self.cfg.get("layout") else None
        lay = lay or L.default_editor_layout(cams)
        L.fill_unassigned(lay, cams)
        dlg = LayoutDialog(cams, lay, self)
        if qexec(dlg):
            if dlg.auto:
                self.cfg["layout_mode"] = "grid"
            else:
                self.cfg["layout"] = dlg.result_layout()
                self.cfg["layout_mode"] = "custom"
            self.save()
            self.rebuild()
        self._sync_modes()

    # ---- cámaras ----
    def _cameras_changed(self):
        self.save()
        self.rebuild()
        if self.security is not None:
            self.security.apply()             # grabadores para cámaras nuevas / borradas
        if self._unassigned:              # hay más cámaras que celdas libres (planilla propia)
            QMessageBox.information(self, "The Watcher",
                                    "Hay cámaras sin celda. Amplía o reorganiza tu planilla.")
            self.customize_layout()

    def manage_cameras(self):
        dlg = CamerasDialog(self.cfg["cameras"], self)
        if qexec(dlg):
            self.cfg["cameras"] = dlg.result_cams()
            self._cameras_changed()

    def discover(self, kind):
        existing = {c.get("ip") for c in self.cfg["cameras"]}
        dlg = OnvifDialog(existing, self) if kind == "onvif" else NetScanDialog(existing, self)
        if qexec(dlg) and dlg.cams:
            self.cfg["cameras"] = self.cfg["cameras"] + dlg.cams
            self._cameras_changed()

    # ---- ventana ----
    def _set_fullscreen(self, on):
        self.showFullScreen() if on else self.showNormal()
        self._apply_fs(on)

    def toggle_fullscreen(self):
        self._set_fullscreen(not self._fs)

    def toggle_zoom(self, w):
        """Doble clic: maximiza una cámara y pausa las demás (0 % CPU en ellas)."""
        auto = self.cfg["auto_quality_on_zoom"]
        if self.zoomed is None:
            if len(self.widgets) < 2:
                return
            self.zoomed, self._saved_q = w, w.worker.quality
            self._set_stretch(False)
            for o in self.widgets:
                o.setVisible(o is w)
            w.worker.fps = self._fps_zoom()
            if auto:
                w.set_quality(QUALITY_MAIN, save=False)
        else:
            z, self.zoomed = self.zoomed, None
            z.worker.fps = self.cfg["fps_grid"]
            if auto and self._saved_q:
                z.set_quality(self._saved_q, save=False)
            self._set_stretch(True)
            for o in self.widgets:
                o.setVisible(True)
        self._apply_pause()

    def _apply_pause(self):
        for w in self.widgets:
            other = self.zoomed is not None and w is not self.zoomed
            w.worker.set_paused(self._mini or other, light=other and not self._mini)

    def changeEvent(self, e):
        if e.type() == QEvent.Type.WindowStateChange:
            if self.isMinimized() != self._mini:
                self._mini = self.isMinimized()   # minimizada = todo en pausa
                self._apply_pause()
                self._update_perf()
            self._apply_fs(self.isFullScreen())   # por si salen con Win+flechas u otro medio
        super().changeEvent(e)

    def keyPressEvent(self, e):
        if e.key() == Qt.Key.Key_F11:
            self.toggle_fullscreen()
        elif e.key() == Qt.Key.Key_Escape:
            if self.zoomed:
                self.toggle_zoom(self.zoomed)
            elif self._fs:
                self._set_fullscreen(False)

    def open_settings(self, section="vista"):
        qexec(SettingsDialog(self, section))

    def closeEvent(self, e):
        if hasattr(self, "updater"):
            self.updater.shutdown()
        if self.security is not None:
            self.security.shutdown()          # cierra bien los archivos que se estaban grabando
        for w in self.widgets:
            w.shutdown()
        super().closeEvent(e)
