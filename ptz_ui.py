"""Control PTZ dentro de la imagen de cada cámara: una burbuja redondeada con un joystick (mantener apretado
= mover; soltar = parar) y una estrella para guardar la posición actual y volver a ella tocando su foto.
Habla ONVIF sin pedir usuario. Las posiciones se guardan en la propia cámara (presets ONVIF)."""
import math
import os
import queue
import threading
from datetime import timedelta

from qt import (pyqtSignal, QAction, QGraphicsOpacityEffect, QGridLayout, QHBoxLayout, QIcon, QLabel, QMenu, QObject,
                QPainter, QPainterPath, QPen, QPixmap, QPoint, QPointF, QPushButton, QRect, QRectF, QScrollArea, QSize,
                Qt, QToolButton, QToolTip, QVariantAnimation, QVBoxLayout, QWidget, qexec)

import config
import discovery as D
import theme

MAX_MOVE_S = 60.0            # por seguridad: si nunca llega el «soltar», se frena sola
MAX_PRESETS = 12
STAR_COLOR = "#ffc857"
SPEED = 0.5                  # velocidad de giro (ONVIF: -1..1)
PTZ_VECTORS = {"up": (0, SPEED), "down": (0, -SPEED), "left": (-SPEED, 0), "right": (SPEED, 0),
               "up-left": (-SPEED, SPEED), "up-right": (SPEED, SPEED),
               "down-left": (-SPEED, -SPEED), "down-right": (SPEED, -SPEED)}


def creds(cam):
    """Solo si la cámara pide usuario para ONVIF: los que ya tiene cargados (iCSee o los del video)."""
    if cam.get("ctrl_password"):
        return cam.get("ctrl_user") or cam.get("user") or "admin", cam["ctrl_password"]
    return cam.get("user") or "admin", cam.get("password", "")


def thumb_path(cam, n):
    folder = os.path.join(config.data_dir(), "posiciones")
    os.makedirs(folder, exist_ok=True)
    return os.path.join(folder, f"{cam.get('id', 'cam')}_{n}.jpg")


def _pos(e):
    return e.position().toPoint() if hasattr(e, "position") else e.pos()


class _Signals(QObject):
    error = pyqtSignal(str)
    saved = pyqtSignal(int, str)


class Onvif:
    """PTZ por ONVIF (como iCSee, ONVIF Device Manager, etc.). Primero sin usuario: las cámaras XM/iCSee lo
    aceptan así. Si la cámara lo pide, usa el usuario y la contraseña que ya tiene cargados para el video."""
    NS = 'xmlns:tptz="http://www.onvif.org/ver20/ptz/wsdl" xmlns:tt="http://www.onvif.org/ver10/schema"'

    def __init__(self, cam):
        self.cam = cam
        self.ptz_url = self.profile = None
        self.auth = None                       # None = sin usuario; (usuario, contraseña) si la cámara lo pidió
        self.offset = timedelta(0)

    def _call(self, url, body):
        if self.auth is None:
            try:
                return D._post(url, body, timeout=4)
            except D.OnvifError as e:
                if "contraseña" not in str(e):
                    raise
                self.auth = creds(self.cam)
        return D._post(url, body, self.auth[0], self.auth[1], self.offset, timeout=4)

    def connect(self):
        if self.ptz_url:
            return
        ip = str(self.cam.get("ip", ""))
        ports = [int(self.cam["onvif_port"])] if self.cam.get("onvif_port") else [8899, 80, 2020]
        last = None
        for port in ports:
            dev = f"http://{ip}:{port}/onvif/device_service"
            try:
                root = self._call(dev, '<tds:GetCapabilities xmlns:tds="http://www.onvif.org/ver10/device/wsdl">'
                                       '<tds:Category>All</tds:Category></tds:GetCapabilities>')
            except D.OnvifError as e:
                last = e
                continue
            self.offset = D.get_time_offset(dev)
            ptz = media = None
            for el in root.iter():
                if D._local(el.tag) == "PTZ":
                    ptz = D._find_text(el, "XAddr") or ptz
                elif D._local(el.tag) == "Media":
                    media = D._find_text(el, "XAddr") or media
            if not ptz:
                raise D.OnvifError("la cámara no tiene PTZ")
            root = self._call(media or dev, '<trt:GetProfiles xmlns:trt="http://www.onvif.org/ver10/media/wsdl"/>')
            tokens = [p.get("token") for p in D._find_all(root, "Profiles") if p.get("token")]
            if not tokens:
                raise D.OnvifError("la cámara no informó perfiles de video")
            self.ptz_url, self.profile = ptz, tokens[0]
            return
        raise last or D.OnvifError("sin respuesta de ONVIF")

    def _ptz(self, op, inner=""):
        self.connect()
        return self._call(self.ptz_url, f'<tptz:{op} {self.NS}><tptz:ProfileToken>{self.profile}'
                                        f'</tptz:ProfileToken>{inner}</tptz:{op}>')

    def move(self, direction):
        x, y = PTZ_VECTORS[direction]
        self._ptz("ContinuousMove", f'<tptz:Velocity><tt:PanTilt x="{x}" y="{y}"/></tptz:Velocity>')

    def stop(self):
        self._ptz("Stop", "<tptz:PanTilt>true</tptz:PanTilt><tptz:Zoom>true</tptz:Zoom>")

    def presets(self):
        root = self._ptz("GetPresets")
        return {p.get("token") for p in D._find_all(root, "Preset") if p.get("token")}

    def set_preset(self, n, taken):
        """Guarda la posición actual con un número que no use la cámara (no pisa las de iCSee)."""
        k = n
        while str(k) in taken:
            k += 1
        try:
            root = self._ptz("SetPreset", f"<tptz:PresetName>TheWatcher {n}</tptz:PresetName>"
                                          f"<tptz:PresetToken>{k}</tptz:PresetToken>")
        except D.OnvifError:                   # hay cámaras que eligen el número ellas mismas
            root = self._ptz("SetPreset", f"<tptz:PresetName>TheWatcher {n}</tptz:PresetName>")
        return D._find_text(root, "PresetToken") or str(k)

    def goto(self, token):
        self._ptz("GotoPreset", f"<tptz:PresetToken>{token}</tptz:PresetToken>")

    def remove(self, token):
        self._ptz("RemovePreset", f"<tptz:PresetToken>{token}</tptz:PresetToken>")


class PtzWorker:
    """Un hilo por cámara con PTZ. Los comandos se encolan y se mandan en orden, así la interfaz nunca espera
    a la red."""

    def __init__(self, cam, on_error, on_saved):
        self.cam, self.on_error, self.on_saved = cam, on_error, on_saved
        self.q = queue.Queue()
        self.link = Onvif(cam)
        self._moving = None
        threading.Thread(target=self._run, daemon=True).start()

    # -- API (hilo de la interfaz) --
    def move(self, direction):
        self.q.put(("move", direction))

    def stop(self):
        self.q.put(("stop", None))

    def save(self, n):
        self.q.put(("save", n))

    def goto(self, token):
        self.q.put(("goto", token))

    def clear(self, token):
        self.q.put(("clear", token))

    def quit(self):
        self.q.put(("stop", None))
        self.q.put(("quit", None))

    # -- hilo --
    def _stop_moving(self):
        if self._moving:
            self._moving = None
            try:
                self.link.stop()
            except D.OnvifError:
                self.link.stop()                # el freno se reintenta

    def _run(self):
        while True:
            try:
                op, arg = self.q.get(timeout=MAX_MOVE_S if self._moving else None)
            except queue.Empty:                 # nunca llegó el «soltar»: se frena sola
                op, arg = "stop", None
            if op == "quit":
                return
            try:
                if op == "move":
                    if self._moving != arg:
                        self._moving = arg
                        self.link.move(arg)
                elif op == "stop":
                    self._stop_moving()
                else:
                    self._stop_moving()
                    if op == "save":
                        self.on_saved(int(arg), self.link.set_preset(int(arg), self.link.presets()))
                    elif op == "goto":
                        self.link.goto(arg)
                    elif op == "clear":
                        self.link.remove(arg)
            except Exception as e:              # nada debe matar el hilo
                self._moving = None
                self.link.ptz_url = None        # la próxima vez se vuelve a preguntar todo a la cámara
                try:
                    self.on_error(str(e) if isinstance(e, D.OnvifError) else f"error inesperado ({type(e).__name__})")
                except RuntimeError:
                    pass


def _star_path(cx, cy, r_out, r_in):
    path = QPainterPath()
    for i in range(10):
        r = r_out if i % 2 == 0 else r_in
        a = -math.pi / 2 + i * math.pi / 5
        pt = QPointF(cx + r * math.cos(a), cy + r * math.sin(a))
        if i == 0:
            path.moveTo(pt)
        else:
            path.lineTo(pt)
    path.closeSubpath()
    return path


def _ease(t):
    """Salida cúbica: arranca rápido y frena suave."""
    t = min(1.0, max(0.0, t))
    return 1 - (1 - t) ** 3


def _arrow(c, a, r_tip, r_base, half):
    tip = QPointF(c.x() + r_tip * math.cos(a), c.y() + r_tip * math.sin(a))
    b = QPointF(c.x() + r_base * math.cos(a), c.y() + r_base * math.sin(a))
    perp = QPointF(-math.sin(a) * half, math.cos(a) * half)
    tri = QPainterPath()
    tri.moveTo(tip)
    tri.lineTo(b + perp)
    tri.lineTo(b - perp)
    tri.closeSubpath()
    return tri


PROFILES = {                                   # perfiles fijos (no se pueden borrar ni cambiar)
    "original": ("Original", {"scale": 1.0, "opacity": 1.0, "pos": "tl", "dx": 0, "dy": 0}),
    "compacto": ("Compacto (del alto de la etiqueta de FPS)",
                 {"scale": 0.5, "opacity": 1.0, "pos": "label", "dx": 0, "dy": 0}),
}
POSITIONS = (("tl", "Debajo de la etiqueta"), ("label", "Al lado de la etiqueta"), ("tr", "Arriba a la derecha"),
             ("bl", "Abajo a la izquierda"), ("br", "Abajo a la derecha"))


USER = "user:"                                 # prefijo de los perfiles propios («user:Mi perfil»)
STYLE_KEYS = ("scale", "opacity", "pos", "dx", "dy")


def user_profiles(cfg):
    """Perfiles guardados por el usuario: [{"name": ..., scale, opacity, pos, dx, dy}, ...]."""
    return [p for p in cfg.get("ptz_profiles") or [] if isinstance(p, dict) and p.get("name")]


def profile_label(cfg, key):
    if key in PROFILES:
        return PROFILES[key][0]
    if key.startswith(USER):
        return key[len(USER):]
    return "Personalizado"


def ptz_style(cfg, cam=None):
    """Aspecto de los controles (tamaño, opacidad, posición). Cada cámara puede tener el suyo (cam["ptz_style"]);
    si no, usa el general de Ajustes."""
    raw = (cam or {}).get("ptz_style") or cfg.get("ptz_style") or {}
    prof = raw.get("profile", "original")
    st = dict(PROFILES["original"][1])
    if prof in PROFILES:
        st.update(PROFILES[prof][1])
    else:
        src = raw
        if prof.startswith(USER):
            mine = next((p for p in user_profiles(cfg) if USER + p["name"] == prof), None)
            if mine is not None:
                src = mine
            else:                                  # el perfil se borró: quedan sus valores como «Personalizado»
                prof = "custom"
        else:
            prof = "custom"
        for k in STYLE_KEYS:
            if k in src:
                st[k] = src[k]
    try:
        st["scale"] = min(1.6, max(0.5, float(st["scale"])))
        st["opacity"] = min(1.0, max(0.2, float(st["opacity"])))
        st["dx"], st["dy"] = int(st["dx"]), int(st["dy"])
    except (TypeError, ValueError):
        st = dict(PROFILES["original"][1])
        prof = "original"
    if st["pos"] not in dict(POSITIONS):
        st["pos"] = "tl"
    st["profile"] = prof
    return st


class PtzBubble(QWidget):
    """Burbuja redondeada con dos botones: PTZ (despliega / esconde el joystick con una animación corta) y
    estrella (abre el panel de posiciones guardadas). Tamaño, opacidad y lugar salen del perfil elegido en
    Ajustes → Controles. Se dibuja en un pixmap que solo se rehace cuando cambia algo."""
    ANIM_MS = 150
    DIRS8 = ("right", "down-right", "down", "down-left", "left", "up-left", "up", "up-right")
    # medidas a escala 1 (perfil «Original»)
    U_PAD, U_BTN, U_JOY = 7, 30, 80

    def __init__(self, video, demo=False):
        super().__init__(video)
        self.video, self.cam, self.demo = video, video.cam, demo
        self.setMouseTracking(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self._sig = _Signals()
        self._sig.error.connect(self._show_error)
        self._sig.saved.connect(self._on_saved)
        self.worker = None if demo else PtzWorker(self.cam, self._emit_error, self._emit_saved)
        if demo:                                           # vista previa de Ajustes: solo se mira
            self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self._active, self._hover, self._btn_hover, self._inside = None, None, None, False
        self._pm, self._pm_key = None, None
        self._open, self._prog, self._eased = False, 0.0, 0.0   # joystick desplegado, avance de la animación
        self.anim = QVariantAnimation(self)
        self.anim.setDuration(self.ANIM_MS)
        self.anim.valueChanged.connect(self._anim_step)
        self.panel = PresetsPanel(self)
        self.apply_style()

    def _emit_error(self, text):                           # hilo del PTZ
        try:
            self._sig.error.emit(text)
        except RuntimeError:                               # la cámara ya se cerró
            pass

    def _emit_saved(self, n, token):
        try:
            self._sig.saved.emit(n, token)
        except RuntimeError:
            pass

    def _on_saved(self, n, token):
        """La cámara confirmó la posición: se anota con qué número la guardó."""
        for pr in self._presets():
            if int(pr["n"]) == n:
                pr["token"] = token
        self.video.app.save()
        self._show_info(f"Posición {n} guardada")

    # ---- aspecto (perfil) ----
    def apply_style(self, style=None):
        st = self.st = style or ptz_style(self.video.app.cfg, self.cam)
        s = self.s = st["scale"]
        ps = self.ps = max(0.75, s)                        # el joystick nunca queda tan chico que no se pueda usar
        self.W0, self.H0 = round((self.U_PAD * 3 + self.U_BTN * 2) * s), round((self.U_PAD * 2 + self.U_BTN) * s)
        self.JOY = self.U_JOY * ps
        gap = self.U_PAD * ps
        self.W1 = max(self.W0, round(self.JOY + 2 * gap))
        self.H1 = self.H0 + round(self.JOY + gap)
        self.up = st["pos"] in ("bl", "br")               # abajo: el joystick se despliega hacia arriba
        self.right = st["pos"] in ("tr", "br")            # a la derecha: crece hacia la izquierda
        self._pm_key = None
        self._anim_step(self._prog)

    def place(self):
        """Ubica la burbuja en la cámara según el perfil (y la mantiene adentro)."""
        v, st = self.video, self.st
        W, H, w, h = v.width(), v.height(), self.width(), self.height()
        pos = st["pos"]
        if pos == "label":
            x, y = 8 + v.label_width() + 6, 8
        elif pos == "tr":
            x, y = W - w - 8, 8
        elif pos == "bl":
            x, y = 8, H - h - 8
        elif pos == "br":
            x, y = W - w - 8, H - h - 8
        else:
            x, y = 8, 36                                   # justo debajo de la etiqueta (nombre · calidad · fps)
        x = max(0, min(int(x + st["dx"]), W - w))
        y = max(0, min(int(y + st["dy"]), H - h))
        if (x, y) != (self.x(), self.y()):
            self.move(x, y)

    # ---- desplegar / esconder el joystick ----
    def set_pad_open(self, on, animate=True):
        if on == self._open:
            return
        self._open = on
        if not on:
            self._release()
        else:
            self.panel.close_panel()                       # una cosa a la vez
        self.anim.stop()
        if animate and self.isVisible():
            self.anim.setStartValue(float(self._prog))
            self.anim.setEndValue(1.0 if on else 0.0)
            self.anim.setDuration(max(40, int(self.ANIM_MS * abs((1.0 if on else 0.0) - self._prog))))
            self.anim.start()
        else:
            self._anim_step(1.0 if on else 0.0)

    def _anim_step(self, v):
        self._prog = float(v)
        e = _ease(self._prog) if self._open else 1 - _ease(1 - self._prog)
        self.setFixedSize(round(self.W0 + (self.W1 - self.W0) * e), round(self.H0 + (self.H1 - self.H0) * e))
        self._eased = e
        self.place()                                       # crece desde su esquina, sin moverse de lugar
        self.raise_()
        self.update()

    # ---- geometría ----
    def _row(self):
        """Esquina de la fila de botones (arriba o abajo / izquierda o derecha según dónde esté la burbuja)."""
        return (self.width() - self.W0 if self.right else 0, self.height() - self.H0 if self.up else 0)

    def _ptz_rect(self):
        x, y = self._row()
        s = self.s
        return QRectF(x + self.U_PAD * s, y + self.U_PAD * s, self.U_BTN * s, self.U_BTN * s)

    def _star_rect(self):
        return self._ptz_rect().translated((self.U_PAD + self.U_BTN) * self.s, 0)

    def _pad_rect(self):
        d = self.JOY
        x = (self.width() - self.W1 if self.right else 0) + (self.W1 - d) / 2
        y = self.height() - self.H0 - d if self.up else self.H0
        return QRectF(x, y, d, d)

    def _dir_at(self, pos):
        if not self._open or self._prog < 0.99:
            return None
        c = self._pad_rect().center()
        dx, dy = pos.x() - c.x(), pos.y() - c.y()
        dist = math.hypot(dx, dy)
        if dist < 13 * self.ps or dist > self.JOY / 2 + 4:  # centro muerto / fuera del círculo
            return None
        ang = (math.degrees(math.atan2(dy, dx)) + 360 + 22.5) % 360
        return self.DIRS8[int(ang // 45) % 8]

    def _btn_at(self, pos):
        pt = QPointF(pos)
        if self._ptz_rect().adjusted(-3, -3, 3, 3).contains(pt):
            return "ptz"
        if self._star_rect().adjusted(-3, -3, 3, 3).contains(pt):
            return "star"
        return None

    # ---- dibujo ----
    def _round_btn(self, p, r, on, hover):
        if on:
            p.setPen(QPen(theme.qc(theme.ACCENT), 1.2))
            p.setBrush(theme.qc(theme.ACCENT_SOFT))
        else:
            p.setPen(QPen(theme.qc(theme.ACCENT_HOVER if hover else theme.BORDER), 1))
            p.setBrush(theme.qc(theme.HOVER if hover else theme.RAISED))
        p.drawEllipse(r)

    def _render(self, dpr):
        w, h = self.width(), self.height()
        e, s = self._eased, self.s
        pm = QPixmap(max(1, int(w * dpr)), max(1, int(h * dpr)))
        pm.setDevicePixelRatio(dpr)
        pm.fill(Qt.GlobalColor.transparent)
        p = QPainter(pm)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        rad = 16 * s if s >= 0.75 else self.H0 / 2        # chica: pastilla, como la etiqueta de los FPS
        rad = min(rad, h / 2, w / 2)
        shape = QPainterPath()
        shape.addRoundedRect(QRectF(0.5, 0.5, w - 1, h - 1), rad, rad)
        p.setPen(QPen(theme.qc(theme.BORDER), 1))
        p.setBrush(theme.qc(theme.PANEL, 225))
        p.drawPath(shape)                                                # la burbuja

        rx, ry = self._row()                                            # botones, dibujados a escala 1
        p.save()
        p.translate(rx, ry)
        p.scale(s, s)
        u = self.U_PAD
        r = QRectF(u, u, self.U_BTN, self.U_BTN)                        # botón PTZ: mini joystick
        self._round_btn(p, r, self._open, self._btn_hover == "ptz")
        c = r.center()
        ink = theme.qc("#ffffff" if self._open else theme.TEXT)
        p.setPen(QPen(ink, 1.3))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawEllipse(c, 9.5, 9.5)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(ink)
        for ang in (0, 90, 180, 270):
            p.drawPath(_arrow(c, math.radians(ang), 7.2, 4.0, 2.6))
        p.drawEllipse(c, 1.6, 1.6)
        sr = r.translated(u + self.U_BTN, 0)                            # botón estrella
        self._round_btn(p, sr, self.panel.is_open(), self._btn_hover == "star")
        p.setPen(QPen(theme.qc(STAR_COLOR), 1.6))
        p.setBrush(theme.qc(STAR_COLOR) if self._presets() else Qt.BrushStyle.NoBrush)
        p.drawPath(_star_path(sr.center().x(), sr.center().y() + 0.5, 9.5, 4.0))
        p.restore()

        if e > 0.01:                                                    # joystick (aparece creciendo)
            p.setClipPath(shape)
            pad = self._pad_rect()
            p.save()
            p.setOpacity(min(1.0, e * 1.3))
            g = 0.55 + 0.45 * e
            ax, ay = pad.center().x(), (pad.bottom() if self.up else pad.top())
            p.translate(ax, ay)
            p.scale(g, g)
            p.translate(-ax, -ay)
            p.translate(pad.x(), pad.y())
            p.scale(self.ps, self.ps)
            D = self.U_JOY
            box, c, R = QRectF(0, 0, D, D), QPointF(D / 2, D / 2), D / 2
            p.setPen(QPen(theme.qc(theme.BORDER), 1))
            p.setBrush(theme.qc(theme.RAISED))
            p.drawEllipse(box)
            lit = self._active or self._hover
            if lit:                                                     # sector encendido
                i = self.DIRS8.index(lit)
                wedge = QPainterPath()
                wedge.moveTo(c)
                wedge.arcTo(box, -(i * 45) + 22.5, -45)
                wedge.closeSubpath()
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(theme.qc(theme.ACCENT, 255 if self._active else 90))
                p.drawPath(wedge)
            p.setPen(Qt.PenStyle.NoPen)
            for name, ang in (("right", 0), ("down", 90), ("left", 180), ("up", 270)):   # flechas
                on = bool(self._active) and name in self._active
                p.setBrush(theme.qc("#ffffff" if on else theme.TEXT))
                p.drawPath(_arrow(c, math.radians(ang), R - 8, R - 20, 7))
            p.setBrush(theme.qc(theme.MUTED))
            for ang in (45, 135, 225, 315):                              # puntitos de las diagonales
                a = math.radians(ang)
                p.drawEllipse(QPointF(c.x() + (R - 13) * math.cos(a), c.y() + (R - 13) * math.sin(a)), 2, 2)
            p.setBrush(theme.qc(theme.PANEL))                           # centro
            p.setPen(QPen(theme.qc(theme.BORDER), 1))
            p.drawEllipse(c, 12, 12)
            f = self.font()
            f.setPointSize(6)
            f.setBold(True)
            p.setFont(f)
            p.setPen(theme.qc(theme.MUTED))
            p.drawText(QRectF(c.x() - 12, c.y() - 12, 24, 24), Qt.AlignmentFlag.AlignCenter, "PTZ")
            p.restore()
        p.end()
        return pm

    def paintEvent(self, ev):
        dpr = self.devicePixelRatioF()
        key = (dpr, self.width(), self.height(), self.s, self.up, self.right, round(self._eased, 3), self._open,
               self._active, self._hover, self._btn_hover, bool(self._presets()), self.panel.is_open())
        if key != self._pm_key:
            self._pm, self._pm_key = self._render(dpr), key
        p = QPainter(self)
        busy = self._inside or self._open or self._active or self.panel.is_open()
        p.setOpacity(1.0 if busy and not self.demo else self.st["opacity"])   # al usarlos se ven enteros
        p.drawPixmap(0, 0, self._pm)

    # ---- mouse (no llega a la cámara de abajo: no arrastra ni maximiza) ----
    def mousePressEvent(self, e):
        e.accept()
        if e.button() != Qt.MouseButton.LeftButton:
            return
        pos = _pos(e)
        btn = self._btn_at(pos)
        if btn == "ptz":
            self.set_pad_open(not self._open)
            return
        if btn == "star":
            self.panel.toggle()
            self.update()
            return
        d = self._dir_at(pos)
        if d:
            self._active = d
            self._quiet(60)
            self.worker.move(d)
            self.update()

    def mouseMoveEvent(self, e):
        e.accept()
        pos = _pos(e)
        if self._active:                                   # arrastrando: cambia de dirección sin soltar
            d = self._dir_at(pos)
            if d and d != self._active:
                self._active = d
                self.worker.move(d)
                self.update()
            return
        hover, btn = self._dir_at(pos), self._btn_at(pos)
        if (hover, btn) != (self._hover, self._btn_hover):
            self._hover, self._btn_hover = hover, btn
            self.setToolTip({"ptz": "Mostrar / esconder el control PTZ",
                             "star": "Posiciones guardadas"}.get(btn, "Mantené apretada una flecha para mover"
                                                                     if hover else ""))
            self.update()

    def mouseReleaseEvent(self, e):
        e.accept()
        self._release()

    def _quiet(self, seconds):
        """Mover la cámara a propósito no es un sabotaje: la alarma no mira por un rato."""
        g = getattr(getattr(self.video, "worker", None), "guard", None)
        if g is not None:
            g.suppress(seconds)

    def _release(self):
        if self._active and self.worker is not None:
            self._active = None
            self._quiet(6)
            self.worker.stop()
            self.update()

    def mouseDoubleClickEvent(self, e):
        e.accept()

    def enterEvent(self, e):
        self._inside = True
        self.update()

    def leaveEvent(self, e):
        self._inside = False
        self._hover, self._btn_hover = None, None
        self.update()

    def hideEvent(self, e):                                 # si se oculta mientras se mueve, frena
        self._release()
        self.panel.close_panel(animate=False)

    def contextMenuEvent(self, e):
        e.accept()

    def relayout(self):
        """La cámara cambió de tamaño: el panel de posiciones se reacomoda."""
        self.panel.relayout()

    # ---- posiciones guardadas ----
    def _presets(self):
        return [x for x in self.cam.get("ptz_presets") or [] if isinstance(x, dict) and "n" in x]

    def save_current(self):
        presets = self._presets()
        if len(presets) >= MAX_PRESETS:
            self._show_error(f"llegaste al máximo de {MAX_PRESETS} posiciones: borrá alguna primero")
            return
        used = {int(x["n"]) for x in presets}
        n = next(i for i in range(1, 256) if i not in used)
        img = self.video._img
        if img is not None:                                # la foto de cómo se ve ahora
            try:
                img.scaled(QSize(320, 180), Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                           Qt.TransformationMode.SmoothTransformation).save(thumb_path(self.cam, n), "JPG", 85)
            except OSError:
                pass
        presets.append({"n": n})
        self.cam["ptz_presets"] = presets
        self.video.app.save()
        self.worker.save(n)
        self.panel.refill()
        self.update()

    def _token(self, n):
        pr = next((x for x in self._presets() if int(x["n"]) == n), None)
        return str(pr["token"]) if pr and pr.get("token") else None

    def goto(self, n):
        tok = self._token(n)
        if tok is None:
            self._show_error("esa posición no llegó a guardarse en la cámara: borrala y guardala de nuevo")
            return
        self._quiet(20)                                    # el viaje a una posición tarda unos segundos
        self.worker.goto(tok)

    def delete(self, n):
        tok = self._token(n)
        self.cam["ptz_presets"] = [x for x in self._presets() if int(x["n"]) != n]
        self.video.app.save()
        if tok is not None:
            self.worker.clear(tok)
        try:
            os.remove(thumb_path(self.cam, n))
        except OSError:
            pass
        self.panel.refill()
        self.update()

    # ---- avisos ----
    def _show_error(self, text):
        self._active = None
        self.update()
        QToolTip.showText(self.mapToGlobal(QPoint(0, self.height() + 4)), "PTZ: " + text, self)

    def _show_info(self, text):
        QToolTip.showText(self.mapToGlobal(QPoint(0, self.height() + 4)), text, self)

    def shutdown(self):
        self._release()
        self.anim.stop()
        self.panel.anim.stop()
        if self.worker is not None:
            self.worker.quit()


class PresetsPanel(QWidget):
    """Ventanita dentro de la cámara (¼ de su tamaño) con las posiciones guardadas: «Guardar esta posición»
    y las fotos de cada una (clic = volver ahí, clic derecho = borrarla). Aparece y se va con una animación corta."""
    ANIM_MS = 140
    RADIUS = 14

    def __init__(self, bubble):
        super().__init__(bubble.video)
        self.bubble = bubble
        self._open = False
        self.setStyleSheet(
            f"QLabel {{ background: transparent; color: {theme.TEXT}; }}"
            f"QLabel#muted {{ color: {theme.MUTED}; }}"
            f"QPushButton#close {{ background: transparent; border: none; color: {theme.MUTED}; font-size: 15px;"
            f" padding: 0 6px; border-radius: 10px; }} QPushButton#close:hover {{ background: {theme.HOVER}; }}"
            f"QScrollArea, QScrollArea > QWidget > QWidget {{ background: transparent; border: none; }}"
            f"QToolButton {{ background: {theme.RAISED}; border: 1px solid {theme.BORDER}; border-radius: 10px;"
            f" padding: 4px; color: {theme.TEXT}; }}"
            f"QToolButton:hover {{ background: {theme.HOVER}; border-color: {theme.ACCENT}; }}"
            f"QScrollBar:vertical {{ background: transparent; width: 8px; margin: 2px; border: none; }}"
            f"QScrollBar::handle:vertical {{ background: {theme.BORDER}; border-radius: 3px; min-height: 24px; }}"
            f"QScrollBar::handle:vertical:hover {{ background: {theme.MUTED}; }}"
            f"QScrollBar::add-line, QScrollBar::sub-line, QScrollBar::add-page, QScrollBar::sub-page "
            f"{{ background: none; border: none; height: 0; }}")
        title = QLabel("★  Posiciones guardadas")
        close = QPushButton("×")
        close.setObjectName("close")
        close.setCursor(Qt.CursorShape.PointingHandCursor)
        close.clicked.connect(lambda: self.close_panel())
        self.save_btn = QPushButton("Guardar esta posición")
        self.save_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.save_btn.clicked.connect(self.bubble.save_current)
        top = QHBoxLayout()
        top.addWidget(title, 1)
        top.addWidget(close)
        self.grid_w = QWidget()
        self.grid = QGridLayout(self.grid_w)
        self.grid.setContentsMargins(0, 0, 0, 0)
        self.grid.setSpacing(6)
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.scroll.setWidget(self.grid_w)
        self.empty = QLabel("Mové la cámara con el PTZ y tocá «Guardar esta posición».\n"
                            "Después, tocando su foto vuelve sola a esa posición.")
        self.empty.setObjectName("muted")
        self.empty.setWordWrap(True)
        self.empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(12, 8, 8, 12)
        lay.setSpacing(6)
        lay.addLayout(top)
        lay.addWidget(self.save_btn)
        lay.addWidget(self.scroll, 1)
        lay.addWidget(self.empty, 1)
        self._fx = QGraphicsOpacityEffect(self)
        self.setGraphicsEffect(self._fx)
        self.anim = QVariantAnimation(self)
        self.anim.valueChanged.connect(self._step)
        self.anim.finished.connect(self._done)
        self._prog = 0.0
        self.hide()

    def is_open(self):
        return self._open

    def paintEvent(self, ev):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        path = QPainterPath()
        path.addRoundedRect(QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5), self.RADIUS, self.RADIUS)
        p.setPen(QPen(theme.qc(theme.BORDER), 1))
        p.setBrush(theme.qc(theme.PANEL, 240))
        p.drawPath(path)

    def mousePressEvent(self, e):                          # que no llegue a la cámara (arrastrar / maximizar)
        e.accept()

    def mouseDoubleClickEvent(self, e):
        e.accept()

    def contextMenuEvent(self, e):
        e.accept()

    # ---- tamaño: ¼ de la cámara ----
    def _target(self):
        v, b = self.bubble.video, self.bubble
        w = min(max(240, v.width() // 2), v.width() - 16)
        h = min(max(180, v.height() // 2), v.height() - 16)
        row_y = b.y() + (b.height() - b.H0 if b.up else 0)            # fila de botones de la burbuja
        x = b.x() + b.width() - w if b.right else b.x()
        y = row_y - h - 6 if b.up else row_y + b.H0 + 6                # se abre hacia el lado con lugar
        x = max(8, min(x, v.width() - w - 8))
        y = max(8, min(y, v.height() - h - 8))
        return QRect(x, y, w, h)

    def _apply(self, e):
        t = self._target()
        s = 0.9 + 0.1 * e                                  # crece desde arriba a la izquierda
        self.setGeometry(t.x(), round(t.y() - 8 * (1 - e)), round(t.width() * s), round(t.height() * s))
        self._fx.setOpacity(e)

    def _step(self, v):
        self._prog = float(v)
        self._apply(_ease(self._prog) if self._open else 1 - _ease(1 - self._prog))

    def _done(self):
        if not self._open:
            self.hide()

    def relayout(self):
        if self.isVisible():
            self._apply(1.0 if self._open else 0.0)
            self.refill()

    # ---- abrir / cerrar ----
    def toggle(self):
        if self._open:
            self.close_panel()
        else:
            self.open_panel()

    def open_panel(self):
        if self._open:
            return
        self.bubble.set_pad_open(False)
        self._open = True
        self._apply(_ease(self._prog))
        self.show()
        self.raise_()
        self.refill()
        self._run(1.0)

    def close_panel(self, animate=True):
        if not self._open:
            return
        self._open = False
        if animate and self.isVisible():
            self._run(0.0)
        else:
            self.anim.stop()
            self._prog = 0.0
            self.hide()
        self.bubble.update()

    def _run(self, end):
        self.anim.stop()
        self.anim.setStartValue(float(self._prog))
        self.anim.setEndValue(float(end))
        self.anim.setDuration(max(40, int(self.ANIM_MS * abs(end - self._prog))))
        self.anim.start()

    # ---- contenido ----
    def refill(self):
        while self.grid.count():
            it = self.grid.takeAt(0)
            if it.widget() is not None:
                it.widget().setParent(None)                # se va ya (no espera al deleteLater)
                it.widget().deleteLater()
        presets = self.bubble._presets()
        self.save_btn.setEnabled(len(presets) < MAX_PRESETS)
        self.scroll.setVisible(bool(presets))
        self.empty.setVisible(not presets)
        if not presets:
            return
        avail = self._target().width() - 20 - 10           # márgenes + barra de desplazamiento
        cols = max(1, min(4, avail // 100))
        tw = max(80, (avail - 6 * (cols - 1)) // cols - 10)
        th = tw * 9 // 16
        for i, pr in enumerate(presets):
            n = int(pr["n"])
            b = QToolButton(self.grid_w)
            b.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextUnderIcon)
            b.setText(f"Posición {n}")
            b.setIconSize(QSize(tw, th))
            pm = QPixmap(thumb_path(self.bubble.cam, n))
            if pm.isNull():                                # sin foto (se guardó antes de que hubiera imagen)
                pm = QPixmap(tw, th)
                pm.fill(theme.qc(theme.TILE))
                p = QPainter(pm)
                p.setPen(theme.qc(theme.MUTED))
                p.drawText(pm.rect(), Qt.AlignmentFlag.AlignCenter, "sin foto")
                p.end()
            b.setIcon(QIcon(pm.scaled(QSize(tw, th), Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                                      Qt.TransformationMode.SmoothTransformation).copy(0, 0, tw, th)))
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.setToolTip("Clic: volver a esta posición · clic derecho: borrarla")
            b.clicked.connect(lambda _=False, n=n: (self.close_panel(), self.bubble.goto(n)))
            b.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
            b.customContextMenuRequested.connect(lambda _p, n=n, b=b: self._delete_menu(b, n))
            self.grid.addWidget(b, i // cols, i % cols)
        self.grid.setRowStretch(len(presets) // cols + 1, 1)
        self.grid.setColumnStretch(cols, 1)

    def _delete_menu(self, button, n):
        m = QMenu(button)
        act = QAction(f"Borrar la posición {n}", m)
        act.triggered.connect(lambda: self.bubble.delete(n))
        m.addAction(act)
        qexec(m, button.mapToGlobal(QPoint(10, 10)))
