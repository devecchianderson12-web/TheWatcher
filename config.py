"""Lectura/escritura de config.json (junto al .exe o al script)."""
import json
import os
import sys
import uuid

DEFAULTS = {
    "url_template": (
        "rtsp://{ip}:{port}/user={user}&password={password}"
        "&channel={channel}&stream={stream}.sdp?real_stream"
    ),
    "hwaccel": sys.platform == "win32",   # decodificar por GPU (en Linux queda opt-in: pon true para probar)
    "fps_grid": 12,               # FPS mostrados en la cuadrícula (menos = menos CPU)
    "fps_zoom": 25,               # FPS al maximizar una cámara
    "auto_quality_on_zoom": True, # al maximizar usa "Convencional"
    "cameras": [],
    "fit_mode": "stretch",        # stretch (sin barras) | fill (recorta) | fit (con barras)
    "show_fps": False,            # muestra los FPS reales en la etiqueta de cada cámara
    "perf_monitor": True,         # CPU / RAM / GPU arriba al centro
    "perf_opacity": 0.85,         # 0.1 (casi invisible) a 1.0 (opaco)
    "perf_interval": 2.0,         # segundos entre mediciones (más = menos CPU)
    "perf_items": ["cpu", "ram", "gpu"],   # qué muestra: cpu, ram, gpu, net (tráfico de red)
    "perf_net_unit": "auto_B",    # auto_B / auto_b (bytes o bits automático), KB, MB, Kb, Mb, Gb
    "perf_net_dir": "both",       # both | down | up
    "layout_mode": "grid",        # grid | focus | pano | custom
    "layout": None,               # None = cuadrícula automática; ver layout.py
    "rec_enabled": True,          # grabación continua de todas las cámaras
    "rec_dir": "",                # "" = se elige sola al arrancar (Videos/TheWatcher)
    "rec_limit_gb": 0,            # espacio máximo de las grabaciones (0 = se calcula según el disco)
    "rec_segment_min": 10,        # minutos por archivo
    "rec_skip": [],               # ids de cámaras que no graban
    "guard_enabled": True,        # alarma de sabotaje (golpe, tapada, movida, corte)
    "guard_sens": "media",        # baja | media | alta
    "guard_sound": True,
    "ptz_style": {"profile": "original"},   # aspecto de los controles PTZ (Ajustes → Controles PTZ)
    "ptz_profiles": [],           # perfiles propios de los controles: [{"name", scale, opacity, pos, dx, dy}]
}


def base_dir() -> str:
    if getattr(sys, "frozen", False):
        return os.path.dirname(sys.executable)
    return os.path.dirname(os.path.abspath(__file__))


def data_dir() -> str:
    """Dónde se guarda config.json.
    - Desde el código fuente, o con «portable.flag» / un config.json junto al .exe: junto al programa.
    - Instalado (p. ej. en Program Files, que no es escribible): %APPDATA%\\TheWatcher."""
    here = base_dir()
    if not getattr(sys, "frozen", False):
        return here
    if os.path.exists(os.path.join(here, "portable.flag")) or os.path.exists(os.path.join(here, "config.json")):
        return here
    if sys.platform == "win32":
        root = os.environ.get("APPDATA")
    else:                                              # Linux: ~/.config (o $XDG_CONFIG_HOME)
        root = os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config")
    if not root:
        return here
    path = os.path.join(root, "TheWatcher")
    try:
        os.makedirs(path, exist_ok=True)
    except OSError:
        return here
    return path


PATH = os.path.join(data_dir(), "config.json")


def resource_path(rel: str) -> str:
    """Archivos incluidos en el .exe (iconos): dentro del paquete de PyInstaller o junto al código."""
    base = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
    return os.path.join(base, rel)


def load() -> dict:
    cfg = dict(DEFAULTS)
    try:
        with open(PATH, "r", encoding="utf-8") as f:
            raw = json.load(f)
        cfg.update(raw)
        if "layout_mode" not in raw:      # configs antiguas
            cfg["layout_mode"] = "custom" if raw.get("layout") else "grid"
    except (OSError, ValueError):
        pass
    new_ids = False
    for cam in cfg["cameras"]:          # id estable para referenciar la cámara en la cuadrícula
        if "id" not in cam:
            cam["id"] = uuid.uuid4().hex[:8]
            new_ids = True
    if new_ids:
        try:
            save(cfg)
        except OSError:
            pass
    return cfg


def save(cfg: dict) -> None:
    tmp = PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(cfg, f, indent=2, ensure_ascii=False)
    os.replace(tmp, PATH)
