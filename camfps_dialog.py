"""Diálogo «Desbloquear FPS» de una cámara: con el usuario y la contraseña de iCSee pone los dos streams a 15 fps
fijos (también de noche: apaga el modo poca luz, que baja los FPS). Queda guardado en la cámara y The Watcher lo
vuelve a aplicar si la cámara se restablece de fábrica (fpsunlock.Guardian)."""
import threading

from qt import (pyqtSignal, QDialog, QDialogButtonBox, QFormLayout, QLabel, QLineEdit, QObject, QSpinBox,
                QTimer, QVBoxLayout)

import camctl

TARGET = 15
LOCK = {"fps": {"MainFormat": TARGET, "ExtraFormat": TARGET}, "low_lux": False}


class _Signals(QObject):
    done = pyqtSignal(object, object)       # (resultado, error)


class CameraFpsDialog(QDialog):
    def __init__(self, cam, parent=None):
        super().__init__(parent)
        self.cam = cam
        self.setWindowTitle(f"Desbloquear FPS · {cam.get('name', 'Cámara')}")
        self._sig = _Signals()
        self._sig.done.connect(self._on_done)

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

        self.status = QLabel(f"Ingresá el usuario y la contraseña de la cámara: se pone a {TARGET} fps fijos "
                             "en los dos streams, también de noche.")
        self.status.setWordWrap(True)
        self.buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok
                                        | QDialogButtonBox.StandardButton.Close)
        self.ok_btn = self.buttons.button(QDialogButtonBox.StandardButton.Ok)
        self.ok_btn.setText(f"Desbloquear {TARGET} fps")
        self.ok_btn.clicked.connect(self._apply)
        self.buttons.rejected.connect(self.reject)

        root = QVBoxLayout(self)
        root.addLayout(form)
        root.addWidget(self.status)
        root.addWidget(self.buttons)
        self.resize(440, 220)

    def _creds(self):
        return (str(self.cam.get("ip", "")), self.user.text().strip(), self.password.text(), self.port.value())

    def _apply(self):
        ip, user, pw, port = self._creds()
        self.ok_btn.setEnabled(False)
        self.status.setText("Guardando en la cámara…")

        def work():
            try:
                self._sig.done.emit(camctl.write_fps(ip, user, pw, LOCK["fps"], port, low_lux=False), None)
            except camctl.CamError as e:
                self._sig.done.emit(None, str(e))
            except Exception as e:                       # nada debe tumbar la ventana
                self._sig.done.emit(None, f"Error inesperado: {e}")
        threading.Thread(target=work, daemon=True).start()

    def _on_done(self, result, error):
        self.ok_btn.setEnabled(True)
        if error:
            self.status.setText(f"⚠ {error}")
            return
        ip, user, pw, port = self._creds()
        self.cam["ctrl_user"], self.cam["ctrl_password"] = user, pw
        if port != camctl.PORT:
            self.cam["ctrl_port"] = port
        else:
            self.cam.pop("ctrl_port", None)
        self.cam["cam_lock"] = {"fps": dict(LOCK["fps"]), "low_lux": False}
        self.cam.pop("light", None)
        if hasattr(self.parent(), "save"):
            self.parent().save()
        got = ", ".join(f"{s['label']} {s['fps']} fps" for s in result["streams"])
        self.status.setText(f"✔ Desbloqueada: {got}. Queda guardado en la cámara y The Watcher lo vuelve a "
                            "aplicar si se restablece de fábrica.")
        QTimer.singleShot(1500, self.accept)
