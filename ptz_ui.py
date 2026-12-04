"""Control PTZ dentro de la imagen de cada cámara: una burbuja redondeada con un joystick (mantener apretado
= mover; soltar = parar) y una estrella para guardar la posición actual y volver a ella tocando su foto.
Las posiciones se guardan en la propia cámara (presets), así que también valen en iCSee."""
import math
import os
import queue
import threading
import time

from qt import (pyqtSignal, QAction, QGraphicsOpacityEffect, QGridLayout, QHBoxLayout, QIcon, QLabel, QMenu, QObject,
                QPainter, QPainterPath, QPen, QPixmap, QPoint, QPointF, QPushButton, QRect, QRectF, QScrollArea, QSize,
                Qt, QToolButton, QToolTip, QVariantAnimation, QVBoxLayout, QWidget, qexec)

import camctl
import config
import theme

IDLE_CLOSE_S = 15.0          # se cierra la sesión con la cámara tras este rato sin usarla (la cámara la vence a ~20 s)
MAX_MOVE_S = 60.0            # por seguridad: si nunca llega el «soltar», se frena sola
MAX_PRESETS = 12
STAR_COLOR = "#ffc857"


def creds(cam):
    """Usuario/contraseña de iCSee; si no se cargaron aparte, los mismos del video (suelen ser iguales)."""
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
    info = pyqtSignal(str)


class PtzWorker:
    """Un hilo por cámara con PTZ. Los comandos se encolan y se mandan en orden por una sola sesión DVRIP,
    así la interfaz nunca espera a la red."""

    def __init__(self, cam, on_error, on_info):
        self.cam, self.on_error, self.on_info = cam, on_error, on_info
        self.q = queue.Queue()
        self._link, self._last = None, 0.0
        self._moving = None
        threading.Thread(target=self._run, daemon=True).start()

    # -- API (hilo de la interfaz) --
    def move(self, direction):
        self.q.put(("move", direction))

    def stop(self):
        self.q.put(("stop", None))

    def save(self, n):
        self.q.put(("SetPreset", n))

    def goto(self, n):
        self.q.put(("GotoPreset", n))

    def clear(self, n):
        self.q.put(("ClearPreset", n))

    def quit(self):
        self.q.put(("stop", None))
        self.q.put(("quit", None))

    # -- hilo --
    def _session(self):
        if self._link is not None and time.monotonic() - self._last > IDLE_CLOSE_S:
            self._close()
        if self._link is None:
            user, password = creds(self.cam)
            link = camctl.Cam(str(self.cam.get("ip", "")), int(self.cam.get("ctrl_port", camctl.PORT)), timeout=4.0)
            try:
                link.login(user, password)
            except Exception:
                link.close()
                raise
            self._link = link
        self._last = time.monotonic()
        return self._link

    def _close(self):
        if self._link is not None:
            self._link.close()
            self._link = None

    def _send(self, command, preset):
        ch = int(self.cam.get("ptz_channel", 0))
        for attempt in (1, 2):                      # si la sesión venció, reconecta una vez
            try:
                self._session().ptz(command, preset, channel=ch)
                return True
            except camctl.CamError as e:
                self._close()
                msg = str(e)
                if attempt == 2 or "contraseña" in msg or "PTZ" in msg:
                    if "contraseña" in msg:
                        msg += " · cargá el usuario y la contraseña de iCSee en «Administrar cámaras»"
                    self.on_error(msg)
                    return False
        return False

    def _stop_moving(self):
        if self._moving:
            cmd = camctl.PTZ_DIRS[self._moving]
            if not self._send(cmd, camctl.PTZ_STOP):
                self._send(cmd, camctl.PTZ_STOP)    # el freno se reintenta
            self._moving = None

    def _run(self):
        while True:
            try:
                op, arg = self.q.get(timeout=MAX_MOVE_S if self._moving else IDLE_CLOSE_S)
            except queue.Empty:
                if self._moving:                    # nunca llegó el «soltar»: se frena sola
                    self._stop_moving()
                else:
                    self._close()
                continue
            try:
                if op == "quit":
                    self._close()
                    return
                if op == "move":
                    if self._moving != arg:
                        self._stop_moving()
                    if self._send(camctl.PTZ_DIRS[arg], camctl.PTZ_START):
                        self._moving = arg
                elif op == "stop":
                    self._stop_moving()
                else:                               # SetPreset / GotoPreset / ClearPreset
                    self._stop_moving()
                    if self._send(op, int(arg)) and op == "SetPreset":
                        self.on_info(f"Posición {arg} guardada")
            except Exception as e:                  # nada debe matar el hilo
                self._close()
                try:
                    self.on_error(f"error inesperado ({type(e).__name__})")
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


class PtzBubble(QWidget):
    """Burbuja redondeada debajo del nombre de la cámara con dos botones: PTZ (despliega / esconde el joystick
    con una animación corta) y estrella (abre el panel de posiciones guardadas).
    Se dibuja en un pixmap que solo se rehace cuando cambia algo."""
    PAD, BTN, PAD_D = 7, 30, 80
    ANIM_MS = 150
    DIRS8 = ("right", "down-right", "down", "down-left", "left", "up-left", "up", "up-right")
    W0 = PAD * 3 + BTN * 2                       # cerrada: solo los dos botones
    H0 = PAD * 2 + BTN
    W1 = max(W0, PAD * 2 + PAD_D)                # abierta: + joystick debajo
    H1 = H0 + PAD_D + PAD

    def __init__(self, video):
        super().__init__(video)
        self.video, self.cam = video, video.cam
        self.setFixedSize(self.W0, self.H0)
        self.setMouseTracking(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self._sig = _Signals()
        self._sig.error.connect(self._show_error)
        self._sig.info.connect(self._show_info)
        self.worker = PtzWorker(self.cam, self._emit_error, self._emit_info)
        self._active, self._hover, self._btn_hover = None, None, None
        self._pm, self._pm_key = None, None
        self._open, self._prog, self._eased = False, 0.0, 0.0   # joystick desplegado, avance de la animación
        self.anim = QVariantAnimation(self)
        self.anim.setDuration(self.ANIM_MS)
        self.anim.valueChanged.connect(self._anim_step)
        self.panel = PresetsPanel(self)
        self.move(8, 36)                                   # justo debajo de la etiqueta (nombre · calidad · fps)

    def _emit_error(self, text):                           # hilo del PTZ
        try:
            self._sig.error.emit(text)
        except RuntimeError:                               # la cámara ya se cerró
            pass

    def _emit_info(self, text):
        try:
            self._sig.info.emit(text)
        except RuntimeError:
            pass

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
        self.raise_()
        self.update()

    # ---- geometría ----
    def _ptz_rect(self):
        return QRectF(self.PAD, self.PAD, self.BTN, self.BTN)

    def _star_rect(self):
        return QRectF(self.PAD * 2 + self.BTN, self.PAD, self.BTN, self.BTN)

    def _pad_rect(self):
        return QRectF((self.W1 - self.PAD_D) / 2, self.H0, self.PAD_D, self.PAD_D)

    def _dir_at(self, pos):
        if not self._open or self._prog < 0.99:
            return None
        c = self._pad_rect().center()
        dx, dy = pos.x() - c.x(), pos.y() - c.y()
        dist = math.hypot(dx, dy)
        if dist < 13 or dist > self.PAD_D / 2 + 4:          # centro muerto / fuera del círculo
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
        e = self._eased
        pm = QPixmap(max(1, int(w * dpr)), max(1, int(h * dpr)))
        pm.setDevicePixelRatio(dpr)
        pm.fill(Qt.GlobalColor.transparent)
        p = QPainter(pm)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        shape = QPainterPath()
        shape.addRoundedRect(QRectF(0.5, 0.5, w - 1, h - 1), 16, 16)
        p.setPen(QPen(theme.qc(theme.BORDER), 1))
        p.setBrush(theme.qc(theme.PANEL, 225))
        p.drawPath(shape)                                                # la burbuja

        r = self._ptz_rect()                                            # botón PTZ: mini joystick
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

        sr = self._star_rect()                                          # botón estrella
        self._round_btn(p, sr, self.panel.is_open(), self._btn_hover == "star")
        p.setPen(QPen(theme.qc(STAR_COLOR), 1.6))
        p.setBrush(theme.qc(STAR_COLOR) if self._presets() else Qt.BrushStyle.NoBrush)
        p.drawPath(_star_path(sr.center().x(), sr.center().y() + 0.5, 9.5, 4.0))

        if e > 0.01:                                                    # joystick (aparece creciendo)
            p.setClipPath(shape)
            pad = self._pad_rect()
            c, R = pad.center(), self.PAD_D / 2
            p.save()
            p.setOpacity(min(1.0, e * 1.3))
            s = 0.55 + 0.45 * e
            p.translate(pad.center().x(), pad.top())
            p.scale(s, s)
            p.translate(-pad.center().x(), -pad.top())
            p.setPen(QPen(theme.qc(theme.BORDER), 1))
            p.setBrush(theme.qc(theme.RAISED))
            p.drawEllipse(pad)
            lit = self._active or self._hover
            if lit:                                                     # sector encendido
                i = self.DIRS8.index(lit)
                wedge = QPainterPath()
                wedge.moveTo(c)
                wedge.arcTo(pad, -(i * 45) + 22.5, -45)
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
        key = (dpr, self.width(), self.height(), round(self._eased, 3), self._open, self._active,
               self._hover, self._btn_hover, bool(self._presets()), self.panel.is_open())
        if key != self._pm_key:
            self._pm, self._pm_key = self._render(dpr), key
        p = QPainter(self)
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
        g = getattr(self.video.worker, "guard", None)
        if g is not None:
            g.suppress(seconds)

    def _release(self):
        if self._active:
            self._active = None
            self._quiet(6)
            self.worker.stop()
            self.update()

    def mouseDoubleClickEvent(self, e):
        e.accept()

    def leaveEvent(self, e):
        if self._hover or self._btn_hover:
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

    def goto(self, n):
        self._quiet(20)                                    # el viaje a una posición tarda unos segundos
        self.worker.goto(n)

    def delete(self, n):
        self.cam["ptz_presets"] = [x for x in self._presets() if int(x["n"]) != n]
        self.video.app.save()
        self.worker.clear(n)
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
        x = b.x()
        y = b.y() + b.H0 + 6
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
