"""Guardián de FPS: «Desbloquear FPS» deja la cámara a 15 fps fijos (sin modo poca luz) y eso queda guardado en la
cámara; un restablecimiento de fábrica lo borra. Al rato de abrir y cada 10 minutos se revisan las cámaras
desbloqueadas y, si la cámara volvió a sus valores de fábrica, se vuelve a aplicar. Si la contraseña dejó de servir
no se reintenta (la cámara bloquea el usuario tras varios intentos fallidos) hasta que se carguen datos nuevos."""
import threading

from qt import pyqtSignal, QObject, QTimer

import camctl

FIRST_CHECK_MS = 30_000
CHECK_EVERY_MS = 10 * 60_000


def profile(cam):
    """Lo que The Watcher mantiene en esta cámara (vacío si no hay nada)."""
    return dict(cam.get("cam_lock") or {})


class _Bridge(QObject):
    fixed = pyqtSignal(str, object)        # (nombre de la cámara, lista de lo corregido)
    auth = pyqtSignal(str)                 # la contraseña de control ya no sirve


class Guardian(QObject):
    """Vuelve a aplicar los ajustes guardados de cada cámara si se perdieron (p. ej. restablecimiento)."""

    def __init__(self, window):
        super().__init__(window)
        self.win = window
        self._bad = set()                  # (ip, usuario, contraseña) que la cámara rechazó: no se reintentan
        self._busy = False
        self.bridge = _Bridge()
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.check)

    def start(self):
        QTimer.singleShot(FIRST_CHECK_MS, self.check)
        self.timer.start(CHECK_EVERY_MS)

    def jobs(self):
        out = []
        for cam in self.win.cfg.get("cameras", []):
            prof = profile(cam)
            pw = cam.get("ctrl_password")
            key = (cam.get("ip"), cam.get("ctrl_user") or cam.get("user", ""), pw)
            if prof and pw and key not in self._bad:
                out.append((cam.get("name", "Cámara"), key, int(cam.get("ctrl_port", camctl.PORT)), prof))
        return out

    def check(self):
        jobs = self.jobs()
        if self._busy or not jobs:
            return
        self._busy = True

        def work():
            try:
                for name, key, port, prof in jobs:
                    ip, user, pw = key
                    try:
                        fixed = camctl.enforce(ip, user, pw, prof, port)
                    except camctl.CamError as e:
                        if "contraseña" in str(e) or "rechazó el acceso" in str(e):
                            self._bad.add(key)
                            self.bridge.auth.emit(name)
                        continue                   # sin red o apagada: se reintenta en el próximo chequeo
                    except Exception:
                        continue
                    if fixed:
                        self.bridge.fixed.emit(name, fixed)
            finally:
                self._busy = False
        threading.Thread(target=work, daemon=True).start()
