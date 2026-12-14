# The Watcher

Visor multicámara RTSP / ONVIF ultraligero para cámaras iCSee y compatibles. Sin VLC ni nada instalado
(FFmpeg vía PyAV y Qt van dentro). Windows 8.1 / 10 / 11 (64 bits) y Linux (x86_64, glibc 2.35+: Debian 12+, Ubuntu 22.04+, antiX 23+).

## Descargas (Releases)
En **Releases → «The Watcher X.Y.Z»** (el marcado como *Latest*) están siempre los archivos de la última subida
(Windows y Linux).

- **Windows:** `TheWatcher-Setup-Win81.exe` (instalador) o `TheWatcher-Win81-portable.zip`.
- **Linux (Debian, Ubuntu, Mint, antiX 23+):** `thewatcher_X.Y.Z_amd64.deb` →
  `sudo apt install ./thewatcher_X.Y.Z_amd64.deb` (apt instala solo las librerías que falten).
  Se abre desde el menú o con el comando `thewatcher`. Desinstalar: `sudo apt remove thewatcher`.
- **Linux (cualquier distribución):** `TheWatcher-Linux-x86_64.tar.gz` → descomprimir y ejecutar `./TheWatcher`, o `./install.sh` para el menú.

## Uso
- **Barra inferior:** vistas *Cuadrícula / Destacada / Panorámica / Mi planilla*, estado de la grabación (clic:
  sus ajustes), *Buscar ONVIF*, *Buscar en red*, *Pantalla completa*, *Cámaras* y el **engranaje de Ajustes**.
- **Ajustes (engranaje):** todo en un solo lugar: *Vista* (ajuste de imagen, fluidez, HD al maximizar, FPS
  reales, GPU), *Monitor de rendimiento*, *Controles PTZ*, *Grabación* y *Alarmas*. Lo del clic derecho sigue ahí.
- **Controles PTZ en Ajustes:** vista previa de una cámara con los controles como se van a ver; perfiles fijos
  *Original* (como venía) y *Compacto* (del alto de la etiqueta de los FPS, al lado de ella); tamaño, opacidad
  en reposo, posición (debajo o al lado de la etiqueta, o en cualquier esquina) y ajuste fino horizontal y
  vertical. Al mover algo se crea el perfil *Personalizado*; *Volver al original* deja todo como venía.
- **Perfiles propios:** *Guardar como perfil…* guarda el ajuste con el nombre que quieras (aparece en la lista
  de perfiles; *Borrar perfil* lo quita). *Aplicar a todas las cámaras* marcado: el ajuste vale para todas;
  desmarcado: queda solo para la cámara elegida arriba, y al volver a marcarlo lo de esa cámara pasa a todas.
- **Buscar actualizaciones:** *Ajustes → Actualizaciones* muestra la versión instalada y el botón *Buscar
  actualizaciones*; si hay una nueva aparece *Actualizar ahora* (además del cartel automático de siempre).
- **Reproductor propio de las grabaciones:** «Ver video» del aviso de alarma (empieza unos segundos antes),
  *Ajustes → Grabación → Ver grabaciones*, la lista de *Alarmas* o clic derecho en una cámara → *Ver grabaciones
  de esta cámara*. Corre en un proceso aparte con prioridad baja, así la vista en vivo no se traba. Tiene línea de
  tiempo con vista previa y marcas rojas en las alarmas, ±10 s, velocidad de 0,25x a 4x (con sonido), calidad
  (Automática, Original, 1080p…360p), volumen, pantalla completa, cuadro a cuadro, foto (carpeta *capturas*),
  video anterior/siguiente, reproducción continua, lista de grabaciones por cámara y día, y fecha y hora reales
  de lo que se ve. También sigue el archivo que se está grabando. Atajos: espacio/K, J/L, ←/→, ↑/↓, M, F, «,» «.»,
  Shift+«,»/«.», 0–9, S, G.
- **Grabación continua (cíclica):** todas las cámaras graban siempre lo mismo que llega para la vista en vivo,
  copiando el video tal cual (sin recomprimir ni abrir otra conexión: no le quita fluidez a la vista en vivo,
  que es lo primero). Se graba en la calidad que se ve: *Transmisión* en la cuadrícula, *Convencional* al
  maximizar o si se elige para esa cámara. En **Ajustes → Grabación** (engranaje): carpeta (disco del sistema, pendrive
  o disco externo), **espacio máximo** (se calcula con el espacio del disco donde está la carpeta), minutos por
  archivo y qué cámaras graban. Al llegar al límite se borra
  lo más viejo, y así siempre; también si al disco le queda menos de 1 GB (o el 2 %). Los videos con alarmas se
  borran al final. Si se desconecta el pendrive o disco externo deja de grabar (no llena el disco del sistema) y
  sigue solo al volver a conectarlo. Archivos: `<carpeta>/<cámara>/<fecha>/<hora>.mkv` (se abren con VLC).
  Cada cámara que graba muestra un punto rojo en su etiqueta.
- **Alarma de sabotaje:** detecta **golpes o sacudones**, cámara **tapada**, **desenfocada**, **movida o girada**
  después de un golpe y **corte de señal** justo después de un golpe. Aparece un cartel rojo con la foto del
  momento, la cámara titila en rojo, suena un aviso y queda en la lista de alarmas (*Ajustes → Alarmas → Últimas
  alarmas*) con el video en el minuto exacto. Las personas que pasan, los cambios de luz y el paso día/noche no
  la disparan. Sensibilidad baja / media / alta. Las fotos quedan en `<carpeta>/alarmas`.
- **Control PTZ** (clic derecho → *Control PTZ*): burbuja bajo la etiqueta de la cámara con dos botones. El de
  PTZ despliega (y vuelve a esconder) un joystick de 8 direcciones: mantené apretado para mover, soltá para
  frenar. La **estrella** abre un panel (¼ de la cámara) para guardar la posición actual con su foto; tocar la
  foto vuelve a esa posición (clic derecho la borra). Usa ONVIF sin pedir usuario
  ni contraseña. Mientras se mueve la cámara la alarma no se dispara.
- **Clic derecho en una cámara:** Transmisión / Convencional · Resolución · Ajuste de imagen · Fluidez (FPS) ·
  Monitor de rendimiento · Pantalla completa · Personalizar cuadrícula · Cámaras.
- **Monitor de rendimiento** (la pastilla de arriba al centro): un clic abre su menú para elegir qué mostrar
  (**CPU, RAM, GPU, tráfico de red**), la unidad de la red (automático en bytes o en bits, KB/s, MB/s, Kbps,
  Mbps, Gbps), si se ve la bajada, la subida o ambas, la opacidad y cada cuánto se actualiza. La red suma las
  placas físicas (Wi-Fi interna, adaptador USB, Ethernet).
- **Desbloquear FPS…** (clic derecho): cambia los cuadros que **graba la cámara**, no solo los que se muestran.
  Habla con la cámara por su protocolo nativo (puerto 34567, el de iCSee) con el usuario y la contraseña de iCSee.
  El botón **Desbloquear FPS** prueba de mayor a menor (30 en NTSC / 25 en PAL, 20, 15, 12…), mide lo que llega
  de verdad por los dos streams a la vez y deja **el valor más alto que la cámara sostiene parejo, sin caídas**
  (la estabilidad manda sobre el tope). Si el sensor no da más (p. ej. una cámara de doble lente a 12,5 fps), lo
  detecta y salta directo a ese valor. También se pueden elegir a mano con «Leer de la cámara». «Fluidez (FPS)»
  sigue limitando lo que se dibuja en pantalla.
  - **FPS fijos también con poca luz:** apaga el modo poca luz de la cámara, que baja los FPS para aclarar la
    imagen (de noche se ve más oscuro). «Desbloquear FPS» lo apaga siempre.
  - **HD optimizado para WiFi:** 1536 kbps VBR y keyframe cada 8 s. El keyframe es el cuadro pesado que, al pasar
    por WiFi, atrasa a los demás y hace que los FPS bajen y suban.
- **Luz de la cámara…** (clic derecho): la luz blanca de cada cámara la maneja The Watcher: automática (se prende
  de noche), apagada o siempre encendida; o «No la maneja The Watcher» para dejarla como esté.
- **Ajustes que no se pierden:** FPS, modo poca luz y luz quedan guardados en la cámara (sobreviven a reinicios y
  cortes). Un restablecimiento de fábrica los borra, así que The Watcher los revisa al abrir y cada 10 minutos y
  los **vuelve a aplicar solo** (con un aviso abajo a la derecha). Usa el usuario y la contraseña cargados en
  «Desbloquear FPS…»; si dejan de servir no reintenta (evita que la cámara bloquee el usuario) y te avisa.
  Como se guarda en la cámara, vale para cualquier app (también iCSee).
- **Actualizaciones:** al rato de abrir y cada 3 horas revisa el Release. Si hay una versión más nueva aparece
  un cartel abajo a la derecha con **Actualizar**: la descarga, reemplaza la vieja (sin dejar copias) y se
  vuelve a abrir. Si algo falla muestra el motivo y **Reintentar**; nunca queda trabado. En Linux con el `.deb`
  la instala el sistema (tarda hasta 1 minuto en empezar); en Windows con instalador pide permiso de administrador.
- **Aspecto:** tema oscuro azul grisáceo con bordes redondeados en cámaras, barra, menús, botones y ventanas.
- **Fluidez (FPS):** los cuadros se muestran al ritmo de la cámara (sus marcas de tiempo) con un colchón de 0,2 s,
  no al ritmo irregular del WiFi: una cámara a 15 fps se ve a 15 fps parejos.
- **Arrastrar** una cámara sobre otra las intercambia. **Doble clic** maximiza (Esc para volver). **F11** pantalla completa.

## Configuración
`config.json`: Windows `%APPDATA%\TheWatcher` (portable: junto al .exe) · Linux `~/.config/TheWatcher`.
Claves útiles: `fps_grid`, `fit_mode`, `perf_opacity`, `perf_interval`, `hwaccel`, `rec_dir`, `rec_limit_gb`,
`rec_segment_min`, `guard_enabled`, `guard_sens`.

## Compilar (GitHub Actions)
Todo está en `build.yml`:
- Windows → instalador + portable (PyQt5 + PyAV 12).
- Linux → `.tar.gz` y `.deb` (PyQt5 + PyAV 14). El `.deb` se instala en un Debian 12 limpio
  para comprobar que no falta ninguna dependencia.
- Cada subida a la rama principal **actualiza el Release `vX.Y.Z`** (la versión de `version.py`) con los
  archivos nuevos de Windows y Linux. Para sacar una versión nueva, cambia `VERSION` en `version.py`.
Ambas compilaciones hacen un autodiagnóstico del programa y se ponen en rojo si algo no abre.

## Desde el código fuente
`pip install -r requirements.txt` (PyQt6) y `python main.py`. Linux: `requirements-linux.txt`.

## Notas
- GPU del monitor: Windows 10+ (cualquier marca) o NVIDIA; Linux: NVIDIA o AMD. Si no se puede medir, «n/d».
- En Windows 8.1 / Linux la decodificación es por CPU por defecto: usa «Transmisión» en la cuadrícula.
- Diagnóstico: `TheWatcher --diagnose` (Windows: acceso directo en el menú Inicio).
