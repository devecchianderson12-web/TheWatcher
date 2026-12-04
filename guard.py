"""Alarma de sabotaje: detecta golpes/sacudones, cámara tapada o desenfocada, cámara movida de lugar y
cortes justo después de un golpe. Sin IA pesada: compara imágenes de 64×36 en gris 4 veces por segundo
(microsegundos de CPU), así anda también en la Celeron.

Idea: cuando alguien pasa, cambia una parte de la imagen; cuando le pegan a la cámara, se mueve TODA la escena
de golpe. Se mide con la correlación entre cuadros (estructura de la imagen), que casi no cambia con las luces
o el paso día/noche, pero se desploma con un sacudón."""
import time

import numpy as np

SAMPLE_S = 0.25                    # 4 muestras por segundo
WARMUP_S = 8.0                     # al conectar se espera a que la imagen se asiente
COOLDOWN_S = 60.0                  # el mismo tipo de alarma no se repite antes de esto
SENS = {                           # umbral de correlación para «sacudón» y muestras seguidas necesarias
    "baja": (0.25, 3),
    "media": (0.45, 2),
    "alta": (0.60, 2),
}
KINDS = {
    "golpe": "Golpe o sacudón",
    "tapada": "Cámara tapada o a oscuras",
    "desenfocada": "Imagen desenfocada o tapada",
    "movida": "La cámara fue movida o girada",
    "corte": "Se cortó justo después de un golpe",
}


def _ncc(a, b):
    """Correlación normalizada (−1..1) entre dos imágenes: 1 = misma escena aunque cambie el brillo."""
    a = a - a.mean()
    b = b - b.mean()
    den = float(np.sqrt((a * a).sum() * (b * b).sum()))
    if den < 1e-6:
        return 1.0
    return float((a * b).sum() / den)


def _sharp(g):
    return float(np.abs(np.diff(g, axis=0)).mean() + np.abs(np.diff(g, axis=1)).mean())


class Guard:
    """Uno por cámara. feed() se llama desde el hilo de la cámara; on_alarm(kind) se llama una vez por alarma."""

    def __init__(self, on_alarm, sensitivity="media", clock=time.monotonic):
        self.on_alarm, self.clock = on_alarm, clock
        self.sensitivity = sensitivity
        self.last_feed = 0.0
        self.reset()
        self._fired = {}

    def reset(self):
        """Conexión nueva o cambio de calidad: vuelve a aprender la escena."""
        now = self.clock()
        self.prev = self.ref = None
        self.start = now
        self.shake_n = 0
        self.last_shake = -1e9
        self.dark_since = self.blur_since = self.moved_since = None
        self.std_base = self.sharp_base = None
        self.ref_t = now
        self.quiet_until = now + WARMUP_S

    def suppress(self, seconds):
        """No alarmar por un rato (p. ej. mientras se mueve la cámara con el PTZ)."""
        self.quiet_until = max(self.quiet_until, self.clock() + seconds)
        self.ref = None                        # la escena cambia a propósito: se vuelve a aprender
        self.moved_since = None

    def due(self):
        return self.clock() - self.last_feed >= SAMPLE_S

    def _fire(self, kind):
        now = self.clock()
        if now - self._fired.get(kind, -1e9) < COOLDOWN_S:
            return
        self._fired[kind] = now
        self.on_alarm(kind)

    def signal_lost(self):
        """La cámara dejó de mandar imagen."""
        if self.clock() - self.last_shake < 15.0:
            self._fire("corte")
        self.reset()

    def feed(self, gray):
        """gray: array uint8 (alto × ancho) chiquito, p. ej. 36×64."""
        now = self.clock()
        self.last_feed = now
        g = gray.astype(np.float32)
        prev, self.prev = self.prev, g
        if prev is None or prev.shape != g.shape:
            self.ref, self.ref_t = g, now
            return
        quiet = now < self.quiet_until
        std, sharp = float(g.std()), _sharp(g)
        ncc = _ncc(g, prev)
        thr, need = SENS.get(self.sensitivity, SENS["media"])

        # --- golpe / sacudón: casi toda la escena cambia de un cuadro al siguiente ---
        diff = np.abs((g - g.mean()) - (prev - prev.mean()))
        changed = float((diff > 22).mean())
        if ncc < thr and changed > 0.45 and std > 4:
            self.shake_n += 1
            if self.shake_n >= need and not quiet:
                self.last_shake = now
                self._fire("golpe")
        else:
            self.shake_n = 0

        stable = ncc > 0.85
        if stable and not quiet:                       # cómo es la escena normalmente
            k = 0.02
            self.std_base = std if self.std_base is None else self.std_base * (1 - k) + std * k
            self.sharp_base = sharp if self.sharp_base is None else self.sharp_base * (1 - k) + sharp * k

        # --- tapada / a oscuras: imagen casi uniforme varios segundos ---
        if std < 5 and (self.std_base or 0) > 12:
            self.dark_since = self.dark_since or now
            if now - self.dark_since >= 3.0 and not quiet:
                self._fire("tapada")
        else:
            self.dark_since = None

        # --- desenfocada: pierde casi todo el detalle (barro, cinta, la taparon con algo traslúcido) ---
        if self.sharp_base and sharp < 0.3 * self.sharp_base and std >= 5:
            self.blur_since = self.blur_since or now
            if now - self.blur_since >= 5.0 and not quiet:
                self._fire("desenfocada")
        else:
            self.blur_since = None

        # --- movida de lugar: después de un golpe la escena queda distinta de la de siempre ---
        if self.ref is None:
            self.ref, self.ref_t = g, now
        elif quiet:
            pass
        else:
            ref_ncc = _ncc(g, self.ref)
            if ref_ncc < 0.5 and stable and now - self.last_shake < 30.0:
                self.moved_since = self.moved_since or now
                if now - self.moved_since >= 4.0:
                    self._fire("movida")
                    self.ref, self.ref_t, self.moved_since = g, now, None
            else:
                self.moved_since = None
                if stable and ref_ncc > 0.7 and now - self.ref_t > 60.0:
                    self.ref, self.ref_t = g, now       # la referencia sigue los cambios lentos (sol, sombras)
