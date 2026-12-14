"""Diálogo «Desbloquear FPS» de una cámara: con el usuario y la contraseña de iCSee
- «Desbloquear FPS» busca solo los FPS más altos que la cámara sostiene parejos (los prueba y los mide),
- o se eligen a mano (hasta 25 en PAL, 30 en NTSC),
- y la luz blanca de la cámara (automática, apagada o siempre encendida) la maneja The Watcher.
Todo queda guardado en la cámara y The Watcher lo vuelve a aplicar si la cámara se restablece de fábrica."""
import threading

from qt import (pyqtSignal, QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFormLayout, QGridLayout,
                QHBoxLayout, QLabel, QLineEdit, QObject, QPlainTextEdit, QPushButton, QSlider, QSpinBox, Qt,
                QVBoxLayout, QWidget)

import camctl
import config
import fpsunlock

NO_LIGHT = "No la maneja The Watcher"


class _Signals(QObject):
    done = pyqtSignal(object, object, object)      # (función que sigue, resultado, error)
    log = pyqtSignal(str)


class CameraFpsDialog(QDialog):
    def __init__(self, cam, parent=None, focus_light=False):
        super().__init__(parent)
        self.cam = cam
        self.setWindowTitle(f"Desbloquear FPS · {cam.get('name', 'Cámara')}")
        self._sig = _Signals()
        self._sig.done.connect(lambda fn, res, err: fn(res, err))
        self._sig.log.connect(self._log)
        self._rows = {}                       # key de stream -> QSpinBox
        self._busy = False
        self._cancel = threading.Event()
        self._light_ready = False             # el combo de luz solo aplica cuando lo cambia el usuario

        self.user = QLineEdit(cam.get("ctrl_user") or cam.get("user", ""))
        self.password = QLineEdit(cam.get("ctrl_password") or "")
        self.password.setEchoMode(QLineEdit.EchoMode.Password)
        self.port = QSpinBox()
        self.port.setRange(1, 65535)
        self.port.setValue(int(cam.get("ctrl_port", camctl.PORT)))
        form = QFormLayout()
        form.addRow("IP", QLabel(str(cam.get("ip", ""))))
        form.addRow("Usuario (iCSee)", self.user)
        form.addRow("Contraseña (iCSee)", self.password)
        form.addRow("Puerto", self.port)

        self.read_btn = QPushButton("Leer de la cámara")
        self.read_btn.clicked.connect(self._read)
        self.unlock_btn = QPushButton("Desbloquear FPS")
        self.unlock_btn.setToolTip("Prueba de mayor a menor y deja los FPS más altos que la cámara sostiene "
                                   "sin caídas (tarda 2 a 5 minutos)")
        self.unlock_btn.setStyleSheet("font-weight: bold;")
        self.unlock_btn.clicked.connect(self._unlock)
        side = QVBoxLayout()
        side.addStretch(1)
        side.addWidget(self.unlock_btn)
        side.addWidget(self.read_btn)

        self.streams = QWidget()
        self.grid = QGridLayout(self.streams)
        self.grid.setContentsMargins(0, 0, 0, 0)
        self.steady = QCheckBox("FPS fijos también con poca luz (apaga el modo poca luz; de noche se ve más oscuro)")
        self.wifi = QCheckBox("HD optimizado para WiFi (1536 kbps, keyframe cada 8 s: menos tirones)")
        for box in (self.steady, self.wifi):
            box.setEnabled(False)
        self.light = QComboBox()
        self.light.addItem(NO_LIGHT, "")
        for mode, label in camctl.LIGHT_MODES:
            self.light.addItem(label, mode)
        self.light.setCurrentIndex(max(0, self.light.findData(cam.get("light", ""))))
        self.light.setEnabled(False)
        self.light.currentIndexChanged.connect(self._light_changed)
        light_row = QHBoxLayout()
        light_row.addWidget(QLabel("Luz de la cámara"))
        light_row.addWidget(self.light, 1)

        self.status = QLabel("Ingresá el usuario y la contraseña de la cámara y tocá «Desbloquear FPS» "
                             "(o «Leer de la cámara» para elegirlos a mano).")
        self.status.setWordWrap(True)
        self.logbox = QPlainTextEdit()
        self.logbox.setReadOnly(True)
        self.logbox.setMaximumHeight(120)
        self.logbox.hide()
        note = QLabel("Queda guardado en la cámara (sobrevive a reinicios y cortes). Si la cámara se restablece "
                      "de fábrica, The Watcher lo vuelve a aplicar solo con este usuario y contraseña.")
        note.setWordWrap(True)
        note.setStyleSheet("color: gray;")

        self.buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Apply
                                        | QDialogButtonBox.StandardButton.Close)
        self.apply_btn = self.buttons.button(QDialogButtonBox.StandardButton.Apply)
        self.apply_btn.setText("Aplicar a la cámara")
        self.apply_btn.setEnabled(False)
        self.apply_btn.clicked.connect(self._apply)
        self.buttons.rejected.connect(self.reject)

        top = QHBoxLayout()
        top.addLayout(form, 1)
        top.addLayout(side)
        root = QVBoxLayout(self)
        root.addLayout(top)
        root.addWidget(self.streams)
        root.addWidget(self.steady)
        root.addWidget(self.wifi)
        root.addLayout(light_row)
        root.addWidget(self.status)
        root.addWidget(self.logbox)
        root.addWidget(note)
        root.addWidget(self.buttons)
        self.resize(600, 380)
        if focus_light:
            self.light.setFocus()
        if self.password.text():               # ya hay datos guardados: lee solo
            self._read()

    def reject(self):
        self._cancel.set()                      # corta la prueba de FPS si estaba en marcha
        super().reject()

    # ---- trabajo en segundo plano (la red no congela la ventana) ----
    def _creds(self):
        return (str(self.cam.get("ip", "")), self.user.text().strip(), self.password.text(), self.port.value())

    def _run(self, text, then, fn, *args):
        if self._busy:
            return
        self._busy = True
        for b in (self.read_btn, self.unlock_btn, self.apply_btn):
            b.setEnabled(False)
        self.status.setText(text)

        def work():
            try:
                self._sig.done.emit(then, fn(*args), None)
            except camctl.CamError as e:
                self._sig.done.emit(then, None, str(e))
            except Exception as e:                       # nada debe tumbar la ventana
                self._sig.done.emit(then, None, f"Error inesperado: {e}")
        threading.Thread(target=work, daemon=True).start()

    def _idle(self):
        self._busy = False
        self.read_btn.setEnabled(True)
        self.unlock_btn.setEnabled(True)
        self.apply_btn.setEnabled(bool(self._rows))

    def _template(self):
        cfg = getattr(self.parent(), "cfg", None) or {}
        return cfg.get("url_template") or config.DEFAULTS["url_template"]

    def _log(self, line):
        self.logbox.show()
        self.logbox.appendPlainText(line)

    def _read(self):
        ip, user, pw, port = self._creds()
        self._run("Leyendo la cámara…", self._on_done, camctl.read_fps, ip, user, pw, port)

    def _apply(self):
        ip, user, pw, port = self._creds()
        wanted = {key: spin.value() for key, spin in self._rows.items()}
        low_lux = not self.steady.isChecked() if self.steady.isEnabled() else None
        self._run("Guardando en la cámara…", self._on_done, camctl.write_fps, ip, user, pw, wanted, port,
                  low_lux, self.wifi.isChecked())

    def _unlock(self):
        ip, user, pw, port = self._creds()
        self._cancel.clear()
        self.logbox.clear()

        def work():
            res = fpsunlock.unlock(self.cam, user, pw, port, self._template(), self._sig.log.emit, self._cancel)
            return res, camctl.read_fps(ip, user, pw, port)
        self._run("Desbloqueando: pruebo cada valor y mido lo que llega de verdad (2 a 5 minutos)…",
                  self._on_unlocked, work)

    def _on_unlocked(self, result, error):
        self._idle()
        if error:
            self.status.setText(f"⚠ {error}")
            return
        res, state = result
        self._remember()
        self._show(state)
        self._lock({"fps": {"MainFormat": res["fps"], "ExtraFormat": res["fps"]}, "low_lux": False})
        self.status.setText(f"✔ Desbloqueada: {res['fps']} fps parejos en los dos streams (lo máximo que esta "
                            f"cámara sostiene sin caídas). The Watcher los mantiene.")

    def _on_done(self, result, error):
        self._idle()
        if error:
            self.status.setText(f"⚠ {error}")
            return
        self._remember()
        asked = {key: spin.value() for key, spin in self._rows.items()}
        self._show(result)
        clipped = [s for s in result["streams"] if s["key"] in asked and s["fps"] < asked[s["key"]]]
        msg = f"Máximo que se le puede pedir: {result['max']} fps."
        if asked:
            msg = "✔ Guardado en la cámara. " + msg
            if clipped:
                msg += " La cámara recortó: " + ", ".join(f"{s['label']} a {s['fps']} fps" for s in clipped)
                msg += " (su tope a esa resolución)."
            lock = {"fps": {s["key"]: s["fps"] for s in result["streams"] if s["key"] in asked}}
            if result.get("low_lux") is not None:
                lock["low_lux"] = bool(result["low_lux"])
            self._lock(lock)
        self.status.setText(msg)

    def _light_changed(self):
        if not self._light_ready:
            return
        mode = self.light.currentData() or ""
        if not mode:
            self.cam.pop("light", None)
            self._save()
            self.status.setText("La luz queda como esté en la cámara (The Watcher no la toca).")
            return
        self.cam["light"] = mode
        self._save()
        ip, user, pw, port = self._creds()
        self._run("Cambiando la luz…", self._on_light, camctl.write_light, ip, user, pw, mode, port)

    def _on_light(self, result, error):
        self._idle()
        label = dict(camctl.LIGHT_MODES).get(result, result)
        self.status.setText(f"⚠ {error}" if error else f"✔ Luz: {label}. The Watcher la mantiene así.")

    # ---- lo que se guarda en config.json ----
    def _save(self):
        if hasattr(self.parent(), "save"):
            self.parent().save()

    def _lock(self, lock):
        """FPS y modo poca luz que The Watcher vuelve a aplicar si la cámara los pierde."""
        self.cam["cam_lock"] = lock
        self._save()

    def _remember(self):
        """Guarda usuario/contraseña de control en la cámara (config.json) si funcionaron."""
        ip, user, pw, port = self._creds()
        self.cam["ctrl_user"], self.cam["ctrl_password"] = user, pw
        if port != camctl.PORT:
            self.cam["ctrl_port"] = port
        else:
            self.cam.pop("ctrl_port", None)
        self._save()

    def _show(self, result):
        while self.grid.count():
            item = self.grid.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
        self._rows = {}
        top = result["max"]
        seen = set()
        r = 0
        for s in result["streams"]:
            if s["key"] in seen:                 # un ajuste por stream (todas las cámaras de 1 canal)
                continue
            seen.add(s["key"])
            spin = QSpinBox()
            spin.setRange(1, top)
            spin.setSuffix(" fps")
            spin.setValue(min(s["fps"], top))
            slider = QSlider(Qt.Orientation.Horizontal)
            slider.setRange(1, top)
            slider.setValue(spin.value())
            slider.valueChanged.connect(spin.setValue)
            spin.valueChanged.connect(slider.setValue)
            self.grid.addWidget(QLabel(f"<b>{s['label']}</b> ({s['resolution']})"), r, 0)
            self.grid.addWidget(slider, r, 1)
            self.grid.addWidget(spin, r, 2)
            self._rows[s["key"]] = spin
            r += 1
        self.grid.setColumnStretch(1, 1)
        low_lux = result.get("low_lux")
        self.steady.setEnabled(low_lux is not None)     # algunas cámaras no tienen modo poca luz
        self.steady.setChecked(low_lux is False)
        self.wifi.setEnabled(True)
        self.wifi.setChecked(bool(result.get("wifi")))
        has_light = result.get("light") is not None
        self._light_ready = False
        self.light.setEnabled(has_light)
        self.light.setToolTip("" if has_light else "Esta cámara no tiene luz blanca")
        self._light_ready = True
        self.apply_btn.setEnabled(bool(self._rows))
