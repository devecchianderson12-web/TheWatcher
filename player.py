"""Reproductor propio de las grabaciones (.mkv de la grabación continua y de las alarmas).

Corre en un PROCESO APARTE con prioridad baja: aunque se reproduzca un video HD a 4x, la vista en vivo y el
sistema no se traban (y si el reproductor fallara, el programa sigue). Controles tipo YouTube: reproducir/pausa,
línea de tiempo con vista previa y marcas de alarma, ±10 s, velocidad hasta 4x (con sonido), calidad, volumen,
pantalla completa, cuadro a cuadro, foto, video anterior/siguiente de la cámara y reproducción continua.

Liviano: decodifica con 2 hilos (o con la placa de video), convierte solo los cuadros que se van a ver (como
mucho 30 por segundo, aunque vaya a 4x) y al tamaño de la ventana («Calidad: Automática»)."""
import collections
import json
import math
import os
import subprocess
import sys
import threading
import time

import av
import numpy as np

from qt import (QAbstractButton, QApplication, QColor, QEvent, QHBoxLayout, QImage, QLabel, QLinearGradient, QMenu,
                QPainter, QPainterPath, QPen, QPoint, QPointF, QPushButton, QRectF, QSlider, Qt, QTimer, QTreeWidget,
                QTreeWidgetItem, QVBoxLayout, QWidget, event_pos, qexec)

import config
import recorder as R
import theme

try:
    from av.codec.hwaccel import HWAccel, hwdevices_available
except Exception:  # PyAV sin soporte de hwaccel
    HWAccel = None

SPEEDS = (0.25, 0.5, 0.75, 1.0, 1.25, 1.5, 1.75, 2.0, 2.5, 3.0, 4.0)
QUALITIES = ((0, "Automática"), (-1, "Original"), (1080, "1080p"), (720, "720p"), (480, "480p"), (360, "360p"))
MAX_FPS = 30                  # cuadros por segundo que se muestran como mucho (a 4x se saltean los demás)
PREROLL = 5                   # una alarma se abre unos segundos antes, para ver qué pasó
LIVE_AGE = 15                 # un archivo modificado hace menos que esto se está grabando todavía
PREFS = "reproductor.json"    # preferencias propias (config.json lo escribe solo la ventana principal)

_proc = None


# ======================================================================================= lanzador (programa)
def launch(path="", start=0.0, root="", events=""):
    """Abre el reproductor en un proceso aparte (uno solo: si ya había uno abierto, lo reemplaza)."""
    global _proc
    if _proc is not None and _proc.poll() is None:
        try:
            _proc.terminate()
        except Exception:
            pass
    if getattr(sys, "frozen", False):
        cmd = [sys.executable]
    else:
        cmd = [sys.executable, os.path.join(os.path.dirname(os.path.abspath(__file__)), "main.py")]
    cmd += ["--play", path or "", "--start", f"{max(0.0, float(start)):.2f}", "--root", root or "",
            "--events", events or ""]
    kw = {"stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL, "stdin": subprocess.DEVNULL}
    if sys.platform == "win32":
        kw["creationflags"] = 0x00004000          # BELOW_NORMAL_PRIORITY_CLASS: la vista en vivo tiene prioridad
    else:
        kw["start_new_session"] = True
    try:
        _proc = subprocess.Popen(cmd, **kw)
        return True
    except Exception:
        _proc = None
        return False


def fmt_time(t):
    t = max(0, int(t))
    h, m, s = t // 3600, t % 3600 // 60, t % 60
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


def file_start(path):
    """Fecha y hora de inicio de una grabación según su carpeta y nombre (<cámara>/AAAA-MM-DD/HH-MM-SS.mkv)."""
    try:
        day = os.path.basename(os.path.dirname(path))
        hms = os.path.splitext(os.path.basename(path))[0].split("_")[0]
        return time.mktime(time.strptime(f"{day} {hms}", "%Y-%m-%d %H-%M-%S"))
    except (ValueError, OverflowError):
        return None


def _norm(path):
    return os.path.normcase(os.path.abspath(path or ""))


def camera_files(path):
    """Todas las grabaciones de la misma cámara que ese archivo, de la más vieja a la más nueva."""
    return files_in(os.path.dirname(os.path.dirname(path)))


def files_in(cam_dir):
    """Las grabaciones de la carpeta de una cámara, de la más vieja a la más nueva."""
    out = []
    try:
        for d in sorted(os.scandir(cam_dir), key=lambda e: e.name):
            if d.is_dir():
                out += sorted((f.path for f in os.scandir(d.path) if f.is_file() and f.name.endswith(".mkv")),
                              key=lambda p: (os.path.basename(p).split("_")[0], len(p), p))
    except OSError:
        pass
    return out


def to_qimage(arr):
    """(QImage, ndarray) sin copiar; el ndarray tiene que seguir vivo mientras se use la imagen."""
    arr = np.ascontiguousarray(arr)
    h, w = arr.shape[:2]
    return QImage(arr.data, w, h, 3 * w, QImage.Format.Format_RGB888), arr


def _pick_hw():
    if HWAccel is None:
        return None
    try:
        available = set(hwdevices_available())
    except Exception:
        return None
    for name in ("d3d11va", "dxva2", "videotoolbox", "vaapi", "cuda"):
        if name in available:
            return name
    return None


# ================================================================================================ sonido
class _WaveOut:
    """Salida de audio de Windows (waveOut, sin librerías extra)."""

    def __init__(self, rate):
        import ctypes
        from ctypes import wintypes
        self.ct = ctypes
        self.winmm = ctypes.windll.winmm

        class WAVEFORMATEX(ctypes.Structure):
            _fields_ = [("wFormatTag", wintypes.WORD), ("nChannels", wintypes.WORD),
                        ("nSamplesPerSec", wintypes.DWORD), ("nAvgBytesPerSec", wintypes.DWORD),
                        ("nBlockAlign", wintypes.WORD), ("wBitsPerSample", wintypes.WORD), ("cbSize", wintypes.WORD)]

        class WAVEHDR(ctypes.Structure):
            _fields_ = [("lpData", ctypes.c_void_p), ("dwBufferLength", wintypes.DWORD),
                        ("dwBytesRecorded", wintypes.DWORD), ("dwUser", ctypes.c_void_p),
                        ("dwFlags", wintypes.DWORD), ("dwLoops", wintypes.DWORD),
                        ("lpNext", ctypes.c_void_p), ("reserved", ctypes.c_void_p)]
        self.WAVEHDR = WAVEHDR
        fmt = WAVEFORMATEX(1, 1, rate, rate * 2, 2, 16, 0)
        self.h = ctypes.c_void_p()
        if self.winmm.waveOutOpen(ctypes.byref(self.h), 0xFFFFFFFF, ctypes.byref(fmt), 0, 0, 0) != 0:
            raise OSError("waveOutOpen")
        self.pending = []

    def write(self, data):
        self._reap()
        buf = self.ct.create_string_buffer(data, len(data))
        hdr = self.WAVEHDR()
        hdr.lpData = self.ct.cast(buf, self.ct.c_void_p)
        hdr.dwBufferLength = len(data)
        size = self.ct.sizeof(hdr)
        self.winmm.waveOutPrepareHeader(self.h, self.ct.byref(hdr), size)
        self.winmm.waveOutWrite(self.h, self.ct.byref(hdr), size)
        self.pending.append((hdr, buf))

    def _reap(self):
        keep = []
        for hdr, buf in self.pending:
            if hdr.dwFlags & 1:                     # WHDR_DONE
                self.winmm.waveOutUnprepareHeader(self.h, self.ct.byref(hdr), self.ct.sizeof(hdr))
            else:
                keep.append((hdr, buf))
        self.pending = keep

    def reset(self):
        self.winmm.waveOutReset(self.h)             # corta lo que estaba sonando (pausa, salto)
        self._reap()

    def close(self):
        try:
            self.reset()
            self.winmm.waveOutClose(self.h)
        except Exception:
            pass


class _PipeOut:
    """Linux: el audio va a pacat / paplay / aplay (están en casi todas las distribuciones)."""

    def __init__(self, rate):
        import shutil
        for cmd in (["pacat", "--raw", "--format=s16le", f"--rate={rate}", "--channels=1", "--latency-msec=120"],
                    ["paplay", "--raw", "--format=s16le", f"--rate={rate}", "--channels=1"],
                    ["aplay", "-q", "-t", "raw", "-f", "S16_LE", "-r", str(rate), "-c", "1"]):
            if shutil.which(cmd[0]):
                self.cmd = cmd
                break
        else:
            raise OSError("sin salida de audio")
        self.p = None

    def write(self, data):
        if self.p is None or self.p.poll() is not None:
            self.p = subprocess.Popen(self.cmd, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                                      stderr=subprocess.DEVNULL)
            os.set_blocking(self.p.stdin.fileno(), False)
        try:
            self.p.stdin.write(data)
            self.p.stdin.flush()
        except (BlockingIOError, BrokenPipeError, OSError, ValueError):
            pass

    def reset(self):
        if self.p is not None:
            try:
                self.p.kill()
            except Exception:
                pass
            self.p = None

    def close(self):
        self.reset()


def audio_out(rate):
    try:
        return _WaveOut(rate) if sys.platform == "win32" else _PipeOut(rate)
    except Exception:
        return None


class _Tempo:
    """Cambia la velocidad del sonido sin cambiarle el tono (filtro atempo de FFmpeg)."""

    def __init__(self, rate, speed):
        import fractions
        import av.filter
        self.rate, self.n = rate, 0
        self.tb = fractions.Fraction(1, rate)
        g = av.filter.Graph()
        last = g.add("abuffer", sample_rate=str(rate), sample_fmt="s16", channel_layout="mono",
                     time_base=f"1/{rate}")
        steps, s = [], speed
        while s > 2.0:                               # atempo acepta 0.5–2: 4x = 2x · 2x
            steps.append(2.0)
            s /= 2.0
        while s < 0.5:
            steps.append(0.5)
            s /= 0.5
        steps.append(s)
        for st in steps:
            node = g.add("atempo", f"{st:.6f}")
            last.link_to(node)
            last = node
        sink = g.add("abuffersink")
        last.link_to(sink)
        g.configure()
        self.g = g

    def process(self, arr):
        fr = av.AudioFrame.from_ndarray(arr.reshape(1, -1), format="s16", layout="mono")
        fr.sample_rate, fr.pts, fr.time_base = self.rate, self.n, self.tb
        self.n += arr.size
        self.g.push(fr)
        out = []
        while True:
            try:
                f = self.g.pull()
            except Exception:                        # no hay más por ahora
                break
            out.append(f.to_ndarray().reshape(-1).astype(np.int16))
        return np.concatenate(out) if out else None


# ============================================================================================ decodificador
class Decoder(threading.Thread):
    """Lee y decodifica en su hilo. Deja los cuadros listos (ya del tamaño a mostrar) en una cola corta."""
    QMAX = 6

    def __init__(self, path, hw=False):
        super().__init__(daemon=True)
        self.path, self.hw = path, hw
        self.cv = threading.Condition()
        self.frames = collections.deque()           # (gen, t, QImage, ndarray)
        self.audio = collections.deque()            # (gen, t, int16 ndarray)
        self.gen = 0                                # número del último salto pedido
        self._seek = None
        self.height = 0                             # alto de salida (0 = el de la fuente)
        self.speed = 1.0
        self.halt = False
        self.eof = False
        self.error = ""
        self.duration = 0.0
        self.size = (0, 0)
        self.fps = 15.0
        self.rate = 0                               # muestras por segundo del sonido (0 = sin sonido)
        self.live = False                           # el archivo se está grabando todavía
        self.t0 = 0.0
        self.ready = threading.Event()

    # ---- pedidos desde la ventana ----
    def request_seek(self, t):
        with self.cv:
            self.gen += 1
            self._seek = (max(0.0, t), self.gen)
            self.frames.clear()
            self.audio.clear()
            self.eof = False
            self.cv.notify_all()
            return self.gen

    def take(self):
        with self.cv:
            item = self.frames.popleft() if self.frames else None
            self.cv.notify_all()
            return item

    def peek(self):
        with self.cv:
            return self.frames[0] if self.frames else None

    def stop(self):
        with self.cv:
            self.halt = True
            self.cv.notify_all()

    # ---- hilo ----
    def _open(self):
        kw = {}
        hw = _pick_hw() if self.hw else None
        if hw:
            kw["hwaccel"] = HWAccel(device_type=hw, allow_software_fallback=True)
        try:
            c = av.open(self.path, **kw)
        except TypeError:
            c = av.open(self.path)
        vs = c.streams.video[0]
        try:
            vs.thread_type = "AUTO"
            vs.codec_context.thread_count = 2       # no se adueña de todos los núcleos
        except Exception:
            pass
        aus = c.streams.audio[0] if c.streams.audio else None
        return c, vs, aus

    def _size(self):
        try:
            return os.path.getsize(self.path)
        except OSError:
            return 0

    def _age(self):
        try:
            return time.time() - os.path.getmtime(self.path)
        except OSError:
            return 1e9

    def _scan_duration(self):
        """Duración real recorriendo los paquetes (rápido, sin decodificar): sirve también para el archivo que
        se está grabando, que todavía no tiene la duración escrita."""
        try:
            c = av.open(self.path)
            vs = c.streams.video[0]
            last = 0
            for pk in c.demux(vs):
                if pk.pts is not None and pk.pts > last:
                    last = pk.pts
                if self.halt:
                    break
            c.close()
            d = float(last * vs.time_base) - self.t0
            if d > 0:
                self.duration = max(d, self.duration if self.live else 0.0)
        except Exception:
            pass

    def run(self):
        try:
            c, vs, aus = self._open()
        except Exception as e:
            self.error = f"No se pudo abrir el video ({type(e).__name__})."
            self.ready.set()
            return
        cc = vs.codec_context
        self.size = (cc.width or 0, cc.height or 0)
        try:
            self.fps = float(vs.average_rate or vs.guessed_rate or 15) or 15.0
        except Exception:
            self.fps = 15.0
        self.t0 = (c.start_time or 0) / 1e6
        self.duration = (c.duration or 0) / 1e6
        self.live = self._age() < LIVE_AGE
        resampler = None
        if aus is not None:
            try:
                self.rate = int(aus.codec_context.sample_rate or 8000)
                resampler = av.AudioResampler(format="s16", layout="mono", rate=self.rate)
            except Exception:
                aus, self.rate = None, 0
        threading.Thread(target=self._scan_duration, daemon=True).start()
        self.ready.set()
        size_open = self._size()
        skip_until, active, last_conv, last_t, tempo = 0.0, 0, -1e9, 0.0, None
        streams = [vs] + ([aus] if aus is not None else [])
        it = c.demux(*streams)
        while True:
            with self.cv:
                if self.halt:
                    break
                req, self._seek = self._seek, None
            if req is not None:                                 # salto: desde el cuadro clave anterior,
                t, active = req                                 # descartando hasta llegar al momento pedido
                try:
                    c.seek(int((t + self.t0) / vs.time_base), stream=vs, backward=True, any_frame=False)
                except Exception:
                    pass
                it = c.demux(*streams)
                skip_until, last_conv, tempo = t - 1e-3, -1e9, None
                if resampler is not None:
                    resampler = av.AudioResampler(format="s16", layout="mono", rate=self.rate)
            try:
                pkt = next(it)
            except StopIteration:
                grew = False
                with self.cv:
                    self.eof = True
                    self.cv.notify_all()
                    while not self.halt and self._seek is None:
                        if self.live:
                            if self._size() > size_open:
                                grew = True                     # se sigue grabando: hay más video
                                break
                            if self._age() > LIVE_AGE:
                                self.live = False               # terminó ese archivo (empezó el siguiente)
                        self.cv.wait(1.0)
                    if self.halt:
                        break
                    if grew:
                        self.eof = False
                if grew:                                        # se reabre y se sigue justo donde estaba
                    try:
                        c.close()
                        c, vs, new_aus = self._open()
                        aus = new_aus if aus is not None else None
                        streams = [vs] + ([aus] if aus is not None else [])
                        size_open = self._size()
                        c.seek(int((last_t + self.t0) / vs.time_base), stream=vs, backward=True)
                        it = c.demux(*streams)
                        skip_until = last_t + 1e-3
                    except Exception:
                        time.sleep(0.5)
                continue
            except Exception:
                continue                                        # paquete dañado (p. ej. corte de luz): se sigue
            try:
                decoded = pkt.decode()
            except Exception:
                continue
            for fr in decoded:
                if fr.pts is None:
                    continue
                t = float(fr.pts * fr.time_base) - self.t0
                if pkt.stream is vs:
                    last_t = max(last_t, t)
                    if t > self.duration:
                        self.duration = t
                    if t < skip_until:
                        continue
                    if t - last_conv < self.speed / MAX_FPS - 1e-3:   # a velocidad alta se saltean cuadros
                        continue
                    last_conv = t
                    item = self._convert(fr, active, t)
                    if item is None:
                        continue
                    with self.cv:
                        while len(self.frames) >= self.QMAX and not self.halt and self._seek is None:
                            self.cv.wait(0.2)
                        if self.halt or self._seek is not None:
                            break
                        self.frames.append(item)
                else:
                    if t < skip_until or resampler is None:
                        continue
                    try:
                        chunks = [f.to_ndarray().reshape(-1).astype(np.int16) for f in resampler.resample(fr)]
                    except Exception:
                        continue
                    data = np.concatenate(chunks) if chunks else None
                    sp = self.speed
                    if data is not None and sp != 1.0:
                        try:
                            if tempo is None or tempo[0] != sp:
                                tempo = (sp, _Tempo(self.rate, sp))
                            data = tempo[1].process(data)
                        except Exception:
                            data = None                         # sin el filtro: a otra velocidad va sin sonido
                    if data is not None and data.size:
                        with self.cv:
                            self.audio.append((active, t, data))
        try:
            c.close()
        except Exception:
            pass

    def _convert(self, fr, gen, t):
        sw, sh = fr.width, fr.height
        if not sw or not sh:
            return None
        h = min(self.height or sh, sh)
        w = max(2, int(round(sw * h / sh / 2)) * 2)
        try:
            arr = fr.to_ndarray(width=w, height=h, format="rgb24")
        except Exception:
            return None
        img, arr = to_qimage(arr)
        return gen, t, img, arr


class Thumbs(threading.Thread):
    """Vista previa al pasar el mouse por la línea de tiempo (el cuadro clave más cercano, en chiquito)."""

    def __init__(self, path, width=176):
        super().__init__(daemon=True)
        self.path, self.width = path, width
        self.cv = threading.Condition()
        self.want = None
        self.cache = {}
        self.result = None                          # (t pedido, QImage)
        self.halt = False

    def ask(self, t):
        img = self.cache.get(round(t))
        if img is not None:
            self.result = (t, img)
            return
        with self.cv:
            self.want = t
            self.cv.notify_all()

    def stop(self):
        with self.cv:
            self.halt = True
            self.cv.notify_all()

    def run(self):
        try:
            c = av.open(self.path)
            vs = c.streams.video[0]
            t0 = (c.start_time or 0) / 1e6
        except Exception:
            return
        while True:
            with self.cv:
                while self.want is None and not self.halt:
                    self.cv.wait()
                if self.halt:
                    break
                t, self.want = self.want, None
            try:
                c.seek(int((t + t0) / vs.time_base), stream=vs, backward=True, any_frame=False)
                for fr in c.decode(vs):
                    w = self.width
                    h = max(2, int(round(fr.height * w / max(1, fr.width) / 2)) * 2)
                    arr = fr.to_ndarray(width=w, height=h, format="rgb24")
                    img = to_qimage(arr)[0].copy()
                    if len(self.cache) > 400:
                        self.cache.clear()
                    self.cache[round(t)] = img
                    self.result = (t, img)
                    break
            except Exception:
                pass
        try:
            c.close()
        except Exception:
            pass


# ============================================================================================== interfaz
def draw_icon(p, kind, r, color):
    """Íconos vectoriales dibujados en un cuadrado r×r (sin archivos)."""
    s = r / 24.0

    def P(x, y):
        return QPointF(x * s, y * s)
    pen = QPen(color, max(1.6, 2.0 * s))
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
    fill = QPainterPath()
    if kind == "play":
        fill.moveTo(P(8, 5))
        fill.lineTo(P(19, 12))
        fill.lineTo(P(8, 19))
        fill.closeSubpath()
    elif kind == "pause":
        fill.addRoundedRect(QRectF(P(6.5, 5), P(10.5, 19)), 1.2 * s, 1.2 * s)
        fill.addRoundedRect(QRectF(P(13.5, 5), P(17.5, 19)), 1.2 * s, 1.2 * s)
    elif kind == "next":
        fill.moveTo(P(6, 6))
        fill.lineTo(P(15, 12))
        fill.lineTo(P(6, 18))
        fill.closeSubpath()
        fill.addRect(QRectF(P(16, 6), P(18.5, 18)))
    elif kind == "prev":
        fill.moveTo(P(18, 6))
        fill.lineTo(P(9, 12))
        fill.lineTo(P(18, 18))
        fill.closeSubpath()
        fill.addRect(QRectF(P(5.5, 6), P(8, 18)))
    elif kind in ("vol1", "vol2", "mute"):
        fill.moveTo(P(4, 9.5))
        fill.lineTo(P(8, 9.5))
        fill.lineTo(P(12.5, 5.5))
        fill.lineTo(P(12.5, 18.5))
        fill.lineTo(P(8, 14.5))
        fill.lineTo(P(4, 14.5))
        fill.closeSubpath()
    elif kind == "gear":
        c, ro, ri, n = 12, 9.5, 7.3, 8
        for i in range(n * 4):
            ang = (i / (n * 4)) * 2 * math.pi - math.pi / 2
            rr = ro if i % 4 in (1, 2) else ri
            pt = P(c + rr * math.cos(ang), c + rr * math.sin(ang))
            if i == 0:
                fill.moveTo(pt)
            else:
                fill.lineTo(pt)
        fill.closeSubpath()
        hole = QPainterPath()
        hole.addEllipse(P(c, c), 3.2 * s, 3.2 * s)
        fill = fill.subtracted(hole)
    if not fill.isEmpty():
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(color)
        p.drawPath(fill)
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.setPen(pen)
    if kind in ("vol1", "vol2"):
        p.drawArc(QRectF(P(9, 8.5), P(16, 15.5)), -50 * 16, 100 * 16)
    if kind == "vol2":
        p.drawArc(QRectF(P(8, 5), P(20, 19)), -55 * 16, 110 * 16)
    if kind == "mute":
        p.drawLine(P(15.5, 9.5), P(20.5, 14.5))
        p.drawLine(P(20.5, 9.5), P(15.5, 14.5))
    if kind in ("back10", "fwd10"):
        fwd = kind == "fwd10"
        rect = QRectF(P(3.5, 3.5), P(20.5, 20.5))
        if fwd:                                     # flecha circular con hueco arriba a la derecha
            p.drawArc(rect, 75 * 16, 285 * 16)
        else:                                       # ... o arriba a la izquierda
            p.drawArc(rect, 105 * 16, -285 * 16)
        d = 1 if fwd else -1
        p.drawLine(P(12, 3.5), P(12 - d * 2.8, 1.0))
        p.drawLine(P(12, 3.5), P(12 - d * 2.8, 6.0))
        f = p.font()
        f.setPixelSize(max(7, int(7.5 * s)))
        f.setBold(True)
        p.setFont(f)
        p.drawText(QRectF(P(0, 1.5), P(24, 25.5)), Qt.AlignmentFlag.AlignCenter, "10")
    if kind in ("full", "unfull"):
        for x, y in ((-1, -1), (1, -1), (1, 1), (-1, 1)):
            cx, cy = 12 + x * 8, 12 + y * 7               # esquina exterior
            if kind == "full":
                p.drawLine(P(cx, cy), P(cx - x * 4.5, cy))
                p.drawLine(P(cx, cy), P(cx, cy - y * 4))
            else:
                ix, iy = cx - x * 4.5, cy - y * 4         # esquina hacia adentro
                p.drawLine(P(ix, iy), P(cx, iy))
                p.drawLine(P(ix, iy), P(ix, cy))
    if kind == "list":
        for y in (6.5, 12, 17.5):
            p.drawLine(P(9, y), P(20, y))
            p.drawPoint(P(4.8, y))
    if kind == "shot":
        p.drawRoundedRect(QRectF(P(3, 7), P(21, 19.5)), 2.5 * s, 2.5 * s)
        p.drawLine(P(8.5, 7), P(10, 4.5))
        p.drawLine(P(10, 4.5), P(14, 4.5))
        p.drawLine(P(14, 4.5), P(15.5, 7))
        p.drawEllipse(P(12, 13.2), 3.4 * s, 3.4 * s)


class IconButton(QAbstractButton):
    """Botón redondo con ícono dibujado, del estilo de la app."""

    def __init__(self, kind, tip="", size=36):
        super().__init__()
        self.kind = kind
        self.setFixedSize(size, size)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setToolTip(tip)
        self._hover = False

    def set_kind(self, kind, tip=None):
        self.kind = kind
        if tip is not None:
            self.setToolTip(tip)
        self.update()

    def enterEvent(self, e):
        self._hover = True
        self.update()

    def leaveEvent(self, e):
        self._hover = False
        self.update()

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        r = min(self.width(), self.height())
        if (self._hover or self.isDown()) and self.isEnabled():
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(255, 255, 255, 46 if self.isDown() else 30))
            p.drawEllipse(QRectF(0, 0, r, r))
        icon = r * 0.62
        p.translate((self.width() - icon) / 2, (self.height() - icon) / 2)
        draw_icon(p, self.kind, icon, QColor("white") if self.isEnabled() else QColor(255, 255, 255, 90))


class SeekBar(QWidget):
    """Línea de tiempo: avance, marcas de alarma (rojas), vista previa al pasar el mouse y arrastre."""

    def __init__(self, player):
        super().__init__()
        self.pl = player
        self.setFixedHeight(22)
        self.setMouseTracking(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.hover_x = None
        self.dragging = False
        self.marks = []

    def _t_at(self, x):
        d = self.pl.duration()
        return max(0.0, min(d, (x - 6) / max(1, self.width() - 12) * d)) if d > 0 else 0.0

    def mousePressEvent(self, e):
        if e.button() == Qt.MouseButton.LeftButton:
            self.dragging = True
            self.pl.scrub(self._t_at(event_pos(e).x()), final=False)

    def mouseMoveEvent(self, e):
        x = event_pos(e).x()
        self.hover_x = x
        if self.dragging:
            self.pl.scrub(self._t_at(x), final=False)
        self.pl.hover_preview(self._t_at(x), self.mapTo(self.pl.stage, event_pos(e)).x())
        self.update()

    def mouseReleaseEvent(self, e):
        if self.dragging:
            self.dragging = False
            self.pl.scrub(self._t_at(event_pos(e).x()), final=True)

    def leaveEvent(self, e):
        self.hover_x = None
        self.pl.hover_preview(None, 0)
        self.update()

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        d = self.pl.duration()
        x0, w = 6, self.width() - 12
        big = self.hover_x is not None or self.dragging
        th = 6 if big else 4
        y = self.height() / 2 - th / 2
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(255, 255, 255, 60))
        p.drawRoundedRect(QRectF(x0, y, w, th), th / 2, th / 2)
        frac = min(1.0, self.pl.position() / d) if d > 0 else 0.0
        if self.hover_x is not None:
            hx = max(x0, min(x0 + w, self.hover_x))
            p.setBrush(QColor(255, 255, 255, 50))
            p.drawRoundedRect(QRectF(x0, y, hx - x0, th), th / 2, th / 2)
        p.setBrush(theme.qc(theme.ACCENT))
        p.drawRoundedRect(QRectF(x0, y, w * frac, th), th / 2, th / 2)
        if d > 0:
            p.setBrush(QColor("#ff5c5c"))
            for t in self.marks:
                if 0 <= t <= d:
                    mx = x0 + w * t / d
                    p.drawRoundedRect(QRectF(mx - 2, y - 2, 4, th + 4), 2, 2)
        if big:
            p.setBrush(QColor("white"))
            p.drawEllipse(QPointF(x0 + w * frac, self.height() / 2), 7, 7)


class Preview(QWidget):
    """Globito con la miniatura y el tiempo sobre la línea de tiempo."""

    def __init__(self, parent):
        super().__init__(parent)
        self.img, self.text = None, ""
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.hide()

    def set(self, img, text):
        self.img, self.text = img, text
        w = img.width() if img is not None else 64
        h = (img.height() if img is not None else 0) + 26
        self.setFixedSize(w + 8, h + 8)
        self.update()

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(theme.qc(theme.PANEL, 235))
        p.drawRoundedRect(QRectF(self.rect()), 10, 10)
        y = 4
        if self.img is not None:
            clip = QPainterPath()
            clip.addRoundedRect(QRectF(4, 4, self.img.width(), self.img.height()), 7, 7)
            p.save()
            p.setClipPath(clip)
            p.drawImage(4, 4, self.img)
            p.restore()
            y += self.img.height()
        p.setPen(QColor(theme.TEXT))
        p.drawText(QRectF(0, y, self.width(), 26), Qt.AlignmentFlag.AlignCenter, self.text)


class Bubble(QWidget):
    """Aviso breve arriba al centro («+10 s», «2x», «Volumen 60 %»), como en YouTube."""

    def __init__(self, parent):
        super().__init__(parent)
        self.text = ""
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.timer = QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.timeout.connect(self.hide)
        self.hide()

    def flash(self, text, ms=700):
        self.text = text
        fm = self.fontMetrics()
        par = self.parentWidget()
        lines = text.split("\n")
        w = max(fm.horizontalAdvance(x) for x in lines) + 40
        self.setFixedSize(min(w, par.width() - 20), fm.height() * len(lines) + 22)
        self.move((par.width() - self.width()) // 2, int(par.height() * 0.14))
        self.show()
        self.raise_()
        self.update()
        self.timer.start(ms)

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(0, 0, 0, 160))
        rad = min(self.height() / 2, 18)
        p.drawRoundedRect(QRectF(self.rect()), rad, rad)
        p.setPen(QColor("white"))
        p.drawText(QRectF(self.rect()), Qt.AlignmentFlag.AlignCenter, self.text)


class Stage(QWidget):
    """La imagen, ajustada a la ventana con su proporción."""

    def __init__(self, player):
        super().__init__()
        self.pl = player
        self.img, self.arr = None, None
        self.setMouseTracking(True)
        self.setMinimumSize(320, 200)
        self.click = QTimer(self)
        self.click.setSingleShot(True)
        self.click.timeout.connect(player.toggle_play)

    def show_frame(self, img, arr):
        self.img, self.arr = img, arr            # arr mantiene viva la memoria de la imagen
        self.update()

    def paintEvent(self, e):
        p = QPainter(self)
        p.fillRect(self.rect(), QColor("black"))
        if self.img is not None:
            iw, ih = self.img.width(), self.img.height()
            W, H = self.width(), self.height()
            s = min(W / iw, H / ih)
            w, h = iw * s, ih * s
            p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
            p.drawImage(QRectF((W - w) / 2, (H - h) / 2, w, h), self.img)
        else:
            p.setPen(QColor(theme.MUTED))
            p.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, self.pl.message or "")
        if self.pl.bar.isVisible():              # sombra suave detrás de los controles
            g = QLinearGradient(0, self.height() - 150, 0, self.height())
            g.setColorAt(0, QColor(0, 0, 0, 0))
            g.setColorAt(1, QColor(0, 0, 0, 170))
            p.fillRect(QRectF(0, self.height() - 150, self.width(), 150), g)
            g = QLinearGradient(0, 0, 0, 70)
            g.setColorAt(0, QColor(0, 0, 0, 140))
            g.setColorAt(1, QColor(0, 0, 0, 0))
            p.fillRect(QRectF(0, 0, self.width(), 70), g)

    def mousePressEvent(self, e):
        if e.button() == Qt.MouseButton.LeftButton:
            self.click.start(230)               # un clic: pausa; doble clic: pantalla completa

    def mouseDoubleClickEvent(self, e):
        if e.button() == Qt.MouseButton.LeftButton:
            self.click.stop()
            self.pl.toggle_full()

    def resizeEvent(self, e):
        self.pl.layout_overlays()


def _key_value(k):
    return int(getattr(k, "value", k))


class Player(QWidget):
    def __init__(self, path="", start=0.0, root="", events=""):
        super().__init__()
        self.cfg = config.load()
        self.root = root or self.cfg.get("rec_dir") or R.default_dir()
        self.events_root = events or self.root
        self.prefs = self._load_prefs()
        self.setWindowTitle("The Watcher · Reproductor")
        self.setMinimumSize(640, 400)
        self.setStyleSheet(
            "QWidget#bar { background: transparent; }"
            "QLabel#time { color: white; }"
            "QLabel#info { color: white; font-weight: bold; }"
            "QPushButton#chip { background: rgba(255,255,255,30); color: white; border: none; border-radius: 12px;"
            " padding: 4px 11px; font-weight: bold; }"
            "QPushButton#chip:hover { background: rgba(255,255,255,55); }"
            "QSlider#vol::groove:horizontal { height: 4px; background: rgba(255,255,255,70); border-radius: 2px; }"
            "QSlider#vol::sub-page:horizontal { background: white; border-radius: 2px; }"
            "QSlider#vol::handle:horizontal { background: white; width: 12px; margin: -4px 0; border-radius: 6px; }"
            f"QTreeWidget {{ background: {theme.PANEL}; border: none; color: {theme.TEXT}; outline: none;"
            f" padding: 6px; }}"
            "QTreeWidget::item { padding: 4px 2px; border-radius: 6px; }"
            f"QTreeWidget::item:selected {{ background: {theme.ACCENT_SOFT}; color: white; }}"
            f"QTreeWidget::item:hover {{ background: {theme.HOVER}; }}")

        self.dec, self.thumbs, self.audio = None, None, None
        self.path, self.message = "", ""
        self.t_start, self.cam_name = None, ""
        self.playing = False
        self.speed = 1.0
        self.volume = float(self.prefs.get("volume", 0.8))
        self.muted = bool(self.prefs.get("muted", False))
        self.quality = int(self.prefs.get("quality", 0))
        if self.quality not in dict(QUALITIES):
            self.quality = 0
        self.autoplay = bool(self.prefs.get("autoplay", True))
        self.cur_t = 0.0
        self.base_media, self.base_wall = 0.0, 0.0
        self.waiting = False                    # tras un salto: se espera el primer cuadro
        self.want_gen = 0
        self.ended = False
        self._last_seek = 0.0
        self._pending_scrub = None
        self._hover_t, self._hover_x = 0.0, 0

        self.stage = Stage(self)
        self.info = QLabel("", self.stage)
        self.info.setObjectName("info")
        self.bar = QWidget(self.stage)
        self.bar.setObjectName("bar")
        self.bar.setMouseTracking(True)
        self.bubble = Bubble(self.stage)
        self.preview = Preview(self.stage)
        self.seek = SeekBar(self)
        self.b_play = IconButton("play", "Reproducir (espacio / K)", 40)
        self.b_prev = IconButton("prev", "Video anterior de esta cámara (Shift+P)")
        self.b_back = IconButton("back10", "Atrasar 10 s (J)")
        self.b_fwd = IconButton("fwd10", "Adelantar 10 s (L)")
        self.b_next = IconButton("next", "Video siguiente de esta cámara (Shift+N)")
        self.b_vol = IconButton("vol2", "Silenciar (M)")
        self.vol = QSlider(Qt.Orientation.Horizontal)
        self.vol.setObjectName("vol")
        self.vol.setRange(0, 100)
        self.vol.setFixedWidth(84)
        self.vol.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.time = QLabel("0:00 / 0:00")
        self.time.setObjectName("time")
        self.b_speed = QPushButton("1x")
        self.b_speed.setObjectName("chip")
        self.b_speed.setToolTip("Velocidad (Shift + .  /  Shift + ,)")
        self.b_speed.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.b_speed.setCursor(Qt.CursorShape.PointingHandCursor)
        self.b_shot = IconButton("shot", "Guardar una foto de este momento (S)")
        self.b_list = IconButton("list", "Lista de grabaciones (G)")
        self.b_gear = IconButton("gear", "Velocidad, calidad y más")
        self.b_full = IconButton("full", "Pantalla completa (F)")
        row = QHBoxLayout()
        row.setContentsMargins(4, 0, 4, 0)
        row.setSpacing(2)
        for wdg in (self.b_play, self.b_prev, self.b_back, self.b_fwd, self.b_next, self.b_vol, self.vol):
            row.addWidget(wdg)
        row.addSpacing(12)
        row.addWidget(self.time)
        row.addStretch(1)
        for wdg in (self.b_speed, self.b_shot, self.b_list, self.b_gear, self.b_full):
            row.addWidget(wdg)
        bl = QVBoxLayout(self.bar)
        bl.setContentsMargins(10, 0, 10, 6)
        bl.setSpacing(0)
        bl.addWidget(self.seek)
        bl.addLayout(row)

        self.tree = QTreeWidget()
        self.tree.setHeaderHidden(True)
        self.tree.setFixedWidth(270)
        self.tree.setIndentation(14)
        self.tree.itemExpanded.connect(self._expand)
        self.tree.itemActivated.connect(self._tree_open)
        self.tree.itemClicked.connect(self._tree_open)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        lay.addWidget(self.stage, 1)
        lay.addWidget(self.tree)

        self.b_play.clicked.connect(self.toggle_play)
        self.b_back.clicked.connect(lambda: self.jump(-10))
        self.b_fwd.clicked.connect(lambda: self.jump(10))
        self.b_prev.clicked.connect(lambda: self.step_file(-1))
        self.b_next.clicked.connect(lambda: self.step_file(1))
        self.b_vol.clicked.connect(self.toggle_mute)
        self.vol.valueChanged.connect(lambda v: self.set_volume(v / 100, flash=False))
        self.b_speed.clicked.connect(lambda: self._menu(self.b_speed, "speed"))
        self.b_gear.clicked.connect(lambda: self._menu(self.b_gear, "all"))
        self.b_shot.clicked.connect(self.snapshot)
        self.b_list.clicked.connect(self.toggle_list)
        self.b_full.clicked.connect(self.toggle_full)

        self.tick = QTimer(self)
        self.tick.setTimerType(Qt.TimerType.PreciseTimer)
        self.tick.timeout.connect(self._tick)
        self.tick.start(8)
        self.hide_timer = QTimer(self)
        self.hide_timer.setSingleShot(True)
        self.hide_timer.timeout.connect(self._auto_hide)
        QApplication.instance().installEventFilter(self)
        self._sync_volume()
        self.tree.setVisible(bool(self.prefs.get("list", True)) or not path)
        self._fill_tree()
        geo = self.prefs.get("geometry")
        if isinstance(geo, list) and len(geo) == 4 and geo[2] >= 640 and geo[3] >= 400:
            self.setGeometry(*geo)
        else:
            self.resize(1180, 720)
        if path:
            self.open(path, start, play=True)
        else:
            self.message = "Elegí una grabación de la lista de la derecha"
        self._update_buttons()
        self._show_bar()

    # ---- preferencias ----
    @staticmethod
    def _prefs_path():
        return os.path.join(config.data_dir(), PREFS)

    def _load_prefs(self):
        try:
            with open(self._prefs_path(), encoding="utf-8") as f:
                d = json.load(f)
            return d if isinstance(d, dict) else {}
        except (OSError, ValueError):
            return {}

    def _save_prefs(self):
        g = self.normalGeometry() if self.isFullScreen() else self.geometry()
        self.prefs.update({"volume": round(self.volume, 2), "muted": self.muted, "quality": self.quality,
                           "autoplay": self.autoplay, "list": self.tree.isVisible(),
                           "geometry": [g.x(), g.y(), g.width(), g.height()]})
        try:
            with open(self._prefs_path(), "w", encoding="utf-8") as f:
                json.dump(self.prefs, f)
        except OSError:
            pass

    # ---- abrir ----
    def open(self, path, start=0.0, play=True):
        self._close_media()
        self.path = path
        self.ended = False
        self.cur_t = 0.0
        self.stage.show_frame(None, None)
        self.t_start, self.cam_name = None, ""
        if not path or not os.path.exists(path):
            self.message = "Ese video ya no existe (se borró por el límite de espacio)."
            self._update_buttons()
            self.stage.update()
            return
        self.message = "Abriendo…"
        self.dec = Decoder(path, bool(self.cfg.get("hwaccel")))
        self.dec.speed = self.speed
        self.dec.height = self._out_height()
        self.dec.start()
        self.dec.ready.wait(8)
        if self.dec.error:
            self.message = self.dec.error
            self.dec = None
            self._update_buttons()
            self.stage.update()
            return
        self.thumbs = Thumbs(path)
        self.thumbs.start()
        if self.dec.rate:
            self.audio = audio_out(self.dec.rate)
        self.cam_name = os.path.basename(os.path.dirname(os.path.dirname(path)))
        self.t_start = file_start(path)
        when = time.strftime("%d/%m/%Y %H:%M:%S", time.localtime(self.t_start)) if self.t_start else \
            os.path.basename(path)
        self.setWindowTitle(f"{self.cam_name} · {when} — The Watcher")
        self.seek.marks = self._alarm_marks(path)
        self.playing = play
        self.seek_to(start)
        self._select_in_tree(path)
        self._sync_volume()
        self._update_buttons()

    def _close_media(self):
        for obj in (self.dec, self.thumbs):
            if obj is not None:
                obj.stop()
        if self.audio is not None:
            self.audio.close()
        self.dec = self.thumbs = self.audio = None

    def _alarm_marks(self, path):
        marks, norm = [], _norm(path)
        for e in R.read_events(self.events_root, limit=2000):
            if e.get("file") and _norm(e["file"]) == norm:
                try:
                    marks.append(float(e.get("offset", 0)))
                except (TypeError, ValueError):
                    pass
        return marks

    # ---- reloj y cuadros ----
    def duration(self):
        return self.dec.duration if self.dec is not None else 0.0

    def position(self):
        return self.cur_t

    def _clock(self):
        if not self.playing or self.waiting:
            return self.base_media
        return self.base_media + (time.monotonic() - self.base_wall) * self.speed

    def _rebase(self, t):
        self.base_media, self.base_wall = t, time.monotonic()

    def _tick(self):
        if self._pending_scrub is not None and time.monotonic() - self._last_seek > 0.12:
            t, self._pending_scrub = self._pending_scrub, None
            self.seek_to(t)
        d = self.dec
        if d is None:
            return
        shown = None
        if self.waiting:                                    # primer cuadro después de un salto
            item = d.take()
            while item is not None and item[0] != self.want_gen:
                item = d.take()
            if item is not None:
                self.waiting = False
                shown = item
                self._rebase(item[1])
        elif self.playing:
            clock = self._clock()
            while True:
                head = d.peek()
                if head is None:
                    break
                if head[0] != self.want_gen:
                    d.take()
                    continue
                if head[1] > clock + 0.004:
                    break
                shown = d.take()
            if shown is None and not d.frames:
                if d.eof:
                    self._at_end()
                elif clock - self.cur_t > 0.35:          # el decodificador no llega: se espera, sin saltar
                    self._rebase(self.cur_t)
        if shown is not None:
            self.cur_t = shown[1]
            self.stage.show_frame(shown[2], shown[3])
            self.message = ""
        self._feed_audio()
        if self.thumbs is not None and self.thumbs.result is not None and self.preview.isVisible():
            t, img = self.thumbs.result
            self.thumbs.result = None
            if abs(t - self._hover_t) < 3:
                self.preview.set(img, fmt_time(self._hover_t))
                self._place_preview()
        self._refresh_time()

    def _feed_audio(self):
        d = self.dec
        if d is None:
            return
        clock = self._clock()
        out = []
        with d.cv:
            while d.audio and d.audio[0][0] != self.want_gen:
                d.audio.popleft()
            if self.playing and not self.waiting:
                while d.audio and d.audio[0][1] <= clock + 0.06:
                    a = d.audio.popleft()
                    if a[1] >= clock - 0.5:
                        out.append(a[2])
        if out and self.audio is not None and not self.muted and self.volume > 0:
            data = np.concatenate(out)
            if self.volume < 0.999:
                data = (data.astype(np.float32) * (self.volume ** 1.6)).astype(np.int16)
            try:
                self.audio.write(data.tobytes())
            except Exception:
                pass

    def _refresh_time(self):
        txt = f"{fmt_time(self.cur_t)} / {fmt_time(self.duration())}"
        if self.time.text() != txt:
            self.time.setText(txt)
        info = ""
        if self.t_start:
            info = f"{self.cam_name}   ·   {time.strftime('%d/%m/%Y   %H:%M:%S', time.localtime(self.t_start + self.cur_t))}"
            if self.dec is not None and self.dec.live:
                info += "   ·   ● se está grabando"
        if self.info.text() != info:
            self.info.setText(info)
            self.info.adjustSize()
        self.seek.update()

    def _at_end(self):
        if self.ended or (self.dec is not None and self.dec.live):
            return                                       # si se sigue grabando, el decodificador espera más
        self.ended = True
        nxt = self._neighbour(1)
        if self.autoplay and nxt:
            self.open(nxt, 0, play=True)
            self.bubble.flash("Siguiente video")
            return
        self.playing = False
        self._rebase(self.cur_t)
        self._update_buttons()
        self._show_bar()

    # ---- acciones ----
    def toggle_play(self):
        if self.dec is None:
            return
        if self.ended:
            self.ended = False
            self.playing = True
            self.seek_to(0)
        else:
            self.playing = not self.playing
            if not self.waiting:
                self._rebase(self.cur_t)
            if not self.playing and self.audio is not None:
                self.audio.reset()
        self._update_buttons()
        self.bubble.flash("▶" if self.playing else "❚❚", 450)
        self._show_bar()

    def seek_to(self, t):
        if self.dec is None:
            return
        d = self.duration()
        t = max(0.0, min(t, d - 0.05) if d > 0.05 else t)
        self.ended = False
        self.cur_t = t
        self._rebase(t)
        self.waiting = True
        if self.audio is not None:
            self.audio.reset()
        self.want_gen = self.dec.request_seek(t)
        self._last_seek = time.monotonic()

    def scrub(self, t, final):
        """Arrastre por la línea de tiempo: salta como mucho cada 120 ms (no satura el decodificador)."""
        self.cur_t = t
        if final or time.monotonic() - self._last_seek > 0.12:
            self._pending_scrub = None
            self.seek_to(t)
        else:
            self._pending_scrub = t
        self._show_bar()

    def jump(self, secs):
        if self.dec is None:
            return
        self.seek_to(self.cur_t + secs)
        self.bubble.flash(f"{'+' if secs > 0 else '−'}{abs(secs)} s")
        self._show_bar()

    def frame_step(self, n):
        if self.dec is None:
            return
        self.playing = False
        if self.audio is not None:
            self.audio.reset()
        self._update_buttons()
        if n > 0:
            item = self.dec.take()
            while item is not None and item[0] != self.want_gen:
                item = self.dec.take()
            if item is not None:
                self.cur_t = item[1]
                self.stage.show_frame(item[2], item[3])
                self._rebase(self.cur_t)
        else:
            self.seek_to(self.cur_t - 1.0 / max(1.0, self.dec.fps))

    def set_speed(self, s):
        self.speed = s
        self.b_speed.setText(f"{s:g}x")
        if self.dec is not None:
            self.dec.speed = s
            self.seek_to(self.cur_t)                # descarta lo ya preparado a la velocidad anterior
        self.bubble.flash(f"{s:g}x")

    def step_speed(self, k):
        i = SPEEDS.index(self.speed) if self.speed in SPEEDS else SPEEDS.index(1.0)
        self.set_speed(SPEEDS[max(0, min(len(SPEEDS) - 1, i + k))])

    def set_quality(self, q):
        self.quality = q
        if self.dec is not None:
            self.dec.height = self._out_height()
            self.seek_to(self.cur_t)
        self.bubble.flash("Calidad: " + self._quality_label())

    def _out_height(self):
        if self.quality == -1:
            return 0
        if self.quality > 0:
            return self.quality
        dpr = self.devicePixelRatioF() if self.isVisible() else 1.0
        h = int(max(self.stage.height(), 360) * dpr)
        for step in (360, 480, 540, 720, 900, 1080, 1440):     # pasos fijos: no se recalcula a cada píxel
            if h <= step:
                return step
        return 0

    def set_volume(self, v, flash=True):
        self.volume = max(0.0, min(1.0, v))
        self.muted = self.volume == 0
        self._sync_volume()
        if flash:
            self.bubble.flash(f"Volumen {round(self.volume * 100)} %")

    def toggle_mute(self):
        self.muted = not self.muted
        if not self.muted and self.volume == 0:
            self.volume = 0.5
        self._sync_volume()
        self.bubble.flash("Sin sonido" if self.muted else f"Volumen {round(self.volume * 100)} %")

    def _sync_volume(self):
        self.vol.blockSignals(True)
        self.vol.setValue(0 if self.muted else round(self.volume * 100))
        self.vol.blockSignals(False)
        v = 0 if self.muted else self.volume
        self.b_vol.set_kind("mute" if v == 0 else "vol1" if v < 0.5 else "vol2",
                            "Activar el sonido (M)" if self.muted else "Silenciar (M)")
        if self.dec is not None and not self.dec.rate:
            self.b_vol.setToolTip("Este video no tiene sonido")
        elif self.dec is not None and self.audio is None:
            self.b_vol.setToolTip("No se encontró salida de audio en el equipo")
        if self.muted and self.audio is not None:
            self.audio.reset()

    def toggle_full(self):
        if self.isFullScreen():
            self.showNormal()
            self.b_full.set_kind("full", "Pantalla completa (F)")
        else:
            self.showFullScreen()
            self.b_full.set_kind("unfull", "Salir de pantalla completa (F / Esc)")

    def toggle_list(self):
        self.tree.setVisible(not self.tree.isVisible())
        if self.tree.isVisible():
            self._fill_tree()

    def snapshot(self):
        """Guarda el cuadro actual (siempre a resolución completa) en <carpeta de grabaciones>/capturas."""
        if self.stage.img is None:
            return
        folder = os.path.join(self.root if os.path.isdir(self.root) else config.data_dir(), "capturas")
        when = time.strftime("%Y-%m-%d_%H-%M-%S", time.localtime((self.t_start or time.time()) + self.cur_t))
        out = os.path.join(folder, f"{R.safe_name(self.cam_name or 'video')}_{when}.png")
        img = self.stage.img
        if self.quality != -1 and self.path:
            try:
                c = av.open(self.path)
                vs = c.streams.video[0]
                t0 = (c.start_time or 0) / 1e6
                c.seek(int((self.cur_t + t0) / vs.time_base), stream=vs, backward=True)
                for fr in c.decode(vs):
                    if float(fr.pts * fr.time_base) - t0 >= self.cur_t - 0.01:
                        arr = fr.to_ndarray(format="rgb24")
                        img = to_qimage(arr)[0].copy()
                        break
                c.close()
            except Exception:
                img = self.stage.img
        try:
            os.makedirs(folder, exist_ok=True)
            ok = img.save(out, "PNG")
        except OSError:
            ok = False
        self.bubble.flash("Foto guardada en la carpeta «capturas»" if ok else "No se pudo guardar la foto", 1500)

    def step_file(self, k):
        p = self._neighbour(k)
        if p:
            self.open(p, 0, play=True)
        else:
            self.bubble.flash("No hay más videos de esta cámara" if self.path else "Elegí una grabación")

    def _neighbour(self, k):
        if not self.path:
            return None
        files = camera_files(self.path)
        norm = [_norm(f) for f in files]
        try:
            i = norm.index(_norm(self.path))
        except ValueError:
            return None
        j = i + k
        return files[j] if 0 <= j < len(files) else None

    def _update_buttons(self):
        self.b_play.set_kind("pause" if self.playing else "play",
                             "Pausa (espacio / K)" if self.playing else "Reproducir (espacio / K)")
        self.b_prev.setEnabled(bool(self._neighbour(-1)))
        self.b_next.setEnabled(bool(self._neighbour(1)))
        for b in (self.b_play, self.b_back, self.b_fwd, self.b_shot):
            b.setEnabled(self.dec is not None)

    def _menu(self, anchor, which):
        m = QMenu(self)
        sm = m if which == "speed" else m.addMenu(f"Velocidad   ·   {self.speed:g}x")
        for s in SPEEDS:
            a = sm.addAction("Normal" if s == 1 else f"{s:g}x", lambda s=s: self.set_speed(s))
            a.setCheckable(True)
            a.setChecked(s == self.speed)
        if which == "all":
            qm = m.addMenu(f"Calidad   ·   {self._quality_label()}")
            src_w, src_h = self.dec.size if self.dec is not None else (0, 0)
            for q, label in QUALITIES:
                if q > 0 and src_h and q >= src_h:
                    continue
                if q == -1 and src_h:
                    label = f"Original ({src_w}×{src_h})"
                a = qm.addAction(label, lambda q=q: self.set_quality(q))
                a.setCheckable(True)
                a.setChecked(q == self.quality)
            a = m.addAction("Reproducción continua (sigue con el video siguiente)", self._toggle_autoplay)
            a.setCheckable(True)
            a.setChecked(self.autoplay)
            m.addSeparator()
            m.addAction("Abrir la carpeta del video", self._open_folder)
            m.addAction("Atajos de teclado", self._shortcuts)
        self.hide_timer.stop()
        pos = anchor.mapToGlobal(QPoint(0, 0))
        qexec(m, QPoint(pos.x(), pos.y() - m.sizeHint().height() - 6))
        self._show_bar()

    def _quality_label(self):
        if self.quality == 0 and self.dec is not None:
            h = min(self.dec.height or self.dec.size[1], self.dec.size[1] or 10 ** 6)
            return f"Automática ({h}p)"
        return dict(QUALITIES)[self.quality]

    def _toggle_autoplay(self):
        self.autoplay = not self.autoplay
        self.bubble.flash("Reproducción continua: " + ("sí" if self.autoplay else "no"))

    def _open_folder(self):
        if not self.path:
            return
        folder = os.path.dirname(self.path)
        try:
            if sys.platform == "win32":
                os.startfile(folder)                                 # noqa: S606 (carpeta propia)
            else:
                subprocess.Popen(["xdg-open", folder], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                 start_new_session=True)
        except Exception:
            pass

    def _shortcuts(self):
        self.bubble.flash("Espacio / K: pausa    J / L: ±10 s    ← / →: ±5 s    ↑ / ↓: volumen    M: silencio\n"
                          "F: pantalla completa    , / .: cuadro a cuadro    Shift + , / .: velocidad\n"
                          "0 … 9: saltar a ese 10 %    S: foto    G: lista    Shift + N / P: video siguiente / anterior",
                          7000)

    # ---- lista de grabaciones ----
    def _fill_tree(self):
        self.tree.clear()
        try:
            cams = sorted((e for e in os.scandir(self.root) if e.is_dir() and e.name not in ("alarmas", "capturas")),
                          key=lambda e: e.name.lower())
        except OSError:
            cams = []
        for c in cams:
            it = QTreeWidgetItem([c.name])
            it.setData(0, Qt.ItemDataRole.UserRole, ("cam", c.path))
            it.setChildIndicatorPolicy(QTreeWidgetItem.ChildIndicatorPolicy.ShowIndicator)
            self.tree.addTopLevelItem(it)
        if not cams:
            self.tree.addTopLevelItem(QTreeWidgetItem(["Todavía no hay grabaciones"]))
        if self.path:
            self._select_in_tree(self.path)

    def _expand(self, item):
        kind, path = item.data(0, Qt.ItemDataRole.UserRole) or (None, None)
        if item.childCount() or kind not in ("cam", "day"):
            return
        try:
            entries = list(os.scandir(path))
        except OSError:
            entries = []
        if kind == "cam":
            for d in sorted((e for e in entries if e.is_dir()), key=lambda e: e.name, reverse=True):
                ch = QTreeWidgetItem([self._day_label(d.name)])
                ch.setData(0, Qt.ItemDataRole.UserRole, ("day", d.path))
                ch.setChildIndicatorPolicy(QTreeWidgetItem.ChildIndicatorPolicy.ShowIndicator)
                item.addChild(ch)
        else:
            alarms = {_norm(e.get("file")) for e in R.read_events(self.events_root, limit=2000) if e.get("file")}
            for f in sorted((e for e in entries if e.is_file() and e.name.endswith(".mkv")),
                            key=lambda e: e.name, reverse=True):
                label = os.path.splitext(f.name)[0].split("_")[0].replace("-", ":")
                try:
                    label += f"    {f.stat().st_size / 1e6:.0f} MB"
                except OSError:
                    pass
                if _norm(f.path) in alarms:
                    label = "⚠ " + label
                ch = QTreeWidgetItem([label])
                ch.setData(0, Qt.ItemDataRole.UserRole, ("file", f.path))
                ch.setToolTip(0, "Tiene alarmas" if _norm(f.path) in alarms else f.name)
                item.addChild(ch)
        item.setChildIndicatorPolicy(QTreeWidgetItem.ChildIndicatorPolicy.DontShowIndicatorWhenChildless)

    @staticmethod
    def _day_label(name):
        try:
            return time.strftime("%d/%m/%Y", time.strptime(name, "%Y-%m-%d"))
        except ValueError:
            return name

    def _tree_open(self, item, _col=0):
        kind, path = item.data(0, Qt.ItemDataRole.UserRole) or (None, None)
        if kind == "file" and _norm(path) != _norm(self.path):
            self.open(path, 0, play=True)

    def _select_in_tree(self, path):
        if self.tree.isHidden():
            return
        norm = _norm(path)
        day_dir = os.path.dirname(norm)
        cam_dir = os.path.dirname(day_dir)
        for i in range(self.tree.topLevelItemCount()):
            cam = self.tree.topLevelItem(i)
            data = cam.data(0, Qt.ItemDataRole.UserRole)
            if not data or _norm(data[1]) != cam_dir:
                continue
            cam.setExpanded(True)
            for j in range(cam.childCount()):
                day = cam.child(j)
                if _norm(day.data(0, Qt.ItemDataRole.UserRole)[1]) != day_dir:
                    continue
                day.setExpanded(True)
                for k in range(day.childCount()):
                    f = day.child(k)
                    if _norm(f.data(0, Qt.ItemDataRole.UserRole)[1]) == norm:
                        self.tree.setCurrentItem(f)
                        self.tree.scrollToItem(f)
                        return

    # ---- controles visibles / ocultos ----
    def layout_overlays(self):
        if not hasattr(self, "bar"):
            return
        W, H = self.stage.width(), self.stage.height()
        bh = self.bar.sizeHint().height()
        self.bar.setGeometry(0, H - bh, W, bh)
        self.info.move(16, 12)
        if self.dec is not None and self.quality == 0:
            h = self._out_height()
            if h != self.dec.height:                  # «Automática»: sigue el tamaño de la ventana
                self.dec.height = h
                if not self.playing:
                    self.seek_to(self.cur_t)

    def hover_preview(self, t, x):
        if t is None or self.dec is None:
            self.preview.hide()
            return
        self._hover_t, self._hover_x = t, x
        if self.thumbs is not None:
            self.thumbs.ask(t)
        self.preview.set(self.preview.img, fmt_time(t))
        self.preview.show()
        self.preview.raise_()
        self._place_preview()

    def _place_preview(self):
        x = self._hover_x - self.preview.width() // 2
        x = max(8, min(self.stage.width() - self.preview.width() - 8, x))
        self.preview.move(x, self.bar.y() - self.preview.height() + 6)

    def _show_bar(self):
        if not self.bar.isVisible():
            self.bar.show()
            self.info.show()
            self.stage.update()
        self.stage.unsetCursor()
        self.hide_timer.start(2600)

    def _auto_hide(self):
        over = self.bar.geometry().contains(self.stage.mapFromGlobal(self.cursor().pos()))
        if self.playing and not over and not self.seek.dragging:
            self.bar.hide()
            self.info.hide()
            self.preview.hide()
            self.stage.setCursor(Qt.CursorShape.BlankCursor)
            self.stage.update()
        else:
            self.hide_timer.start(2600)

    def eventFilter(self, obj, e):
        et = e.type()
        if et not in (QEvent.Type.MouseMove, QEvent.Type.KeyPress) or not isinstance(obj, QWidget) \
                or obj.window() is not self:
            return False
        if et == QEvent.Type.MouseMove:
            self._show_bar()
            return False
        if self.tree.hasFocus() and _key_value(e.key()) in self._TREE_KEYS:
            return False
        return self._key(e)

    _TREE_KEYS = {_key_value(k) for k in (Qt.Key.Key_Up, Qt.Key.Key_Down, Qt.Key.Key_Return, Qt.Key.Key_Enter,
                                          Qt.Key.Key_Left, Qt.Key.Key_Right)}

    def _key(self, e):
        K = Qt.Key
        k = _key_value(e.key())
        text = e.text()
        shift = bool(e.modifiers() & Qt.KeyboardModifier.ShiftModifier)

        def is_(*names):
            return k in {_key_value(getattr(K, n)) for n in names}
        if is_("Key_Space", "Key_K", "Key_MediaPlay", "Key_MediaTogglePlayPause", "Key_MediaPause"):
            self.toggle_play()
        elif is_("Key_J"):
            self.jump(-10)
        elif is_("Key_L"):
            self.jump(10)
        elif is_("Key_Left"):
            self.jump(-5)
        elif is_("Key_Right"):
            self.jump(5)
        elif is_("Key_Up"):
            self.set_volume(self.volume + 0.05)
        elif is_("Key_Down"):
            self.set_volume(self.volume - 0.05)
        elif is_("Key_M"):
            self.toggle_mute()
        elif is_("Key_F"):
            self.toggle_full()
        elif is_("Key_Escape"):
            if not self.isFullScreen():
                return False
            self.toggle_full()
        elif text in (">", "<") or (shift and is_("Key_Period", "Key_Comma")):
            self.step_speed(1 if text == ">" or is_("Key_Period") else -1)
        elif text == ".":
            self.frame_step(1)
        elif text == ",":
            self.frame_step(-1)
        elif len(text) == 1 and text.isdigit():
            self.seek_to(self.duration() * int(text) / 10)
        elif is_("Key_Home"):
            self.seek_to(0)
        elif is_("Key_End"):
            self.seek_to(self.duration())
        elif is_("Key_S"):
            self.snapshot()
        elif is_("Key_G"):
            self.toggle_list()
        elif shift and is_("Key_N"):
            self.step_file(1)
        elif shift and is_("Key_P"):
            self.step_file(-1)
        else:
            return False
        self._show_bar()
        return True

    def closeEvent(self, e):
        self._save_prefs()
        self.tick.stop()
        self._close_media()
        super().closeEvent(e)


# ================================================================================================ entrada
def run(args, make_app):
    """main.py --play <archivo> --start <segundos> --root <carpeta> --events <carpeta>"""
    def opt(name, default=""):
        if name in args:
            i = args.index(name)
            if i + 1 < len(args):
                return args[i + 1]
        return default
    if sys.platform != "win32":
        try:
            os.nice(5)                              # Linux: prioridad baja (la vista en vivo primero)
        except Exception:
            pass
    app = make_app("TheWatcher.Player")
    theme.apply(app)
    try:
        start = float(opt("--start", "0") or 0)
    except ValueError:
        start = 0.0
    w = Player(opt("--play"), max(0.0, start), opt("--root"), opt("--events"))
    w.show()
    return qexec(app)
