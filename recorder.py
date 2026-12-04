"""Grabación continua y cíclica.

- Cada cámara graba su stream HD (o el liviano, a elección) SIN volver a codificar: los paquetes de la cámara
  se copian tal cual a archivos .mkv. Es la máxima calidad posible y casi no usa CPU, así que no le quita
  fluidez a la vista en vivo. Es una conexión propia, independiente de lo que se ve en pantalla.
- Archivos de N minutos (empiezan siempre en un cuadro clave):
  <carpeta>/<cámara>/<AAAA-MM-DD>/<HH-MM-SS>.mkv  (.mkv se puede ver aunque se corte la luz a mitad).
- Cíclico: si las grabaciones pasan el límite elegido, o al disco le queda poco lugar, se borra lo más viejo.
  Los videos con alarmas se borran al final.
- Pendrive / disco externo: la carpeta lleva un archivo marca (.thewatcher). Si el disco no está conectado no
  se graba en otro lado (no se llena el disco del sistema): se espera a que vuelva."""
import json
import os
import re
import shutil
import sys
import threading
import time

import av

from stream_manager import OPEN_TIMEOUT, QUALITY_MAIN, QUALITY_SUB, READ_TIMEOUT, _reason, build_url

MARKER = ".thewatcher"
EVENTS = "eventos.jsonl"
RESERVE_MIN = 1_000_000_000           # siempre quedan al menos 1 GB libres en el disco…
RESERVE_PCT = 0.02                    # …o el 2 % del disco, lo que sea mayor
GB = 1_000_000_000


def default_dir():
    """Videos/TheWatcher del usuario (Windows y Linux, en español o inglés)."""
    home = os.path.expanduser("~")
    if sys.platform == "win32":
        base = os.path.join(os.environ.get("USERPROFILE", home), "Videos")
    else:
        base = None
        try:
            with open(os.path.join(home, ".config", "user-dirs.dirs"), encoding="utf-8") as f:
                for line in f:
                    m = re.match(r'XDG_VIDEOS_DIR="(.*)"', line.strip())
                    if m:
                        base = m.group(1).replace("$HOME", home)
        except OSError:
            pass
        base = base or next((os.path.join(home, d) for d in ("Vídeos", "Videos") if os.path.isdir(os.path.join(home, d))),
                            os.path.join(home, "Videos"))
    return os.path.join(base, "TheWatcher")


def safe_name(name):
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", str(name or "Cámara")).strip(" .")
    return name[:60] or "Cámara"


def prepare_root(path, create=False):
    """True si la carpeta está lista para grabar. Con create=True la crea y le pone la marca (al elegirla)."""
    if not path:
        return False
    marker = os.path.join(path, MARKER)
    if os.path.isfile(marker):
        return True
    if not create:
        return False
    try:
        os.makedirs(path, exist_ok=True)
        with open(marker, "w", encoding="utf-8") as f:
            f.write("Carpeta de grabaciones de The Watcher. No borres este archivo.\n")
        return True
    except OSError:
        return False


def disk(path):
    """(total, libre) en bytes del disco donde está la carpeta (o su primer padre existente)."""
    p = os.path.abspath(path or ".")
    while not os.path.exists(p):
        parent = os.path.dirname(p)
        if parent == p:
            break
        p = parent
    try:
        u = shutil.disk_usage(p)
        return u.total, u.free
    except OSError:
        return 0, 0


def reserve_for(total):
    return max(RESERVE_MIN, int(total * RESERVE_PCT))


def scan(root):
    """[(mtime, tamaño, ruta)] de todas las grabaciones, de la más vieja a la más nueva."""
    out = []
    try:
        cams = list(os.scandir(root))
    except OSError:
        return out
    for c in cams:
        if not c.is_dir():
            continue
        try:
            days = list(os.scandir(c.path))
        except OSError:
            continue
        for d in days:
            if not d.is_dir():
                continue
            try:
                for f in os.scandir(d.path):
                    if f.is_file() and f.name.endswith(".mkv"):
                        st = f.stat()
                        out.append((st.st_mtime, st.st_size, f.path))
            except OSError:
                continue
    out.sort()
    return out


def add_event(root, record):
    """Anota una alarma (una línea JSON). Los videos con alarmas se borran al final."""
    try:
        with open(os.path.join(root, EVENTS), "a", encoding="utf-8") as f:
            f.write(json.dumps(record, ensure_ascii=False) + "\n")
    except OSError:
        pass


def read_events(root, limit=300):
    try:
        with open(os.path.join(root, EVENTS), encoding="utf-8") as f:
            lines = f.readlines()[-limit:]
    except OSError:
        return []
    out = []
    for line in lines:
        try:
            out.append(json.loads(line))
        except ValueError:
            pass
    return out


class Storage(threading.Thread):
    """Un solo hilo para todas las cámaras: mantiene la carpeta dentro del límite (borra lo más viejo)
    y calcula cuánto ocupa. Revisa cada `interval` s y también cuando una cámara empieza un archivo nuevo."""

    def __init__(self, get_cfg, interval=60.0):
        super().__init__(daemon=True)
        self.get_cfg = get_cfg
        self.interval = interval
        self.active = set()                     # archivos que se están escribiendo (no se tocan)
        self.lock = threading.Lock()
        self.used, self.files, self.total, self.free, self.deleted = 0, 0, 0, 0, 0
        self.ok = False
        self._wake = threading.Event()
        self._halt = threading.Event()

    def kick(self):
        self._wake.set()

    def stop(self):
        self._halt.set()
        self._wake.set()

    def run(self):
        while not self._halt.is_set():
            try:
                self.sweep()
            except Exception:
                pass
            self._wake.wait(self.interval)
            self._wake.clear()

    def sweep(self):
        cfg = self.get_cfg()
        root = cfg.get("rec_dir") or ""
        self.ok = prepare_root(root)
        self.total, self.free = disk(root)
        if not self.ok:
            return
        files = scan(root)
        limit = int(float(cfg.get("rec_limit_gb", 0) or 0) * GB)
        used = sum(s for _, s, _ in files)
        reserve = reserve_for(self.total)
        protected = {e.get("file") for e in read_events(root, 5000)}
        with self.lock:
            active = set(self.active)
        # primero los videos sin alarmas; los que tienen alarmas, solo si no queda otra
        order = [f for f in files if f[2] not in protected] + [f for f in files if f[2] in protected]
        free = self.free
        for _, size, path in order:
            if (not limit or used <= limit) and free >= reserve:
                break
            if path in active:
                continue
            try:
                os.remove(path)
            except OSError:
                continue
            used -= size
            free += size
            self.deleted += 1
            self._prune(os.path.dirname(path), root)
        self.used, self.files = used, len(files)
        self.total, self.free = disk(root)

    @staticmethod
    def _prune(folder, root):
        """Borra carpetas de día / cámara que quedaron vacías."""
        for p in (folder, os.path.dirname(folder)):
            if os.path.normcase(os.path.abspath(p)) == os.path.normcase(os.path.abspath(root)):
                return
            try:
                os.rmdir(p)                     # solo si está vacía
            except OSError:
                return

    def can_write(self, root):
        total, free = disk(root)
        return free >= reserve_for(total)


def _add_template(out, stream):
    try:
        return out.add_stream_from_template(stream)          # PyAV 13+
    except AttributeError:
        return out.add_stream(template=stream)               # PyAV 12 (Windows 8.1)


class Recorder(threading.Thread):
    """Graba una cámara sin parar (reconecta sola). status: texto corto para la interfaz."""

    def __init__(self, cam, template, get_cfg, storage, on_status=None):
        super().__init__(daemon=True)
        self.cam, self.template, self.get_cfg, self.storage = cam, template, get_cfg, storage
        self.on_status = on_status or (lambda s: None)
        self.status, self.recording = "", False
        self.path = None                       # archivo que se está escribiendo
        self.file_t0 = 0.0                     # hora (reloj de la PC) en que empezó ese archivo
        self._out = self._vout = self._aout = None
        self._a_pcm, self._base_v, self._base_a = False, None, None
        self.rate = 0.0                        # bytes/s medidos (para estimar cuántos días alcanzan)
        self._halt = threading.Event()

    def stop(self):
        self._halt.set()

    def _set(self, text, rec):
        self.status, self.recording = text, rec
        try:
            self.on_status(text)
        except RuntimeError:
            pass

    def run(self):
        backoff = 2.0
        while not self._halt.is_set():
            cfg = self.get_cfg()
            root = cfg.get("rec_dir") or ""
            if not prepare_root(root):
                self._set("carpeta de grabación no disponible (¿se desconectó el disco?)", False)
                self._halt.wait(20)
                continue
            if not self.storage.can_write(root):
                self.storage.kick()
                self._set("disco lleno: liberando espacio…", False)
                self._halt.wait(10)
                continue
            err, wrote = None, False
            try:
                wrote = self._session(cfg, root)
            except Exception as e:
                err = e
            self._close_file()
            if self._halt.is_set():
                break
            self._set(f"sin señal · {_reason(err)} · reintentando…", False)
            backoff = 2.0 if wrote else min(backoff * 2, 30.0)
            self._halt.wait(backoff)
        self._close_file()
        self._set("", False)

    # ---- archivo ----
    def _open_file(self, root, vin, ain):
        now = time.localtime()
        folder = os.path.join(root, safe_name(self.cam.get("name")), time.strftime("%Y-%m-%d", now))
        os.makedirs(folder, exist_ok=True)
        stem = os.path.join(folder, time.strftime("%H-%M-%S", now))
        path, k = stem + ".mkv", 2
        while os.path.exists(path):            # reconexión en el mismo segundo: nunca pisa un archivo
            path, k = f"{stem}_{k}.mkv", k + 1
        out = av.open(path, "w", format="matroska")
        vout = _add_template(out, vin)
        aout, self._a_pcm = None, False
        if ain is not None:
            try:
                aout = _add_template(out, ain)
            except Exception:                  # G.711 de las cámaras: el .mkv no lo admite, va como PCM
                try:                           # (8 kHz mono: no gasta CPU y se escucha en cualquier reproductor)
                    aout = out.add_stream("pcm_s16le", rate=ain.codec_context.sample_rate or 8000)
                    try:
                        aout.layout = ain.codec_context.layout.name
                    except Exception:
                        aout.layout = "mono"
                    self._a_pcm = True
                except Exception:              # si tampoco se puede, se graba solo el video
                    aout = None
        self._out, self._vout, self._aout = out, vout, aout
        self._base_v = self._base_a = None
        self.path, self.file_t0 = path, time.time()
        with self.storage.lock:
            self.storage.active.add(path)
        self.storage.kick()
        return path

    def _close_file(self):
        out = getattr(self, "_out", None)
        if out is not None:
            try:
                out.close()
            except Exception:
                pass
        self._out = None
        if self.path:
            with self.storage.lock:
                self.storage.active.discard(self.path)
        self.path = None

    def _mux_pcm(self, pkt):
        try:
            for fr in pkt.decode():
                if fr.pts is not None:
                    fr.pts -= self._base_a
                for p in self._aout.encode(fr):
                    self._out.mux(p)
        except Exception:                      # un paquete de audio roto no corta la grabación
            pass

    # ---- sesión RTSP ----
    def _session(self, cfg, root):
        quality = QUALITY_SUB if cfg.get("rec_quality") == "sub" else QUALITY_MAIN
        url = build_url(self.cam, quality, self.template)
        self._set("conectando…", False)
        inp = av.open(url, options={"rtsp_transport": "tcp", "analyzeduration": "2000000",
                                    "fflags": "+genpts+discardcorrupt"},
                      timeout=(OPEN_TIMEOUT, READ_TIMEOUT))
        wrote = False
        try:
            vin = inp.streams.video[0]
            ain = inp.streams.audio[0] if inp.streams.audio else None
            seg_s = max(0.05, float(cfg.get("rec_segment_min", 10) or 10)) * 60
            seg_start = None                   # segundos (marca de la cámara) del inicio del archivo
            nbytes, t_rate = 0, time.monotonic()
            streams = (vin, ain) if ain is not None else (vin,)
            for pkt in inp.demux(*streams):
                if self._halt.is_set():
                    break
                if pkt.dts is None or pkt.size == 0:
                    continue
                is_video = pkt.stream is vin or pkt.stream.index == vin.index
                t = float(pkt.dts * pkt.time_base) if pkt.time_base else 0.0
                if is_video and pkt.is_keyframe and (self._out is None or t - seg_start >= seg_s or t < seg_start):
                    self._close_file()         # archivo nuevo, siempre desde un cuadro clave
                    if not prepare_root(root) or not self.storage.can_write(root):
                        return wrote
                    self._open_file(root, vin, ain)
                    seg_start = t
                    self._set("grabando", True)
                if self._out is None:
                    continue                   # todavía no llegó el primer cuadro clave
                if is_video:
                    if self._base_v is None:
                        self._base_v = pkt.dts
                        self._base_a = (int(pkt.dts * vin.time_base / ain.time_base)
                                        if ain is not None and ain.time_base else 0)
                    base, dst = self._base_v, self._vout
                else:
                    if self._aout is None or self._base_a is None or pkt.dts < self._base_a:
                        continue
                    if self._a_pcm:
                        self._mux_pcm(pkt)
                        continue
                    base, dst = self._base_a, self._aout
                pkt.dts -= base
                if pkt.pts is not None:
                    pkt.pts -= base
                pkt.stream = dst
                self._out.mux(pkt)
                wrote = True
                nbytes += pkt.size
                now = time.monotonic()
                if now - t_rate >= 30:
                    self.rate, nbytes, t_rate = nbytes / (now - t_rate), 0, now
        finally:
            self._close_file()
            inp.close()
        return wrote


class RecordingManager:
    """Arranca/para los grabadores según la configuración. Lo usa la ventana principal."""

    def __init__(self, get_cfg, on_change=None):
        self.get_cfg = get_cfg
        self.on_change = on_change or (lambda cam_id, text: None)
        self.storage = Storage(get_cfg)
        self.storage.start()
        self.recs = {}                           # id de cámara -> Recorder

    def apply(self):
        cfg = self.get_cfg()
        on = bool(cfg.get("rec_enabled")) and bool(cfg.get("rec_dir"))
        skip = set(cfg.get("rec_skip") or [])
        want = {c["id"]: c for c in cfg.get("cameras", []) if on and c.get("id") not in skip}
        for cid in list(self.recs):
            r = self.recs[cid]
            if cid not in want or r.cam is not want[cid] or r.template != cfg["url_template"]:
                r.stop()
                del self.recs[cid]
                self.on_change(cid, "")
        for cid, cam in want.items():
            if cid not in self.recs:
                r = Recorder(cam, cfg["url_template"], self.get_cfg, self.storage,
                             on_status=lambda text, cid=cid: self.on_change(cid, text))
                self.recs[cid] = r
                r.start()
        self.storage.kick()

    def restart(self):
        """Tras cambiar carpeta / calidad: corta los archivos actuales y empieza de nuevo."""
        for r in self.recs.values():
            r.stop()
        self.recs = {}
        self.apply()

    def status(self, cam_id):
        r = self.recs.get(cam_id)
        return (r.recording, r.status) if r else (False, "")

    def rate(self):
        return sum(r.rate for r in self.recs.values())

    def current_file(self, cam_id):
        r = self.recs.get(cam_id)
        return r.path if r else None

    def shutdown(self):
        for r in self.recs.values():
            r.stop()
        for r in self.recs.values():
            r.join(timeout=3)
        self.storage.stop()
