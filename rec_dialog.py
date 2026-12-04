"""Ventana «Grabación y alarmas»: carpeta (disco, pendrive o disco externo), espacio máximo cíclico,
calidad, qué cámaras graban, alarma de sabotaje y lista de alarmas."""
import os

from qt import (QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFileDialog, QFormLayout, QGroupBox, QHBoxLayout,
               QLabel, QLineEdit, QListWidget, QListWidgetItem, QMessageBox, QPushButton, QSlider, QSpinBox, Qt,
               QVBoxLayout)

import recorder as R
from security import open_path

QUALITY = (("main", "HD de la cámara (máxima calidad, recomendado)"), ("sub", "Liviana (la de «Transmisión»)"))
SEGMENTS = ((5, "5 minutos"), (10, "10 minutos"), (15, "15 minutos"), (30, "30 minutos"))
SENS = (("baja", "Baja (solo golpes fuertes)"), ("media", "Media (recomendada)"), ("alta", "Alta (más avisos)"))


def _gb(v):
    return f"{v / R.GB:,.1f} GB".replace(",", "X").replace(".", ",").replace("X", ".")


class RecordingDialog(QDialog):
    def __init__(self, win, show_alarms=False):
        super().__init__(win)
        self.win, self.cfg = win, win.cfg
        self.setWindowTitle("Grabación y alarmas")
        sec = win.security

        # ---- grabación ----
        self.enabled = QCheckBox("Grabar todas las cámaras todo el tiempo")
        self.enabled.setChecked(bool(self.cfg.get("rec_enabled", True)))
        self.folder = QLineEdit(self.cfg.get("rec_dir") or R.default_dir())
        self.folder.setReadOnly(True)
        pick = QPushButton("Elegir carpeta…")
        pick.clicked.connect(self._pick)
        open_b = QPushButton("Abrir")
        open_b.clicked.connect(lambda: open_path(self.folder.text()))
        frow = QHBoxLayout()
        frow.addWidget(self.folder, 1)
        frow.addWidget(pick)
        frow.addWidget(open_b)
        self.disk_info = QLabel()
        self.disk_info.setWordWrap(True)
        self.limit = QSpinBox()
        self.limit.setSuffix(" GB")
        self.slider = QSlider(Qt.Orientation.Horizontal)
        self.limit.valueChanged.connect(self._limit_changed)
        self.slider.valueChanged.connect(self.limit.setValue)
        lrow = QHBoxLayout()
        lrow.addWidget(self.slider, 1)
        lrow.addWidget(self.limit)
        self.estimate = QLabel()
        self.estimate.setWordWrap(True)
        self.quality = QComboBox()
        for k, label in QUALITY:
            self.quality.addItem(label, k)
        self.quality.setCurrentIndex(max(0, self.quality.findData(self.cfg.get("rec_quality", "main"))))
        self.segment = QComboBox()
        for k, label in SEGMENTS:
            self.segment.addItem(label, k)
        self.segment.setCurrentIndex(max(0, self.segment.findData(int(self.cfg.get("rec_segment_min", 10)))))
        self.cams = QListWidget()
        self.cams.setMaximumHeight(110)
        skip = set(self.cfg.get("rec_skip") or [])
        for c in self.cfg.get("cameras", []):
            it = QListWidgetItem(c.get("name", "Cámara"))
            it.setData(Qt.ItemDataRole.UserRole, c.get("id"))
            it.setFlags(it.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            it.setCheckState(Qt.CheckState.Unchecked if c.get("id") in skip else Qt.CheckState.Checked)
            self.cams.addItem(it)

        rec_box = QGroupBox("Grabación continua (cíclica)")
        form = QFormLayout()
        form.addRow(self.enabled)
        form.addRow("Carpeta", frow)
        form.addRow("", self.disk_info)
        form.addRow("Espacio máximo", lrow)
        form.addRow("", self.estimate)
        form.addRow("Calidad", self.quality)
        form.addRow("Un archivo cada", self.segment)
        form.addRow("Cámaras", self.cams)
        hint = QLabel("Cuando las grabaciones llegan al espacio máximo se borra lo más viejo, y así siempre. "
                      "También se borra si al disco le queda menos de 1 GB. Los videos con alarmas se borran al final. "
                      "Si la carpeta está en un pendrive o disco externo y lo desconectás, se deja de grabar "
                      "(no llena el disco del sistema) y sigue sola al volver a conectarlo.")
        hint.setWordWrap(True)
        hint.setStyleSheet("color: #98a3b7;")
        form.addRow(hint)
        rec_box.setLayout(form)

        # ---- alarma de sabotaje ----
        self.guard_on = QCheckBox("Avisarme si golpean, tapan, mueven o cortan una cámara")
        self.guard_on.setChecked(bool(self.cfg.get("guard_enabled", True)))
        self.sens = QComboBox()
        for k, label in SENS:
            self.sens.addItem(label, k)
        self.sens.setCurrentIndex(max(0, self.sens.findData(self.cfg.get("guard_sens", "media"))))
        self.sound = QCheckBox("Con sonido")
        self.sound.setChecked(bool(self.cfg.get("guard_sound", True)))
        self.events = QListWidget()
        self.events.setMinimumHeight(140)
        self.events.itemDoubleClicked.connect(lambda it: self._open_event(it, "file"))
        for e in sec.events()[:200]:
            txt = f"{e.get('t', '')}  ·  {e.get('cam', '')}  ·  {e.get('text', '')}"
            if e.get("file"):
                off = int(e.get("offset", 0))
                txt += f"  ·  video a los {off // 60}:{off % 60:02d}"
            it = QListWidgetItem(txt)
            it.setData(Qt.ItemDataRole.UserRole, e)
            self.events.addItem(it)
        if not self.events.count():
            self.events.addItem("Todavía no hubo alarmas.")
        vid = QPushButton("Ver video")
        vid.clicked.connect(lambda: self._open_event(self.events.currentItem(), "file"))
        pic = QPushButton("Ver foto")
        pic.clicked.connect(lambda: self._open_event(self.events.currentItem(), "snap"))
        erow = QHBoxLayout()
        erow.addStretch(1)
        erow.addWidget(pic)
        erow.addWidget(vid)
        g_box = QGroupBox("Alarma de sabotaje")
        g_form = QFormLayout()
        g_form.addRow(self.guard_on)
        srow = QHBoxLayout()
        srow.addWidget(self.sens, 1)
        srow.addWidget(self.sound)
        g_form.addRow("Sensibilidad", srow)
        g_form.addRow("Últimas alarmas", self.events)
        g_form.addRow(erow)
        g_box.setLayout(g_form)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self._accept)
        buttons.rejected.connect(self.reject)
        root = QVBoxLayout(self)
        root.addWidget(rec_box)
        root.addWidget(g_box)
        root.addWidget(buttons)
        self.resize(640, 760)
        self._refresh_disk(float(self.cfg.get("rec_limit_gb", 0) or 0))
        if show_alarms:
            self.events.setFocus()

    # ---- carpeta y espacio ----
    def _pick(self):
        path = QFileDialog.getExistingDirectory(self, "Carpeta donde guardar las grabaciones", self.folder.text())
        if path:
            if os.path.basename(os.path.normpath(path)).lower() != "thewatcher":
                path = os.path.join(path, "TheWatcher")          # todo queda dentro de una subcarpeta propia
            self.folder.setText(os.path.normpath(path))
            self._refresh_disk(self.limit.value())

    def _room(self):
        """(total, libre, usado por grabaciones, máximo asignable) en bytes."""
        path = self.folder.text()
        total, free = R.disk(path)
        used = sum(s for _, s, _ in R.scan(path)) if os.path.isdir(path) else 0
        top = max(R.GB, free + used - R.reserve_for(total))
        return total, free, used, top

    def _refresh_disk(self, want_gb):
        total, free, used, top = self._room()
        top_gb = max(1, int(top // R.GB))
        for w in (self.limit, self.slider):
            w.blockSignals(True)
            w.setRange(1, top_gb)
            w.setValue(int(min(max(1, round(want_gb or top_gb * 0.3)), top_gb)))
            w.blockSignals(False)
        where = os.path.splitdrive(os.path.abspath(self.folder.text()))[0] or "/"
        self.disk_info.setText(f"Disco {where}  ·  {_gb(free)} libres de {_gb(total)} · las grabaciones ocupan "
                               f"{_gb(used)} · podés asignar hasta {top_gb} GB")
        self._limit_changed(self.limit.value())

    def _limit_changed(self, v):
        self.slider.blockSignals(True)
        self.slider.setValue(v)
        self.slider.blockSignals(False)
        rate = self.win.security.rec.rate()
        if rate > 0:
            days = v * R.GB / rate / 86400
            when = f"{days:.1f} días" if days < 10 else f"{days:.0f} días"
            self.estimate.setText(f"Al ritmo actual ({rate * 8 / 1e6:.1f} Mbps entre todas) guarda unos {when} "
                                  "antes de empezar a borrar lo más viejo.")
        else:
            self.estimate.setText("La duración estimada aparece cuando ya se esté grabando.")

    # ---- alarmas ----
    def _open_event(self, item, key):
        e = item.data(Qt.ItemDataRole.UserRole) if item is not None else None
        if not isinstance(e, dict):
            return
        if not open_path(e.get(key)):
            other = "snap" if key == "file" else "file"
            if not open_path(e.get(other)):
                QMessageBox.information(self, "The Watcher", "Ese archivo ya no existe (se borró por el límite de espacio).")

    # ---- guardar ----
    def _accept(self):
        cfg = self.cfg
        folder = self.folder.text().strip()
        if self.enabled.isChecked() and not R.prepare_root(folder, create=True):
            QMessageBox.warning(self, "The Watcher", "No se puede grabar en esa carpeta. Elegí otra "
                                                     "(¿está conectado el disco y tenés permiso para escribir?).")
            return
        skip = [self.cams.item(i).data(Qt.ItemDataRole.UserRole) for i in range(self.cams.count())
                if self.cams.item(i).checkState() != Qt.CheckState.Checked]
        restart = (folder != cfg.get("rec_dir") or self.quality.currentData() != cfg.get("rec_quality", "main")
                   or self.segment.currentData() != int(cfg.get("rec_segment_min", 10)))
        cfg.update({"rec_enabled": self.enabled.isChecked(), "rec_dir": folder, "rec_limit_gb": self.limit.value(),
                    "rec_quality": self.quality.currentData(), "rec_segment_min": self.segment.currentData(),
                    "rec_skip": skip, "guard_enabled": self.guard_on.isChecked(),
                    "guard_sens": self.sens.currentData(), "guard_sound": self.sound.isChecked()})
        self.win.save()
        self.win.security.apply(restart=restart)
        self.accept()
