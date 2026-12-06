"""Ajustes (engranaje de la barra de abajo): todo lo configurable del programa en un solo lugar.
Lo que también está en el clic derecho de una cámara se sigue pudiendo cambiar desde ahí."""
import math

from qt import (QCheckBox, QComboBox, QDialog, QFormLayout, QHBoxLayout, QIcon, qexec, QImage, QLabel, QLineEdit,
                QListWidget, QListWidgetItem, QPainter, QPainterPath, QPixmap, QPointF, QPushButton, QRect, QRectF, QScrollArea,
                QSize, QSlider, QStackedWidget, Qt, QVBoxLayout, QWidget)

import theme
from ptz_ui import POSITIONS, PROFILES, USER, PtzBubble, ptz_style, user_profiles
from rec_dialog import RecordingSettings
from ui import FIT_OPTIONS, FPS_OPTIONS, NET_DIRS, NET_UNITS, PERF_INTERVALS, PERF_ITEMS, VideoWidget, perf_items

SECTIONS = (("vista", "Vista"), ("monitor", "Monitor de rendimiento"), ("controles", "Controles PTZ"),
            ("grabacion", "Grabación"), ("alarmas", "Alarmas"), ("actualizaciones", "Actualizaciones"))
KINDS = {"win-setup": "Windows (instalador)", "win-portable": "Windows (portable)", "deb": "Linux (.deb)",
         "tar": "Linux (.tar.gz)"}
ZOOM_FPS = ((15, "15 fps"), (20, "20 fps"), (25, "25 fps (recomendado)"), (30, "30 fps"),
            (0, "Todos los fotogramas"))

STYLE = f"""
QListWidget#nav {{ background: {theme.PANEL}; border: 1px solid {theme.BORDER}; border-radius: 12px;
                   padding: 6px; outline: none; }}
QListWidget#nav::item {{ padding: 0 12px; border-radius: 9px; color: {theme.TEXT}; }}
QListWidget#nav::item:hover {{ background: {theme.HOVER}; }}
QListWidget#nav::item:selected {{ background: {theme.ACCENT_SOFT}; color: white; }}
QLabel#title {{ font-size: 15px; font-weight: bold; color: {theme.TEXT}; }}
QLabel#muted {{ color: {theme.MUTED}; }}
QScrollArea#page {{ background: transparent; border: none; }}
QScrollArea#page > QWidget > QWidget {{ background: transparent; }}
"""


def gear_icon(size=18, color=None):
    """Engranaje dibujado (sin archivos): 8 dientes y un agujero, del color del texto."""
    dpr = 3
    pm = QPixmap(size * dpr, size * dpr)
    pm.setDevicePixelRatio(dpr)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    c = size / 2
    r_out, r_in, teeth = size * 0.47, size * 0.36, 8
    path = QPainterPath()
    for i in range(teeth * 4):
        a = (i / (teeth * 4)) * 2 * math.pi - math.pi / 2
        r = r_out if i % 4 in (1, 2) else r_in
        pt = QPointF(c + r * math.cos(a), c + r * math.sin(a))
        if i == 0:
            path.moveTo(pt)
        else:
            path.lineTo(pt)
    path.closeSubpath()
    hole = QPainterPath()
    hole.addEllipse(QPointF(c, c), size * 0.15, size * 0.15)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(theme.qc(color or theme.TEXT))
    p.drawPath(path.subtracted(hole))
    p.end()
    return QIcon(pm)


def _combo(options, current, on_change):
    cb = QComboBox()
    for value, label in options:
        cb.addItem(label, value)
    i = cb.findData(current)
    cb.setCurrentIndex(i if i >= 0 else 0)
    cb.currentIndexChanged.connect(lambda _i: on_change(cb.currentData()))
    return cb


class _Slider(QHBoxLayout):
    """Deslizador con su valor escrito al lado."""

    def __init__(self, lo, hi, value, on_change, suffix=""):
        super().__init__()
        self.suffix, self.on_change = suffix, on_change
        self.slider = QSlider(Qt.Orientation.Horizontal)
        self.slider.setRange(lo, hi)
        self.slider.setValue(int(round(value)))
        self.label = QLabel()
        self.label.setMinimumWidth(56)
        self._text(self.slider.value())
        self.slider.valueChanged.connect(self._changed)
        self.addWidget(self.slider, 1)
        self.addWidget(self.label)

    def _text(self, v):
        self.label.setText(f"{v}{self.suffix}")

    def _changed(self, v):
        self._text(v)
        self.on_change(v)

    def value(self):
        return self.slider.value()

    def set_quiet(self, v):
        self.slider.blockSignals(True)
        self.slider.setValue(int(round(v)))
        self.slider.blockSignals(False)
        self._text(self.slider.value())


class PreviewTile(QWidget):
    """Una cámara en chiquito con su etiqueta y los controles PTZ tal como se van a ver (solo para mirar)."""
    W, H = 480, 270

    def __init__(self, win):
        super().__init__()
        self.app = win
        self.worker = None
        self.setFixedSize(self.W, self.H)
        f = self.font()
        f.setPointSize(9)
        self._font = f                                 # la misma letra que la etiqueta de las cámaras
        self._label_pm = None
        self.cam, self._img = {"name": "Cámara"}, None
        self.ptz = None

    def show_camera(self, cam, img, quality):
        self.cam, self._img = cam, img
        text = f"{cam.get('name', 'Cámara')}  ·  {quality}"
        if self.app.cfg.get("show_fps"):
            text += "  ·  12/12 fps"
        self._label_pm = VideoWidget._render_label(self, text, self.devicePixelRatioF(), True)
        if self.ptz is not None:
            self.ptz.shutdown()
            self.ptz.deleteLater()
        self.ptz = PtzBubble(self, demo=True)
        self.ptz.show()
        self.update()

    def label_width(self):
        pm = self._label_pm
        return round(pm.width() / pm.devicePixelRatio()) if pm is not None else 120

    def paintEvent(self, ev):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        clip = QPainterPath()
        clip.addRoundedRect(QRectF(self.rect()), theme.TILE_RADIUS, theme.TILE_RADIUS)
        p.setClipPath(clip)
        p.fillRect(self.rect(), theme.qc(theme.TILE))
        if self._img is not None and not self._img.isNull():
            img = self._img.scaled(self.W, self.H, Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                                   Qt.TransformationMode.SmoothTransformation)
            p.drawImage(QRect(0, 0, self.W, self.H), img,
                        QRect((img.width() - self.W) // 2, (img.height() - self.H) // 2, self.W, self.H))
        else:
            p.setPen(theme.qc(theme.MUTED))
            p.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, "Sin imagen todavía")
        if self._label_pm is not None:
            p.drawPixmap(8, 8, self._label_pm)


class ProfileNameDialog(QDialog):
    """Pide el nombre de un perfil propio de los controles."""

    def __init__(self, parent, name, existing):
        super().__init__(parent)
        self.setWindowTitle("Guardar perfil")
        self.existing = existing
        self.edit = QLineEdit(name)
        self.edit.setMaxLength(40)
        self.edit.setPlaceholderText("Nombre del perfil")
        self.note = QLabel()
        self.note.setObjectName("muted")
        self.ok = QPushButton("Guardar")
        self.ok.setDefault(True)
        self.ok.clicked.connect(self.accept)
        cancel = QPushButton("Cancelar")
        cancel.clicked.connect(self.reject)
        self.edit.textChanged.connect(self._check)
        row = QHBoxLayout()
        row.addStretch(1)
        row.addWidget(cancel)
        row.addWidget(self.ok)
        lay = QVBoxLayout(self)
        lay.addWidget(QLabel("Nombre:"))
        lay.addWidget(self.edit)
        lay.addWidget(self.note)
        lay.addLayout(row)
        self.setStyleSheet(STYLE)
        self.setMinimumWidth(340)
        self._check()

    def name(self):
        return " ".join(self.edit.text().split())

    def _check(self):
        n = self.name()
        fixed = n.casefold() in {label.casefold() for label, _v in PROFILES.values()} | {"personalizado"}
        self.ok.setEnabled(bool(n) and not fixed)
        self.note.setText("Ese nombre es de un perfil fijo" if fixed else
                          "Ya existe: se va a reemplazar" if n in self.existing else "")

    @classmethod
    def ask(cls, parent, name, existing):
        d = cls(parent, name, existing)
        return d.name() if qexec(d) and d.ok.isEnabled() else ""


class SettingsDialog(QDialog):
    def __init__(self, win, section="vista"):
        super().__init__(win)
        self.win, self.cfg = win, win.cfg
        self.setWindowTitle("Ajustes")
        self.setStyleSheet(STYLE)
        self.nav = QListWidget()
        self.nav.setObjectName("nav")
        self.nav.setFixedWidth(210)
        self.stack = QStackedWidget()
        self.rec = RecordingSettings(win, self)
        self._keys = []
        builders = {"vista": self._page_view, "monitor": self._page_monitor, "controles": self._page_controls,
                    "grabacion": lambda: self._wrap(self.rec.rec_box),
                    "alarmas": lambda: self._wrap(self.rec.alarm_box), "actualizaciones": self._page_updates}
        for key, label in SECTIONS:
            item = QListWidgetItem(label)
            item.setSizeHint(QSize(0, 38))
            self.nav.addItem(item)
            self.stack.addWidget(self._page(label, builders[key]()))
            self._keys.append(key)
        self.nav.currentRowChanged.connect(self.stack.setCurrentIndex)
        done = QPushButton("Listo")
        done.setDefault(True)
        done.clicked.connect(self.accept)
        body = QHBoxLayout()
        body.setSpacing(12)
        body.addWidget(self.nav)
        body.addWidget(self.stack, 1)
        bottom = QHBoxLayout()
        bottom.addStretch(1)
        bottom.addWidget(done)
        root = QVBoxLayout(self)
        root.setContentsMargins(12, 12, 12, 12)
        root.addLayout(body, 1)
        root.addLayout(bottom)
        self.resize(940, 700)
        self.show_section(section)

    def show_section(self, key):
        self.nav.setCurrentRow(self._keys.index(key) if key in self._keys else 0)

    # ---- armado ----
    @staticmethod
    def _wrap(widget):
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addWidget(widget)
        lay.addStretch(1)
        return w

    @staticmethod
    def _page(title, content):
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setContentsMargins(4, 0, 0, 0)
        t = QLabel(title)
        t.setObjectName("title")
        lay.addWidget(t)
        scroll = QScrollArea()
        scroll.setObjectName("page")
        scroll.setWidgetResizable(True)
        scroll.setWidget(content)
        lay.addWidget(scroll, 1)
        return page

    @staticmethod
    def _hint(text):
        h = QLabel(text)
        h.setObjectName("muted")
        h.setWordWrap(True)
        return h

    def _set(self, key, value):
        self.cfg[key] = value
        self.win.save()

    # ---- vista ----
    def _page_view(self):
        w, cfg = self.win, self.cfg
        page = QWidget()
        form = QFormLayout(page)
        form.addRow("Ajuste de imagen", _combo(FIT_OPTIONS, cfg.get("fit_mode", "stretch"), w.set_fit_mode))
        form.addRow("Fluidez en la cuadrícula", _combo(FPS_OPTIONS, cfg.get("fps_grid", 12), w.set_fps))
        form.addRow("Fluidez al maximizar", _combo(ZOOM_FPS, cfg.get("fps_zoom", 25), w.set_fps_zoom))
        hd = QCheckBox("Al maximizar una cámara, verla en Convencional (HD)")
        hd.setChecked(bool(cfg.get("auto_quality_on_zoom", True)))
        hd.toggled.connect(lambda on: self._set("auto_quality_on_zoom", on))
        form.addRow(hd)
        fps = QCheckBox("Mostrar los FPS reales en la etiqueta de cada cámara")
        fps.setChecked(bool(cfg.get("show_fps")))
        fps.toggled.connect(lambda on: w.toggle_show_fps() if on != bool(cfg.get("show_fps")) else None)
        form.addRow(fps)
        gpu = QCheckBox("Decodificar el video con la placa de video (GPU)")
        gpu.setChecked(bool(cfg.get("hwaccel")))
        gpu.toggled.connect(w.set_hwaccel)
        form.addRow(gpu)
        form.addRow(self._hint("La calidad (Transmisión / Convencional), la resolución y los FPS de cada cámara se "
                               "eligen con clic derecho sobre esa cámara."))
        return page

    # ---- monitor ----
    def _page_monitor(self):
        w, cfg = self.win, self.cfg
        page = QWidget()
        form = QFormLayout(page)
        show = QCheckBox("Mostrar el monitor (arriba al centro)")
        show.setChecked(bool(cfg.get("perf_monitor", True)))
        show.toggled.connect(lambda on: w.toggle_perf() if on != bool(cfg.get("perf_monitor", True)) else None)
        form.addRow(show)
        items_row = QHBoxLayout()
        self._perf_checks = {}
        for key, label in PERF_ITEMS:
            cb = QCheckBox(label)
            cb.toggled.connect(lambda on, k=key: self._perf_item(k, on))
            items_row.addWidget(cb)
            self._perf_checks[key] = cb
        items_row.addStretch(1)
        self._perf_item(None, None)
        form.addRow("Qué mostrar", items_row)
        form.addRow("Unidad de la red", _combo(NET_UNITS, cfg.get("perf_net_unit", "auto_B"),
                                               lambda u: w.set_perf_net(unit=u)))
        form.addRow("Dirección del tráfico", _combo(NET_DIRS, cfg.get("perf_net_dir", "both"),
                                                    lambda d: w.set_perf_net(direction=d)))
        form.addRow("Opacidad", _Slider(10, 100, float(cfg.get("perf_opacity", 0.85)) * 100,
                                        lambda v: w.set_perf_opacity(v / 100), " %"))
        form.addRow("Actualizar", _combo(PERF_INTERVALS, float(cfg.get("perf_interval", 2.0)), w.set_perf_interval))
        return page

    def _perf_item(self, key, on):
        if key is not None:
            self.win.set_perf_item(key, on)
        items = perf_items(self.cfg)
        for k, cb in self._perf_checks.items():          # siempre queda al menos uno
            cb.blockSignals(True)
            cb.setChecked(k in items)
            cb.setEnabled(not (k in items and len(items) == 1))
            cb.blockSignals(False)

    # ---- controles PTZ ----
    def _page_controls(self):
        page = QWidget()
        lay = QVBoxLayout(page)
        top = QHBoxLayout()
        self.prev_cam = QComboBox()
        for vw in self.win.widgets:
            self.prev_cam.addItem(vw.cam.get("name", "Cámara"), vw)
        if not self.win.widgets:
            self.prev_cam.addItem("(sin cámaras)", None)
        self.prev_cam.currentIndexChanged.connect(lambda _i: self._load_preview())
        self.prev_open = QCheckBox("Ver el joystick desplegado")
        self.prev_open.toggled.connect(lambda on: self.preview.ptz.set_pad_open(on))
        top.addWidget(QLabel("Cámara"))
        top.addWidget(self.prev_cam, 1)
        top.addWidget(self.prev_open)
        lay.addLayout(top)
        self.preview = PreviewTile(self.win)
        lay.addWidget(self.preview, 0, Qt.AlignmentFlag.AlignHCenter)

        form = QFormLayout()
        self.all_cams = QCheckBox("Aplicar a todas las cámaras")
        self.all_cams.setToolTip("Marcado: el ajuste es el mismo en todas. Desmarcado: solo para la cámara elegida.")
        self.all_cams.toggled.connect(self._toggle_all)
        form.addRow("Ajuste para", self.all_cams)
        prof_row = QHBoxLayout()
        self.profile = QComboBox()
        self.profile.currentIndexChanged.connect(lambda _i: self._pick_profile(self.profile.currentData()))
        self.save_prof = QPushButton("Guardar como perfil…")
        self.save_prof.clicked.connect(self._save_profile)
        self.del_prof = QPushButton("Borrar perfil")
        self.del_prof.clicked.connect(self._delete_profile)
        reset = QPushButton("Volver al original")
        reset.setToolTip("Deja los controles como venían (perfil «Original»)")
        reset.clicked.connect(lambda: self.profile.setCurrentIndex(self.profile.findData("original")))
        prof_row.addWidget(self.profile, 1)
        prof_row.addWidget(self.save_prof)
        prof_row.addWidget(self.del_prof)
        prof_row.addWidget(reset)
        form.addRow("Perfil", prof_row)
        self.s_size = _Slider(50, 160, 100, lambda v: self._custom(), " %")
        self.s_op = _Slider(20, 100, 100, lambda v: self._custom(), " %")
        self.pos = QComboBox()
        for k, label in POSITIONS:
            self.pos.addItem(label, k)
        self.pos.currentIndexChanged.connect(lambda _i: self._custom())
        self.s_dx = _Slider(-200, 200, 0, lambda v: self._custom(), " px")
        self.s_dy = _Slider(-200, 200, 0, lambda v: self._custom(), " px")
        form.addRow("Tamaño", self.s_size)
        form.addRow("Opacidad", self.s_op)
        form.addRow("Posición", self.pos)
        form.addRow("Ajuste horizontal", self.s_dx)
        form.addRow("Ajuste vertical", self.s_dy)
        lay.addLayout(form)
        lay.addWidget(self._hint("La opacidad es la de los controles en reposo: al pasar el mouse o usarlos se ven "
                                 "enteros. «Compacto» los deja del alto de la etiqueta donde se ven los FPS. "
                                 "Los perfiles no cambian al mover algo: se crea «Personalizado», que podés guardar "
                                 "con el nombre que quieras. Con «Aplicar a todas las cámaras» desmarcado, el ajuste "
                                 "queda solo para la cámara elegida."))
        cams_row = QHBoxLayout()
        cams_row.addWidget(QLabel("Mostrar en:"))
        for vw in self.win.widgets:
            cb = QCheckBox(vw.cam.get("name", "Cámara"))
            cb.setChecked(vw.ptz is not None)
            cb.toggled.connect(lambda on, vw=vw: vw.set_ptz(on))
            cams_row.addWidget(cb)
        cams_row.addStretch(1)
        lay.addLayout(cams_row)
        lay.addStretch(1)
        self._load_preview()
        return page

    def _cam(self):
        vw = self.prev_cam.currentData()
        return vw.cam if vw is not None else None

    def _load_preview(self):
        vw = self.prev_cam.currentData()
        img = QImage(vw._img) if vw is not None and vw._img is not None else None
        cam = vw.cam if vw is not None else {"name": "Cámara"}
        self.preview.show_camera(cam, img, vw.worker.quality if vw is not None else "Transmisión")
        self.preview.ptz.set_pad_open(self.prev_open.isChecked(), animate=False)
        self._sync()

    def _sync(self):
        """Muestra el ajuste de la cámara elegida (el suyo propio o el de todas)."""
        cam = self._cam()
        st = ptz_style(self.cfg, cam)
        self.all_cams.blockSignals(True)
        self.all_cams.setChecked(not (cam or {}).get("ptz_style"))
        self.all_cams.setEnabled(cam is not None)
        self.all_cams.blockSignals(False)
        self._fill_profiles(st["profile"])
        self._show_values(st)

    def _fill_profiles(self, current):
        self.profile.blockSignals(True)
        self.profile.clear()
        for key, (label, _v) in PROFILES.items():
            self.profile.addItem(label, key)
        for p in user_profiles(self.cfg):
            self.profile.addItem(p["name"], USER + p["name"])
        self.profile.addItem("Personalizado", "custom")
        i = self.profile.findData(current)
        self.profile.setCurrentIndex(i if i >= 0 else self.profile.findData("custom"))
        self.profile.blockSignals(False)
        self.del_prof.setEnabled(str(self.profile.currentData()).startswith(USER))

    def _values(self):
        return {"scale": self.s_size.value() / 100, "opacity": self.s_op.value() / 100,
                "pos": self.pos.currentData(), "dx": self.s_dx.value(), "dy": self.s_dy.value()}

    def _show_values(self, st):
        self.s_size.set_quiet(st["scale"] * 100)
        self.s_op.set_quiet(st["opacity"] * 100)
        self.pos.blockSignals(True)
        self.pos.setCurrentIndex(max(0, self.pos.findData(st["pos"])))
        self.pos.blockSignals(False)
        self.s_dx.set_quiet(st["dx"])
        self.s_dy.set_quiet(st["dy"])

    def _raw(self, key=None):
        """Lo que se guarda: el perfil elegido con sus valores (si se borra un perfil propio, quedan los valores)."""
        key = key or self.profile.currentData()
        if key in PROFILES:
            return {"profile": key}
        return dict(self._values(), profile=key if str(key).startswith(USER) else "custom")

    def _pick_profile(self, key):
        self.del_prof.setEnabled(str(key).startswith(USER))
        if key in PROFILES or str(key).startswith(USER):   # perfiles: se cargan sus valores tal cual
            mine = next((p for p in user_profiles(self.cfg) if USER + p["name"] == key), None)
            self._apply_style(dict({k: v for k, v in mine.items() if k != "name"}, profile=key) if mine else {"profile": key})
            self._show_values(ptz_style(self.cfg, self._cam()))
        else:
            self._apply_style(self._raw("custom"))

    def _custom(self):
        """Se tocó un valor: pasa a «Personalizado» (los perfiles guardados no cambian solos)."""
        self.profile.blockSignals(True)
        self.profile.setCurrentIndex(self.profile.findData("custom"))
        self.profile.blockSignals(False)
        self.del_prof.setEnabled(False)
        self._apply_style(self._raw("custom"))

    def _apply_style(self, raw):
        cam = self._cam()
        self.win.set_ptz_style(raw, None if self.all_cams.isChecked() else cam)
        self.preview.ptz.apply_style(ptz_style(self.cfg, cam))

    def _toggle_all(self, on):
        """Marcado: lo que se ve en esta cámara pasa a todas. Desmarcado: esta cámara se queda con su copia."""
        cam = self._cam()
        if cam is not None:
            self.win.set_ptz_style(self._raw(), None if on else cam)

    def _save_profile(self):
        current = self.profile.currentData()
        name = ProfileNameDialog.ask(self, current[len(USER):] if str(current).startswith(USER) else "",
                                     [p["name"] for p in user_profiles(self.cfg)])
        if not name:
            return
        values = self._values()
        self.win.save_ptz_profile(name, values)
        self._fill_profiles(USER + name)
        self._apply_style(dict(values, profile=USER + name))

    def _delete_profile(self):
        key = str(self.profile.currentData())
        if key.startswith(USER):
            self.win.delete_ptz_profile(key[len(USER):])    # quien lo usaba conserva los valores
            self._sync()
            self.preview.ptz.apply_style(ptz_style(self.cfg, self._cam()))

    # ---- actualizaciones ----
    def _page_updates(self):
        import updater
        page = QWidget()
        form = QFormLayout(page)
        form.addRow("Versión instalada", QLabel(updater.VERSION))
        k = updater.kind()
        form.addRow("Instalación", QLabel(KINDS.get(k, "Desde el código fuente (no se actualiza sola)")))
        row = QHBoxLayout()
        self.upd_check = QPushButton("Buscar actualizaciones")
        self.upd_check.clicked.connect(self._check_updates)
        self.upd_go = QPushButton("Actualizar ahora")
        self.upd_go.setDefault(False)
        self.upd_go.clicked.connect(self._update_now)
        self.upd_go.hide()
        row.addWidget(self.upd_check)
        row.addWidget(self.upd_go)
        row.addStretch(1)
        form.addRow(row)
        self.upd_status = QLabel("")
        self.upd_status.setWordWrap(True)
        form.addRow(self.upd_status)
        form.addRow(self._hint("The Watcher también busca solo al abrirse y cada 3 horas; si hay una versión nueva "
                               "aparece el cartel abajo a la derecha. Al actualizar se cierra y se vuelve a abrir "
                               "solo, con la misma configuración y cámaras."))
        if k is None:
            self.upd_check.setEnabled(False)
            self.upd_status.setText("Esta copia corre desde el código: se actualiza con git o bajando el Release.")
        return page

    def _check_updates(self):
        self.upd_check.setEnabled(False)
        self.upd_go.hide()
        self.upd_status.setText("Buscando…")
        self.win.updater.check_manual(self._updates_result)

    def _updates_result(self, info, err):
        import updater
        self.upd_check.setEnabled(True)
        if err:
            self.upd_status.setText(f"No se pudo buscar: {err}. ¿Hay Internet? Probá de nuevo en un rato.")
        elif info:
            self.upd_status.setText(f"Hay una versión nueva: {info['version']} (tenés la {updater.VERSION}).")
            self.upd_go.show()
        else:
            self.upd_status.setText(f"Ya tenés la última versión ({updater.VERSION}).")

    def _update_now(self):
        self.win.updater.update_now()            # el progreso se ve en el cartel de abajo a la derecha
        self.accept()

    # ---- cerrar ----
    def done(self, result):
        if not self.rec.apply():                         # carpeta de grabación inválida: no se cierra
            self.show_section("grabacion")
            return
        if self.preview.ptz is not None:
            self.preview.ptz.shutdown()
        super().done(result)
