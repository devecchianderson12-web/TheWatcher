"""Grabación continua y cíclica.

- Cada cámara graba los mismos paquetes que ya llegan para la vista en vivo, SIN volver a codificar y SIN abrir
  otra conexión: una segunda conexión por cámara (para grabar en HD) satura el WiFi de las cámaras y la vista
  en vivo se traba, y la vista en vivo es lo primero. Se graba en la calidad que se está viendo
  (Transmisión en la cuadrícula; Convencional/HD al maximizar o si se elige para esa cámara).
- Archivos de N minutos (empiezan siempre en un cuadro clave):
  <carpeta>/<cámara>/<AAAA-MM-DD>/<HH-MM-SS>.mkv  (.mkv se puede ver aunque se corte la luz a mitad).
- Cíclico: si las grabaciones pasan el límite elegido, o al disco le queda poco lugar, se borra lo más viejo.
  Los videos con alarmas se borran al final.
- Pendrive / disco externo: la carpeta lleva un archivo marca (.thewatcher). Si el disco no está conectado no
  se graba en otro lado (no se llena el disco del sistema): se espera a que vuelva."""
import json
import os
import queue
import re
import shutil
import sys
import threading
import time

import av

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
    """Graba una cámara con los MISMOS paquetes que ya llegan para la vista en vivo: no abre otra conexión
    (una segunda conexión satura el WiFi de la cámara y la vista se traba) ni recomprime (casi 0 % CPU).

    Lo alimenta el hilo de la cámara (begin / feed / end, que nunca esperan al disco); este hilo escribe."""
    BACKLOG = 3000                     # paquetes en espera (~2 min); si el disco no da abasto se corta el archivo

    def __init__(self, cam, get_cfg, storage, on_status=None):
        super().__init__(daemon=True)
        self.cam, self.get_cfg, self.storage = cam, get_cfg, storage
        self.on_status = on_status or (lambda s: None)
        self.status, self.recording = "", False
        self.path = None                       # archivo que se está escribiendo
        self.file_t0 = 0.0                     # hora (reloj de la PC) en que empezó ese archivo
        self.rate = 0.0                        # bytes/s medidos (para estimar cuántos días alcanzan)
        self.q = queue.Queue()
        self._halt = threading.Event()
        self._lock = threading.Lock()
        # estado del lado de la cámara
        self._owner = self._vin = self._ain = None
        self._a_params = None
        self._open, self._seg_start, self._dropping, self._failed = False, 0.0, False, False

    def stop(self):
        with self._lock:
            self._halt.set()
            self._close_seg()
        self.q.put(("quit",))

    def _set(self, text, rec):
        if (text, rec) == (self.status, self.recording):
            return
        self.status, self.recording = text, rec
        try:
            self.on_status(text)
        except RuntimeError:
            pass

    # ---- lado de la cámara (hilo de la vista en vivo) ----
    def begin(self, owner, vin, ain):
        with self._lock:
            if self._halt.is_set():
                return
            self._close_seg()
            self._owner, self._vin, self._ain = owner, vin, ain
            self._a_params = None
            if ain is not None:
                try:
                    cc = ain.codec_context
                    self._a_params = (cc.name, cc.sample_rate or 8000, cc.layout.name if cc.layout else "mono")
                except Exception:
                    pass
            self._set("esperando imagen…", False)

    def end(self, owner):
        with self._lock:
            if owner is not self._owner:
                return
            self._close_seg()
            self._owner = self._vin = self._ain = None
            if not self._halt.is_set():
                self._set("sin señal de la cámara", False)

    def feed(self, owner, pkt, is_video):
        """Recibe cada paquete de la cámara. No bloquea: solo encola."""
        if owner is not self._owner or pkt.dts is None or pkt.size == 0:
            return
        with self._lock:
            if owner is not self._owner or self._halt.is_set():
                return
            if is_video and pkt.is_keyframe:
                t = float(pkt.dts * pkt.time_base) if pkt.time_base else 0.0
                seg_s = max(0.05, float(self.get_cfg().get("rec_segment_min", 10) or 10)) * 60
                if (not self._open or self._dropping or self._failed or t - self._seg_start >= seg_s
                        or t < self._seg_start):
                    if self.q.qsize() > self.BACKLOG // 2:
                        return                         # el disco todavía no se puso al día
                    self._close_seg()
                    if self._new_file():
                        self._seg_start = t
            if not self._open or self._dropping or self._failed:
                return
            if self.q.qsize() > self.BACKLOG:          # disco lento: se descarta hasta el próximo cuadro clave
                self._dropping = True
                self._set("el disco no da abasto: se saltean unos segundos", True)
                return
            self.q.put(("pkt", pkt, is_video))

    def _close_seg(self):
        if self._open:
            self.q.put(("close",))
            self._open = False
        self._dropping = self._failed = False

    def _new_file(self):
        root = self.get_cfg().get("rec_dir") or ""
        if not prepare_root(root):
            self._set("carpeta de grabación no disponible (¿se desconectó el disco?)", False)
            return False
        if not self.storage.can_write(root):
            self.storage.kick()
            self._set("disco lleno: liberando espacio…", False)
            return False
        now = time.localtime()
        try:
            folder = os.path.join(root, safe_name(self.cam.get("name")), time.strftime("%Y-%m-%d", now))
            os.makedirs(folder, exist_ok=True)
            stem = os.path.join(folder, time.strftime("%H-%M-%S", now))
            path, k = stem + ".mkv", 2
            while os.path.exists(path):        # reconexión en el mismo segundo: nunca pisa un archivo
                path, k = f"{stem}_{k}.mkv", k + 1
            out = av.open(path, "w", format="matroska")
            vout = _add_template(out, self._vin)
        except Exception:
            self._set("no se puede escribir en la carpeta de grabación", False)
            return False
        aout, dec = None, None
        if self._ain is not None:
            try:
                aout = _add_template(out, self._ain)
            except Exception:                  # G.711 de las cámaras: el .mkv no lo admite, va como PCM
                if self._a_params:             # (8 kHz mono: no gasta CPU y se escucha en cualquier reproductor)
                    name, rate, layout = self._a_params
                    try:
                        dec = av.CodecContext.create(name, "r")
                        dec.sample_rate = rate
                        try:
                            dec.layout = layout
                        except Exception:
                            pass
                        aout = out.add_stream("pcm_s16le", rate=rate)
                        try:
                            aout.layout = layout
                        except Exception:
                            pass
                    except Exception:          # si tampoco se puede, se graba solo el video
                        aout, dec = None, None
        with self.storage.lock:
            self.storage.active.add(path)
        self.storage.kick()
        self.path, self.file_t0 = path, time.time()
        self.q.put(("file", {"out": out, "vout": vout, "aout": aout, "dec": dec, "path": path,
                             "vtb": self._vin.time_base, "atb": self._ain.time_base if self._ain else None,
                             "base_v": None, "base_a": None}))
        self._open = True
        self._set("grabando", True)
        return True

    # ---- hilo que escribe ----
    def run(self):
        cur = None
        nbytes, t_rate = 0, time.monotonic()
        while True:
            item = self.q.get()
            kind = item[0]
            if kind == "quit":
                break
            if kind in ("file", "close"):
                self._finish(cur)
                cur = item[1] if kind == "file" else None
                continue
            if cur is None:
                continue
            try:
                nbytes += self._mux(cur, item[1], item[2])
            except ValueError:                 # (av.ArgumentError es un ValueError)
                pass                           # un paquete raro de la cámara: se saltea, el archivo sigue
            except Exception:                  # p. ej. se desconectó el pendrive: se reintenta en el próximo
                self._finish(cur)              # cuadro clave (si la carpeta no está, se avisa)
                cur = None
                self._failed = True
            now = time.monotonic()
            if now - t_rate >= 30:
                self.rate, nbytes, t_rate = nbytes / (now - t_rate), 0, now
        self._finish(cur)
        self._set("", False)

    def _mux(self, cur, pkt, is_video):
        out = cur["out"]
        if is_video:
            if cur["base_v"] is None:
                cur["base_v"] = pkt.dts
                cur["base_a"] = (int(pkt.dts * cur["vtb"] / cur["atb"]) if cur["atb"] else 0)
            base, dst = cur["base_v"], cur["vout"]
        else:
            if cur["aout"] is None or cur["base_a"] is None or pkt.dts < cur["base_a"]:
                return 0
            base, dst = cur["base_a"], cur["aout"]
            if cur["dec"] is not None:         # audio G.711 -> PCM
                try:
                    for fr in cur["dec"].decode(pkt):
                        fr.pts = None if fr.pts is None else fr.pts - base
                        for p in dst.encode(fr):
                            out.mux(p)
                except Exception:              # un paquete de audio roto no corta la grabación
                    pass
                return pkt.size
        dts = pkt.dts - base
        key = "last_v" if is_video else "last_a"
        last = cur.get(key)
        if last is not None and dts <= last:   # la vista en vivo no reordena marcas: el .mkv las exige crecientes
            dts = last + 1
        cur[key] = dts
        pts = dts if pkt.pts is None else max(pkt.pts - base, dts)
        pkt.dts, pkt.pts = dts, pts
        pkt.stream = dst
        out.mux(pkt)
        return pkt.size

    def _finish(self, cur):
        if cur is None:
            return
        try:
            cur["out"].close()
        except Exception:
            pass
        with self.storage.lock:
            self.storage.active.discard(cur["path"])
        if self.path == cur["path"] and not self._open:
            self.path = None


class RecordingManager:
    """Un grabador por cámara (según la configuración). La ventana se los pasa a los hilos de las cámaras."""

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
            if cid not in want or r.cam is not want[cid]:
                r.stop()
                del self.recs[cid]
                self.on_change(cid, "")
        for cid, cam in want.items():
            if cid not in self.recs:
                r = Recorder(cam, self.get_cfg, self.storage,
                             on_status=lambda text, cid=cid: self.on_change(cid, text))
                self.recs[cid] = r
                r.start()
        self.storage.kick()

    def restart(self):
        """Tras cambiar la carpeta: corta los archivos actuales y empieza de nuevo."""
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
