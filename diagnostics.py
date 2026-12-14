"""Autodiagnóstico.
  TheWatcher.exe --diagnose            -> informe en una ventana (acceso directo del instalador)
  TheWatcher.exe --selftest <archivo>  -> prueba completa sin ventana (la usa la compilación automática)"""
import io
import os
import platform
import time
import sys
import traceback

from version import VERSION


def _winver():
    try:
        v = sys.getwindowsversion()
        return f"{v.major}.{v.minor}.{v.build}  (SP{v.service_pack_major})"
    except AttributeError:
        return platform.platform()


def _decode_test():
    """Codifica y decodifica unos fotogramas en memoria: comprueba que FFmpeg funciona."""
    import av
    import numpy as np
    buf = io.BytesIO()
    out = av.open(buf, "w", format="mpegts")
    st = out.add_stream("mpeg4", rate=10)
    st.width, st.height, st.pix_fmt = 64, 48, "yuv420p"
    for i in range(10):
        fr = av.VideoFrame.from_ndarray(np.full((48, 64, 3), i * 20, dtype=np.uint8), format="rgb24")
        for p in st.encode(fr):
            out.mux(p)
    for p in st.encode():
        out.mux(p)
    out.close()
    n = 0
    inp = av.open(io.BytesIO(buf.getvalue()), format="mpegts")
    for fr in inp.decode(video=0):
        fr.to_ndarray(width=32, height=24, format="rgb24")
        n += 1
    inp.close()
    return n


def _gui_check():
    """Crea las ventanas reales con Qt «offscreen» y las dibuja una vez."""
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    import numpy as np
    import layout as LY
    import qt
    from camfps_dialog import CameraFpsDialog
    from discovery_dialogs import NetScanDialog, OnvifDialog
    from layout_editor import LayoutDialog
    from mainwindow import MainWindow
    from ui import CamerasDialog

    app = qt.QApplication.instance() or qt.QApplication([])
    _player_check(app)                                    # antes de la ventana: sin cámaras abriría «Cámaras»
    win = MainWindow()
    cam = {"id": "t1", "name": "Prueba", "ip": "127.0.0.1", "port": 554, "user": "a",
           "password": "", "channel": 1}
    win.cfg["cameras"] = [cam]
    win.rebuild()
    w = win.widgets[0]
    w._on_frame(np.zeros((48, 64, 3), np.uint8))
    win.resize(640, 360)
    win.show()
    app.processEvents()
    assert not win.grab().isNull()
    for mode in ("fill", "fit", "stretch"):               # los 3 ajustes de imagen
        win.set_fit_mode(mode)
        assert not win.grab().isNull()
    win.set_fps(30)                                       # fluidez + FPS reales
    win.toggle_show_fps()
    assert not win.grab().isNull()
    win.set_fps(12)
    win.toggle_show_fps()
    win.perf.set_active(True)                             # monitor: redondeado, opacidad e intervalo
    win.perf._on_sample((12.0, 40.0, None, (1500000.0, 20000.0)))
    import ui as UI
    assert UI.fmt_rate(1536, "auto_B") == "1.5 KB/s" and UI.fmt_rate(125000, "auto_b") == "1.0 Mbps"
    assert UI.fmt_rate(1048576 * 3, "KB") == "3072 KB/s" and UI.fmt_rate(0, "Mb") == "0.0 Mbps"
    for key in ("net", "gpu"):                            # elegir qué se muestra (CPU/RAM/GPU/red)
        win.set_perf_item(key, True)
    for unit, _ in UI.NET_UNITS:
        win.set_perf_net(unit=unit)
        assert not win.perf.grab().isNull()
    for d, _ in UI.NET_DIRS:
        win.set_perf_net(direction=d)
    for key in ("cpu", "ram", "gpu", "net"):               # nunca queda vacío
        win.set_perf_item(key, False)
    assert UI.perf_items(win.cfg) == ["net"]
    win.set_perf_item("cpu", True)
    assert win.perf.build_menu().actions()
    win.cfg["perf_items"], win.cfg["perf_net_unit"], win.cfg["perf_net_dir"] = ["cpu", "ram", "gpu"], "auto_B", "both"
    win._configure_perf()
    for op in (0.3, 1.0):
        win.set_perf_opacity(op)
        assert not win.perf.grab().isNull()
    win.step_perf_opacity(-0.1)
    win.set_perf_interval(5.0)
    win.set_perf_opacity(0.85)
    win.set_perf_interval(2.0)
    assert not win.perf.grab().isNull()
    win.perf.set_active(False)
    import updater                                        # cartel de actualización: todos sus estados
    assert updater.is_newer("1.10.0", "1.9.9") and not updater.is_newer("1.2.0", "1.2.0")
    up = win.updater
    up.info = {"version": "9.9.9", "url": "https://example.invalid/x", "size": 0}
    up._show_offer()
    app.processEvents()
    assert up.toast.isVisible() and not up.toast.grab().isNull()
    up._on_progress(50, 100)
    up._on_failed("prueba")
    assert up.toast.go.isEnabled() and not up.working
    up._on_close()
    up.err_timer.stop()
    assert w.build_menu().actions()                       # menú de calidad / resolución
    for dlg in (CamerasDialog([cam]), LayoutDialog([cam], LY.default_editor_layout([cam])),
                OnvifDialog(set()), NetScanDialog(set())):
        assert not dlg.grab().isNull()
        dlg._stop.set() if hasattr(dlg, "_stop") else None
    fd = CameraFpsDialog(cam)                             # FPS de la cámara: tope por cámara
    fd._show({"max": 25, "streams": [
        {"channel": 0, "key": "MainFormat", "label": "Convencional", "resolution": "3M", "fps": 30},
        {"channel": 0, "key": "ExtraFormat", "label": "Transmisión", "resolution": "D1", "fps": 12}],
        "low_lux": False, "wifi": True})
    assert fd._rows["MainFormat"].maximum() == 25 and fd._rows["MainFormat"].value() == 25
    assert fd._rows["ExtraFormat"].value() == 12
    assert fd.steady.isChecked() and fd.wifi.isChecked()
    assert not fd.light.isEnabled()                      # sin luz blanca informada: no se ofrece
    assert not fd.grab().isNull()
    import fpsunlock as FU                                # desbloqueo: criterio de «parejo» y guardián
    assert FU.steady(15.0, 0.08, 15) and not FU.steady(13.0, 0.08, 15) and not FU.steady(15.0, 2.0, 15)
    lock_cam = dict(cam, cam_lock={"fps": {"MainFormat": 15}}, light="Close", ctrl_password="x")
    assert FU.profile(lock_cam) == {"fps": {"MainFormat": 15}, "light": "Close"} and FU.profile(cam) == {}
    gd, saved_cams = FU.Guardian(win), win.cfg["cameras"]
    win.cfg["cameras"] = [lock_cam]
    assert len(gd.jobs()) == 1
    gd._bad.add((lock_cam.get("ip"), lock_cam.get("user", ""), "x"))
    assert gd.jobs() == []                                # contraseña rechazada: no reintenta
    win.cfg["cameras"] = saved_cams
    win._cam_notice("Prueba", "aviso")                    # aviso del guardián
    assert win.cam_toast.isVisible()
    import guard as GD                                    # alarma de sabotaje: un sacudón la dispara
    hits = []
    clk = [0.0]
    g = GD.Guard(hits.append, "media", clock=lambda: clk[0])
    rng = np.random.default_rng(0)
    scene = rng.integers(0, 255, (36, 64)).astype(np.uint8)
    for i in range(80):
        g.feed(np.roll(scene, (i % 7) * 6 if 50 <= i < 54 else 0, 1))
        clk[0] += 0.25
    assert "golpe" in hits, hits
    assert w.worker.guard is not None                     # la alarma queda puesta en cada cámara
    w.set_rec_state(True, "grabando")                     # «● REC» en la etiqueta
    w.flash_alarm(1)                                      # borde rojo de alarma
    assert not w.grab().isNull()
    w.set_ptz(True, save=False)                           # burbuja PTZ (joystick + estrella)
    assert w.ptz is not None and not w.ptz.grab().isNull()
    w.ptz.set_pad_open(True, animate=False)               # el joystick se despliega
    assert w.ptz.height() == w.ptz.H1 and not w.ptz.grab().isNull()
    w.ptz.panel.open_panel()                              # panel de posiciones (¼ de la cámara)
    w.ptz.panel.anim.stop()
    w.ptz.panel._step(1.0)
    assert w.ptz.panel.isVisible() and not w.ptz._open and not w.ptz.panel.grab().isNull()
    w.ptz.panel.close_panel(animate=False)
    w.set_ptz(False, save=False)
    win.security.toast.show_alarm("⚠ Alarma · Prueba", "Golpe o sacudón", None, True)
    assert not win.security.toast.grab().isNull()
    win.security.toast.hide()
    win.security.refresh_status()
    import settings_dialog
    from settings_dialog import SECTIONS, SettingsDialog  # Ajustes (engranaje): todas las secciones
    rec_was, style_was = win.cfg.get("rec_enabled", True), win.cfg.get("ptz_style")
    profiles_was = list(win.cfg.get("ptz_profiles") or [])
    cam_styles_was = [(c, c.get("ptz_style")) for c in win.cfg["cameras"]]
    win.cfg["rec_enabled"] = False                        # el autodiagnóstico no crea carpetas de grabación
    w.set_ptz(True, save=False)
    sd = SettingsDialog(win)
    for key, _label in SECTIONS:
        sd.show_section(key)
        assert not sd.grab().isNull()
    assert sd.rec.limit.maximum() >= 1
    sd.prev_cam.setCurrentIndex(sd.prev_cam.findData(w))
    sd.all_cams.setChecked(True)
    sd.profile.setCurrentIndex(sd.profile.findData("compacto"))     # perfil «Compacto»: alto de la etiqueta
    assert w.ptz.H0 == 22 and w.ptz.x() > 8 and w.ptz.y() == 8, (w.ptz.H0, w.ptz.pos())
    sd.s_op.slider.setValue(50)                           # tocar un valor crea «Personalizado»
    assert win.cfg["ptz_style"]["profile"] == "custom" and w.ptz.st["opacity"] == 0.5
    sd.pos.setCurrentIndex(sd.pos.findData("br"))
    assert w.ptz.up and w.ptz.right
    ask_was = settings_dialog.ProfileNameDialog.ask       # perfil propio con nombre (sin abrir la ventanita)
    settings_dialog.ProfileNameDialog.ask = staticmethod(lambda *a: "Mío de prueba")
    try:
        sd._save_profile()
    finally:
        settings_dialog.ProfileNameDialog.ask = ask_was
    assert sd.profile.currentData() == "user:Mío de prueba" and sd.del_prof.isEnabled()
    assert win.cfg["ptz_style"]["profile"] == "user:Mío de prueba" and w.ptz.st["profile"] == "user:Mío de prueba"
    sd.all_cams.setChecked(False)                         # solo esta cámara
    sd.profile.setCurrentIndex(sd.profile.findData("compacto"))
    assert w.cam["ptz_style"]["profile"] == "compacto" and win.cfg["ptz_style"]["profile"] == "user:Mío de prueba"
    assert w.ptz.H0 == 22
    sd.all_cams.setChecked(True)                          # lo de esta cámara pasa a todas
    assert "ptz_style" not in w.cam and win.cfg["ptz_style"]["profile"] == "compacto"
    sd.profile.setCurrentIndex(sd.profile.findData("user:Mío de prueba"))
    assert w.ptz.st["opacity"] == 0.5 and w.ptz.up
    sd._delete_profile()                                  # borrar: quedan sus valores como «Personalizado»
    assert sd.profile.currentData() == "custom" and w.ptz.st["opacity"] == 0.5
    assert not any(p["name"] == "Mío de prueba" for p in win.cfg["ptz_profiles"])
    sd.profile.setCurrentIndex(sd.profile.findData("original"))     # volver al original
    assert w.ptz.H0 == 44 and (w.ptz.x(), w.ptz.y()) == (8, 36)
    sd.reject()
    w.set_ptz(False, save=False)
    win.cfg["rec_enabled"], win.cfg["ptz_style"] = rec_was, style_was     # deja la configuración como estaba
    win.cfg["ptz_profiles"] = profiles_was
    for c, st in cam_styles_was:
        c.pop("ptz_style", None)
        if st:
            c["ptz_style"] = st
    win.save()
    for x in list(win.widgets):
        x.shutdown()
    win.security.shutdown()
    return "OK (Qt %s)" % qt.QT_VERSION_STR


def _player_check(app):
    """Reproductor de grabaciones: abre un video corto (con sonido), reproduce, salta, cambia velocidad y calidad."""
    import shutil
    import tempfile
    import av
    import numpy as np
    import player
    root = tempfile.mkdtemp(prefix="tw_player_")
    try:
        folder = os.path.join(root, "Cam", "2026-01-01")
        os.makedirs(folder)
        path = os.path.join(folder, "10-00-00.mkv")
        out = av.open(path, "w")
        vs = out.add_stream("mpeg4", rate=15)
        vs.width, vs.height, vs.pix_fmt = 320, 240, "yuv420p"
        aus = out.add_stream("pcm_s16le", rate=8000)
        aus.layout = "mono"
        for i in range(60):                                   # 4 s
            img = np.full((240, 320, 3), (i * 4) % 256, np.uint8)
            fr = av.VideoFrame.from_ndarray(img, format="rgb24")
            fr.pts = i
            for pk in vs.encode(fr):
                out.mux(pk)
            af = av.AudioFrame.from_ndarray(np.zeros((1, 533), np.int16), format="s16", layout="mono")
            af.sample_rate, af.pts = 8000, i * 533
            for pk in aus.encode(af):
                out.mux(pk)
        for st in (vs, aus):
            for pk in st.encode():
                out.mux(pk)
        out.close()
        pl = player.Player("", 0, root, root)
        pl.muted = True
        pl.open(path, 1.0)
        t_end = time.monotonic() + 3
        while time.monotonic() < t_end and (pl.stage.img is None or pl.cur_t < 1.6):
            app.processEvents()
            time.sleep(0.005)
        assert pl.stage.img is not None and pl.duration() > 3 and pl.dec.rate == 8000, (pl.cur_t, pl.duration())
        assert pl.cur_t >= 1.6, pl.cur_t                       # avanza solo
        pl.set_speed(4.0)
        pl.seek_to(0.5)
        pl.set_quality(-1)
        t_end = time.monotonic() + 3
        while time.monotonic() < t_end and pl.cur_t < 2.5:
            app.processEvents()
            time.sleep(0.005)
        assert pl.cur_t >= 2.5 and pl.stage.img.height() == 240, pl.cur_t
        assert not pl.grab().isNull()
        pl.tick.stop()
        pl._close_media()                                     # sin closeEvent: no pisa las preferencias reales
        pl.hide()
        pl.deleteLater()
        app.processEvents()
    finally:
        shutil.rmtree(root, ignore_errors=True)


def report(deep=False):
    """-> (texto, ok)"""
    lines, ok = [], True

    def add(k, v):
        lines.append(f"{k:<18}{v}")

    add("The Watcher", VERSION)
    add("Windows", _winver())
    add("Python", sys.version.split()[0] + (" (empaquetado)" if getattr(sys, "frozen", False) else ""))
    try:
        import numpy
        add("NumPy", numpy.__version__)
    except Exception as e:
        ok = False
        add("NumPy", "ERROR " + repr(e))
    try:
        import av
        add("PyAV", av.__version__)
        try:
            add("FFmpeg", ", ".join(f"{k} {'.'.join(map(str, v))}"
                                    for k, v in sorted(av.library_versions.items())[:3]))
        except Exception:
            pass
        import stream_manager
        add("Decod. por GPU", stream_manager._pick_hw() or "no disponible (decodifica por CPU)")
    except Exception as e:
        ok = False
        add("PyAV", "ERROR " + repr(e))
    try:
        import qt
        add("Qt", f"PyQt{qt.QT_VERSION}  (Qt {qt.QT_VERSION_STR})")
    except Exception as e:
        ok = False
        add("Qt", "ERROR " + repr(e))
    try:
        import sysmon
        b = sysmon._make_backend()
        b.cpu()
        time.sleep(0.4)
        b.net()
        time.sleep(0.4)
        c, r, g, n = b.cpu(), b.ram(), b.gpu(), b.net()
        add("Monitor", f"CPU {c:.0f}%  RAM {r:.0f}%  GPU " + (f"{g:.0f}%" if g is not None else "n/d")
            + f"  [{b.gpu_source}]  Red " + (f"↓{n[0] / 1024:.0f} ↑{n[1] / 1024:.0f} KB/s" if n else "n/d"))
        b.close()
    except Exception as e:                                # aviso, no es fatal
        add("Monitor", "AVISO " + repr(e))
    if deep and ok:
        try:
            add("Ventanas (GUI)", _gui_check())
        except Exception:
            ok = False
            add("Ventanas (GUI)", "ERROR\n" + traceback.format_exc())
        try:
            add("Decodificación", f"OK ({_decode_test()} fotogramas)")
        except Exception as e:                            # aviso, no es fatal
            add("Decodificación", "AVISO " + repr(e))
    add("Resultado", "TODO CORRECTO" if ok else "HAY PROBLEMAS (envía este informe)")
    return "\n".join(lines), ok


def selftest(out_path):
    text, ok = report(deep=True)
    try:
        with open(out_path, "w", encoding="utf-8") as f:
            f.write(text + "\n")
    except OSError:
        pass
    return 0 if ok else 1


def show_report():
    import config
    import theme
    from qt import QApplication, QMessageBox
    app = QApplication.instance() or QApplication(sys.argv)
    theme.apply(app)
    text, ok = report(deep=False)
    path = os.path.join(config.data_dir(), "diagnostico.txt")
    try:
        with open(path, "w", encoding="utf-8") as f:
            f.write(text + "\n")
        text += f"\n\nGuardado en:\n{path}"
    except OSError:
        pass
    QMessageBox.information(None, "The Watcher - Diagnóstico", text)
    return 0
