"""«Desbloquear FPS»: busca los FPS más altos que cada cámara sostiene de verdad, sin caídas, y los mantiene.

- unlock(): pide a la cámara el máximo (30 NTSC / 25 PAL), mide lo que llega por RTSP de cada stream (uno y
  después el otro, por las marcas de tiempo de la cámara: cuenta también los cuadros que tira por el Wi-Fi) y baja de a un
  escalón hasta que lo pedido llega entero y parejo. Apaga el modo poca luz, que baja los FPS de noche.
- Guardian: al rato de abrir y cada 10 minutos revisa las cámaras desbloqueadas y vuelve a aplicar FPS, modo poca
  luz y luz si la cámara volvió a sus valores de fábrica (restablecimiento). Si la contraseña dejó de servir no
  reintenta (la cámara bloquea el usuario tras varios intentos fallidos) hasta que se carguen datos nuevos."""
import threading
import time

import av

from qt import pyqtSignal, QObject, QTimer

import camctl
from stream_manager import QUALITY_MAIN, QUALITY_SUB, build_url

STEPS = (30, 25, 20, 15, 12, 10, 8, 6)
SETTLE_S = 6.0            # la cámara tarda unos segundos en aplicar los FPS nuevos
MEASURE_S = 12.0
FIRST_CHECK_MS = 30_000
CHECK_EVERY_MS = 10 * 60_000


def measure(url, secs=MEASURE_S):
    """(fps, hueco_máx_s) de un stream, según las marcas de tiempo que pone la cámara."""
    c = av.open(url, options={"rtsp_transport": "tcp"}, timeout=(10, 10))
    try:
        v = c.streams.video[0]
        pts, t0 = [], time.monotonic()
        for pk in c.demux(v):
            if pk.pts is not None:
                pts.append(float(pk.pts * v.time_base))
            if time.monotonic() - t0 > secs:
                break
    finally:
        c.close()
    pts.sort()
    if len(pts) < 10 or pts[-1] <= pts[0]:
        raise camctl.CamError("La cámara casi no mandó video")
    return (len(pts) - 1) / (pts[-1] - pts[0]), max(b - a for a, b in zip(pts, pts[1:]))


def steady(fps, gap, target):
    """Llega lo pedido (±5 %) y nunca falta más de un instante (≈3 cuadros seguidos)."""
    return fps >= target * 0.95 and gap <= max(0.25, 3.5 / target)


def _measure_both(cam, template, secs):
    """Mide un stream y después el otro: The Watcher usa uno por cámara a la vez (el que muestra es el que graba),
    así que medirlos juntos castigaría al Wi-Fi con una carga que nunca tiene."""
    out, errs = {}, []
    for quality in (QUALITY_SUB, QUALITY_MAIN):
        try:
            out[quality] = measure(build_url(cam, quality, template), secs)
        except Exception as e:                     # red, RTSP o PyAV: cuenta como «no se pudo medir»
            errs.append(str(e) or type(e).__name__)
    return out, errs


def unlock(cam, user, password, port, template, log=print, cancel=None):
    """Deja la cámara en los FPS más altos que sostiene parejos. Devuelve {"fps": n, "measured": {...}}."""
    host = str(cam.get("ip", ""))
    top = camctl.read_fps(host, user, password, port)["max"]
    steps = [s for s in STEPS if s <= top]
    i = 0
    while i < len(steps):
        f = steps[i]
        if cancel is not None and cancel.is_set():
            raise camctl.CamError("Cancelado")
        log(f"Probando {f} fps…")
        camctl.write_fps(host, user, password, {"MainFormat": f, "ExtraFormat": f}, port, low_lux=False)
        time.sleep(SETTLE_S)
        got, errs = _measure_both(cam, template, MEASURE_S)
        if errs or len(got) < 2:
            log(f"   {f} fps: no se pudo medir ({errs[0] if errs else 'sin video'})")
            i += 1
            continue
        txt = ", ".join(f"{q} {fps:.1f} fps, hueco {gap * 1000:.0f} ms" for q, (fps, gap) in got.items())
        if all(steady(fps, gap, f) for fps, gap in got.values()):
            log(f"   {f} fps: estable ✔  ({txt})")
            return {"fps": f, "measured": got}
        log(f"   {f} fps: no lo sostiene  ({txt})")
        i += 1
        if all(gap <= max(0.25, 3.5 / fps) for fps, gap in got.values() if fps > 0):
            # llega parejo pero menos de lo pedido: es el tope del sensor; salta directo debajo de lo medido
            real = min(fps for fps, _ in got.values())
            while i < len(steps) - 1 and steps[i] > real * 1.02:
                i += 1
    raise camctl.CamError("La cámara no sostuvo ningún valor parejo (revisá la señal Wi-Fi de la cámara). "
                          "Quedó en el último probado.")


def profile(cam):
    """Lo que The Watcher mantiene en esta cámara (vacío si no hay nada)."""
    prof = dict(cam.get("cam_lock") or {})
    if cam.get("light"):
        prof["light"] = cam["light"]
    return prof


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
