"""Une la grabación continua y la alarma de sabotaje con la ventana: estado en la barra, «● REC» en cada
cámara, cartel de alarma (con foto y acceso al video) y sonido."""
import os
import subprocess
import sys
import tempfile
import threading
import time
import wave

from qt import (pyqtSignal, QApplication, QHBoxLayout, QImage, QLabel, QObject, QPainter, QPainterPath,
                QPushButton, QRectF, Qt, QTimer, QVBoxLayout, QWidget)

import config
import guard as G
import recorder as R
import theme

ALARM_RED = "#ff5c5c"


def open_path(path):
    """Abre un archivo o carpeta con el programa del sistema."""
    if not path or not os.path.exists(path):
        return False
    try:
        if sys.platform == "win32":
            os.startfile(path)                                   # noqa: S606 (archivo propio)
        else:
            subprocess.Popen(["xdg-open", path], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                             start_new_session=True)
        return True
    except Exception:
        return False


def _beep():
    """Tres pitidos, en otro hilo (no traba la ventana)."""
    def run():
        try:
            if sys.platform == "win32":
                import winsound
                for _ in range(3):
                    winsound.Beep(1400, 220)
                    time.sleep(0.12)
                return
            path = os.path.join(tempfile.gettempdir(), "thewatcher-alarma.wav")
            if not os.path.exists(path):
                import math
                rate = 16000
                frames = bytearray()
                for k in range(3):
                    for i in range(int(rate * 0.22)):
                        v = int(14000 * math.sin(2 * math.pi * 1400 * i / rate))
                        frames += v.to_bytes(2, "little", signed=True)
                    frames += bytes(int(rate * 0.12) * 2)
                with wave.open(path, "wb") as w:
                    w.setnchannels(1)
                    w.setsampwidth(2)
                    w.setframerate(rate)
                    w.writeframes(bytes(frames))
            for cmd in ("paplay", "aplay", "pw-play"):
                try:
                    subprocess.run([cmd, path], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=5)
                    return
                except (OSError, subprocess.SubprocessError):
                    continue
        except Exception:
            pass
    threading.Thread(target=run, daemon=True).start()


def init_defaults(cfg):
    """Primera vez: graba en Videos/TheWatcher con un límite prudente (30 % del disco, sin pasarse del libre)."""
    changed = False
    if not cfg.get("rec_dir"):
        cfg["rec_dir"] = R.default_dir()
        changed = True
        R.prepare_root(cfg["rec_dir"], create=True)
    if not cfg.get("rec_limit_gb"):
        total, free = R.disk(cfg["rec_dir"])
        if total:
            room = max(1.0, (free - R.reserve_for(total)) / R.GB)
            cfg["rec_limit_gb"] = round(max(1.0, min(total * 0.30 / R.GB, room * 0.8)), 1)
            changed = True
    return changed


class _Bridge(QObject):
    rec_status = pyqtSignal(str, str)                # id de cámara, texto
    alarm = pyqtSignal(str, str, object, float)      # id de cámara, tipo, foto (rgb) o None, hora


class AlarmToast(QWidget):
    """Cartel rojo redondeado arriba a la derecha. No se va solo: una alarma no se puede perder."""
    W, RADIUS = 340, 14

    def __init__(self, parent, on_video, on_list):
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setFixedWidth(self.W)
        self.setStyleSheet(
            f"QLabel {{ background: transparent; }} QLabel#title {{ color: white; font-weight: bold; }}"
            f"QLabel#text {{ color: {theme.TEXT}; }}"
            f"QPushButton#close {{ background: transparent; border: none; color: {theme.MUTED}; font-size: 15px;"
            f" padding: 0 6px; border-radius: 10px; }} QPushButton#close:hover {{ background: {theme.HOVER}; }}")
        self.title = QLabel("")
        self.title.setObjectName("title")
        self.text = QLabel("")
        self.text.setObjectName("text")
        self.text.setWordWrap(True)
        self.photo = QLabel()
        self.photo.setFixedSize(112, 63)
        self.video_btn = QPushButton("Ver video")
        self.list_btn = QPushButton("Alarmas")
        close = QPushButton("×")
        close.setObjectName("close")
        close.setCursor(Qt.CursorShape.PointingHandCursor)
        self.video_btn.clicked.connect(on_video)
        self.list_btn.clicked.connect(on_list)
        close.clicked.connect(self.hide)
        top = QHBoxLayout()
        top.addWidget(self.title, 1)
        top.addWidget(close, 0, Qt.AlignmentFlag.AlignTop)
        mid = QHBoxLayout()
        mid.addWidget(self.photo)
        mid.addWidget(self.text, 1)
        bottom = QHBoxLayout()
        bottom.addStretch(1)
        bottom.addWidget(self.list_btn)
        bottom.addWidget(self.video_btn)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 12, 12, 14)
        lay.setSpacing(6)
        lay.addLayout(top)
        lay.addLayout(mid)
        lay.addLayout(bottom)
        self.hide()

    def paintEvent(self, ev):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        path = QPainterPath()
        path.addRoundedRect(QRectF(self.rect()).adjusted(1, 1, -1, -1), self.RADIUS, self.RADIUS)
        p.fillPath(path, theme.qc(theme.PANEL, 250))
        pen = p.pen()
        pen.setColor(theme.qc(ALARM_RED))
        pen.setWidthF(2.0)
        p.setPen(pen)
        p.drawPath(path)

    def show_alarm(self, title, text, pixmap, has_video):
        self.title.setText(title)
        self.text.setText(text)
        if pixmap is not None and not pixmap.isNull():
            self.photo.setPixmap(pixmap.scaled(self.photo.size(), Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                                               Qt.TransformationMode.SmoothTransformation))
            self.photo.show()
        else:
            self.photo.hide()
        self.video_btn.setVisible(has_video)
        self.reposition()
        self.show()
        self.raise_()

    def reposition(self):
        par = self.parentWidget()
        if par is not None:
            self.adjustSize()
            self.move(par.width() - self.width() - 16, 52)


class Security(QObject):
    """Grabación + alarmas para la ventana principal `win` (usa win.cfg, win.widgets, win.save())."""

    def __init__(self, win):
        super().__init__(win)
        self.win = win
        self.b = _Bridge()
        self.b.rec_status.connect(self._on_rec_status)
        self.b.alarm.connect(self._on_alarm)
        self.rec = R.RecordingManager(lambda: self.win.cfg, self._rec_changed)
        self.last_event = None
        self.toast = AlarmToast(win, self._open_last_video, self._open_list)
        self.status_label = QLabel("")
        self.status_label.setCursor(Qt.CursorShape.PointingHandCursor)       # clic: Ajustes → Grabación
        self.status_label.mousePressEvent = lambda e: self.win.open_settings("grabacion")
        self.status_label.setStyleSheet(f"color: {theme.MUTED}; background: transparent; padding: 0 6px;")
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.refresh_status)
        self.timer.start(5000)

    # ---- arranque / cambios ----
    def start(self):
        if init_defaults(self.win.cfg):                # primera vez: carpeta y límite automáticos
            self.win.save()
        self.rec.apply()
        self.attach()
        self.refresh_status()

    def apply(self, restart=False):
        if restart:
            self.rec.restart()
        else:
            self.rec.apply()
        self.attach()
        self.refresh_status()

    def attach(self):
        """Pone (o saca) la alarma de sabotaje y el grabador en cada cámara visible."""
        cfg = self.win.cfg
        on = bool(cfg.get("guard_enabled", True))
        sens = cfg.get("guard_sens", "media")
        for w in self.win.widgets:
            wk = w.worker
            if on:
                if wk.guard is None:
                    wk.guard = G.Guard(lambda kind, w=w: self._alarm_from_thread(w, kind), sens)
                wk.guard.sensitivity = sens
            else:
                wk.guard = None
            wk.rec = self.rec.recs.get(w.cam.get("id"))   # graba lo que ya llega: sin segunda conexión
            if wk._idle():
                wk.set_paused(wk._paused, wk._light)      # en pausa sin alarma ni grabación: se cierra el stream
            rec, text = self.rec.status(w.cam.get("id"))
            w.set_rec_state(rec, text)

    def shutdown(self):
        self.timer.stop()
        for w in self.win.widgets:
            w.worker.guard = None
            w.worker.rec = None
        self.rec.shutdown()

    # ---- grabación ----
    def _rec_changed(self, cam_id, text):              # hilo de la grabación
        try:
            self.b.rec_status.emit(cam_id, text)
        except RuntimeError:
            pass

    def _on_rec_status(self, cam_id, text):
        for w in self.win.widgets:
            if w.cam.get("id") == cam_id:
                w.set_rec_state(text == "grabando", text)

    def recording(self, cam_id):
        return self.rec.status(cam_id)[0]

    def refresh_status(self):
        cfg = self.win.cfg
        st = self.rec.storage
        if not cfg.get("rec_enabled"):
            self.status_label.setText("REC apagado")
            self.status_label.setToolTip("La grabación continua está apagada (botón Grabación)")
            self.status_label.setStyleSheet(f"color: {theme.MUTED}; background: transparent; padding: 0 6px;")
            return
        n = sum(1 for r in self.rec.recs.values() if r.recording)
        limit = float(cfg.get("rec_limit_gb", 0) or 0)
        if not R.prepare_root(cfg.get("rec_dir") or ""):     # al instante, sin esperar al barrido
            txt, color = "⚠ Sin carpeta", ALARM_RED
            tip = "La carpeta de grabación no está disponible (¿se desconectó el disco?). Grabación → Elegir carpeta."
        else:
            txt = f"● REC {n}/{len(self.rec.recs)} · {st.used / R.GB:.1f}/{limit:.0f} GB"
            color = ALARM_RED if n else theme.MUTED
            tip = (f"Grabando {n} de {len(self.rec.recs)} cámaras · las grabaciones ocupan {st.used / R.GB:.1f} GB "
                   f"de {limit:.0f} GB (después se borra lo más viejo)")
        self.status_label.setText(txt)
        self.status_label.setToolTip(tip)
        self.fit_label()
        self.status_label.setStyleSheet(f"color: {color}; background: transparent; padding: 0 6px;")

    # ---- alarmas ----
    def _alarm_from_thread(self, w, kind):              # hilo de la cámara
        arr = None
        try:
            arr = w.worker.snapshot()
        except Exception:
            pass
        try:
            self.b.alarm.emit(w.cam.get("id", ""), kind, arr, time.time())
        except RuntimeError:
            pass

    def _alarm_dir(self):
        root = self.win.cfg.get("rec_dir") or ""
        base = root if R.prepare_root(root) else config.data_dir()
        return base

    def _on_alarm(self, cam_id, kind, arr, t):
        w = next((x for x in self.win.widgets if x.cam.get("id") == cam_id), None)
        name = w.cam.get("name", "Cámara") if w else "Cámara"
        base = self._alarm_dir()
        stamp = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(t))
        snap, pix = "", None
        if arr is not None:
            try:
                folder = os.path.join(base, "alarmas")
                os.makedirs(folder, exist_ok=True)
                snap = os.path.join(folder, f"{time.strftime('%Y-%m-%d_%H-%M-%S', time.localtime(t))}_"
                                            f"{R.safe_name(name)}_{kind}.jpg")
                h, wd, _ = arr.shape
                img = QImage(arr.data, wd, h, 3 * wd, QImage.Format.Format_RGB888).copy()
                if not img.save(snap, "JPG", 88):
                    snap = ""
                from qt import QPixmap
                pix = QPixmap.fromImage(img)
            except Exception:
                snap = ""
        video = self.rec.current_file(cam_id) or ""
        offset = 0
        r = self.rec.recs.get(cam_id)
        if video and r is not None and getattr(r, "file_t0", 0):
            offset = max(0, int(t - r.file_t0))
        event = {"t": stamp, "cam": name, "cam_id": cam_id, "kind": kind, "text": G.KINDS.get(kind, kind),
                 "file": video, "offset": offset, "snap": snap}
        R.add_event(base, event)
        self.last_event = event
        if w is not None:
            w.flash_alarm()
        where = f" · en el video a los {offset // 60}:{offset % 60:02d}" if video else ""
        self.toast.show_alarm(f"⚠ Alarma · {name}", f"{event['text']}\n{stamp}{where}", pix, bool(video))
        if self.win.cfg.get("guard_sound", True):
            _beep()
        try:
            QApplication.alert(self.win)                 # titila en la barra de tareas
        except Exception:
            pass

    # ---- reproductor propio (proceso aparte) ----
    def play(self, path="", start=0.0):
        import player
        root = self.win.cfg.get("rec_dir") or R.default_dir()
        return player.launch(path, start, root, self._alarm_dir())

    def play_event(self, e):
        """Abre el video de una alarma unos segundos antes del momento en que saltó."""
        import player
        f = (e or {}).get("file")
        if not f or not os.path.exists(f):
            return False
        try:
            offset = float(e.get("offset", 0))
        except (TypeError, ValueError):
            offset = 0.0
        return self.play(f, max(0.0, offset - player.PREROLL))

    def play_camera(self, cam):
        """La grabación más reciente de esa cámara (o la lista, si todavía no hay)."""
        import player
        root = self.win.cfg.get("rec_dir") or R.default_dir()
        files = player.files_in(os.path.join(root, R.safe_name(cam.get("name"))))
        return self.play(files[-1] if files else "")

    def _open_last_video(self):
        e = self.last_event or {}
        self.play_event(e) or open_path(e.get("snap"))

    def _open_list(self):
        self.win.open_settings("alarmas")

    def events(self):
        return list(reversed(R.read_events(self._alarm_dir())))

    def reposition(self):
        if self.toast.isVisible():
            self.toast.reposition()
        self.fit_label()

    def fit_label(self):
        """Si la barra no alcanza (ventana angosta), el estado «● REC» se esconde para no apretar los botones."""
        bar, lab = self.win.toolbar, self.status_label
        need = bar.layout().sizeHint().width()
        if not lab.isVisibleTo(bar):
            need += lab.sizeHint().width() + bar.layout().spacing()
        lab.setVisible(need <= bar.width())
