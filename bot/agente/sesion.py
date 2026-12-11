"""Ventana de inicio de sesión de Facebook (adaptada de `iniciar_sesion` del bot de TikTok; DISENO-PERFIL.md §6.4).

El inicio de sesión se hace en un Chrome normal, SIN Playwright, con el mismo perfil del agente (lección de TikTok:
en el Chrome controlado, la web no deja entrar). La persona está delante de la computadora: contraseña, 2FA,
«Confiar en este navegador» y el PIN de los chats, a mano. El agente nunca escribe una contraseña.

- `iniciar_sesion()`: el botón INICIAR-SESION de la computadora (bloquea hasta que se cierra la ventana).
- `abrir_ventana()` / `cerrar_ventana()`: los trabajos `abrir_sesion` y `cerrar_sesion` que manda el panel.
- `ventana_abierta()`: en Mac, el botón rojo cierra la ventana pero NO Chrome (CONTRATOS §15.3). La ventana se da por
  cerrada cuando a ese Chrome no le queda ninguna pestaña. Para contarlas, el Chrome de inicio de sesión se abre con
  un puerto de depuración local (`--remote-debugging-port=0`: lo elige Chrome y lo apunta en `DevToolsActivePort`
  dentro del perfil) y se pregunta a `http://127.0.0.1:<puerto>/json/list`. No se controla nada por ahí: solo se
  cuenta. Si no se puede contar, manda el proceso (como antes).
"""

from __future__ import annotations

import json
import logging
import re
import subprocess
import sys
import time
from pathlib import Path

from bot.agente import carpeta_datos
from bot.agente.procesos import sin_ventana
from bot.agente.selectores import URL_INICIO_SESION

log = logging.getLogger("bot.agente.sesion")


def archivo_pid() -> Path:
    return carpeta_datos(crear=True) / "sesion_chrome.pid"


ARCHIVO_PUERTO = "DevToolsActivePort"  # Chrome apunta aquí el puerto de depuración (dentro del perfil)
ARG_PUERTO = "--remote-debugging-port=0"  # 0 = un puerto libre cualquiera, solo en 127.0.0.1
ESPERA_LISTA_S = 2


ARGS_WINDOWS = ["--no-first-run", "--no-default-browser-check"]


def _orden(chrome: Path, perfil: Path) -> list[str]:
    from bot.agente.navegador import ARGS_PERFIL

    if sys.platform == "win32":
        # Windows: un Chrome corriente, sin puerto de depuración ni banderas del llavero de Mac. Con ellas Facebook
        # no dejaba entrar con el QR (passkey del celular). Las pestañas no se pueden contar: se vigila el proceso.
        return [str(chrome), f"--user-data-dir={perfil}", *ARGS_WINDOWS, URL_INICIO_SESION]
    return [str(chrome), f"--user-data-dir={perfil}", *ARGS_PERFIL, ARG_PUERTO, URL_INICIO_SESION]


class VentanaNoAbrio(RuntimeError):
    """macOS no abrió el Chrome de inicio de sesión (o no llegó a usar el perfil)."""


def _bundle_app(chrome: Path) -> Path | None:
    """`…/X.app/Contents/MacOS/X` → `…/X.app` (None si no está dentro de una app de Mac)."""
    return next((p for p in chrome.parents if p.suffix == ".app"), None)


def _pid_del_candado(perfil: Path) -> int | None:
    """Pid del Chrome que usa el perfil, por su `SingletonLock` (→ «equipo-pid»); None si no hay uno vivo."""
    import os

    try:
        pid = int(os.readlink(perfil / "SingletonLock").rsplit("-", 1)[1])
    except (OSError, ValueError, IndexError):
        return None
    return pid if _pid_vivo(pid) else None


def _abrir_por_macos(app: Path, perfil: Path, run, espera_pid_s: float) -> int:
    """5 dic: el QR de Facebook es un passkey del celular, que conecta con la computadora por Bluetooth. macOS
    decide ese permiso por el proceso «responsable»: abierto con Popen desde el bot, lo era Python (sin permiso de
    Bluetooth) y el celular nunca conectaba. Con `open`, el responsable es el propio Chrome y macOS le pide el
    permiso. `-n`: una instancia nueva aunque el bot u otra ventana de esta app esté abierta."""
    orden = _orden(app, perfil)
    r = run(["open", "-n", "-a", str(app), "--args", *orden[1:]], capture_output=True, text=True, check=False)
    if r.returncode != 0:
        raise VentanaNoAbrio(f"macOS no pudo abrir el navegador del bot: {(r.stderr or '').strip()}")
    limite = time.monotonic() + espera_pid_s
    while (pid := _pid_del_candado(perfil)) is None:
        if time.monotonic() >= limite:
            raise VentanaNoAbrio("El navegador del bot no llegó a abrirse. Vuelve a intentarlo.")
        time.sleep(0.2)
    return pid


def abrir_ventana(espera_perfil_s: float = 20, popen=subprocess.Popen, run=subprocess.run,
                  mac: bool | None = None, espera_pid_s: float = 30) -> int:
    """Abre el Chrome normal con el perfil del agente en la página de inicio de sesión y devuelve su pid.
    El Chrome de Playwright tiene que estar ya cerrado (el perfil no se puede abrir dos veces)."""
    from bot.agente import navegador

    if ventana_abierta():  # ya abierta (quizá detrás de otras ventanas): se trae al frente, no se abre otra
        pid = int(archivo_pid().read_text(encoding="utf-8").strip())
        _traer_al_frente()
        log.info("La ventana de inicio de sesión ya estaba abierta: traída al frente")
        return pid
    cerrar_si_sin_pestanas()  # Mac: un Chrome de inicio de sesión sin pestañas aún tiene el perfil
    navegador.asegurar_chrome(forzar=True)  # Mac: si falta Google Chrome (p. ej. tras actualizar desde el panel)
    chrome = navegador.ruta_chrome()
    if chrome is None:
        raise navegador.FaltaNavegador("No encuentro el navegador del bot. Vuelve a ejecutar el instalador.")
    perfil = navegador.carpeta_perfil()
    perfil.mkdir(parents=True, exist_ok=True)
    (perfil / ARCHIVO_PUERTO).unlink(missing_ok=True)  # uno viejo de otra vez apuntaría a otro puerto
    limite = time.monotonic() + espera_perfil_s
    while navegador._perfil_en_uso(perfil):
        if time.monotonic() >= limite:
            raise navegador.PerfilOcupado("El perfil del bot ya está abierto en otra ventana de Chrome.")
        time.sleep(1)
    app = _bundle_app(chrome) if (sys.platform == "darwin" if mac is None else mac) else None
    if app is not None:
        pid = _abrir_por_macos(app, perfil, run, espera_pid_s)
    else:
        pid = popen(_orden(chrome, perfil), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).pid
    archivo_pid().write_text(str(pid), encoding="utf-8")
    if app is not None and otro_chrome_abierto(perfil, run):
        log.warning("Hay otro Google Chrome abierto: la ventana de Facebook puede quedar detrás. Que lo cierren (Cmd+Q).")
    _traer_al_frente()
    log.info("Ventana de inicio de sesión abierta")
    return pid


def _pid_vivo(pid: int) -> bool:
    import os

    if sys.platform.startswith("win"):
        return _chrome_nuestro_windows(pid)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _chrome_nuestro_windows(pid: int) -> bool:
    """Windows: ¿el pid es el Chrome de inicio de sesión de ESTE bot? (11 dic) Windows reutiliza los pid enseguida y
    el bot de TikTok abre y cierra Chromes todo el rato: con solo «¿existe el pid?», un Chrome de TikTok podía heredar
    el pid viejo. El agente creía la ventana abierta (no trabajaba) y «Ya entré» cerraba el Chrome de TikTok. Se mira
    que su línea de órdenes lleve nuestro perfil. Si no se puede preguntar (PowerShell falla), basta con que exista."""
    from bot.agente import navegador

    r = subprocess.run(["powershell", "-NoProfile", "-Command",
                        f"(Get-CimInstance Win32_Process -Filter 'ProcessId={int(pid)}').CommandLine"],
                       capture_output=True, text=True, errors="replace", **sin_ventana(), check=False)
    if r.returncode == 0:
        return f"--user-data-dir={navegador.carpeta_perfil()}".lower() in (r.stdout or "").lower()
    r = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/NH"], capture_output=True, text=True,
                       **sin_ventana(), check=False)
    return str(pid) in r.stdout


def _lista_cdp(puerto: int) -> list:
    """Lo que tiene abierto el Chrome de inicio de sesión (pestañas, service workers…), por su puerto local."""
    import urllib.request

    with urllib.request.urlopen(f"http://127.0.0.1:{puerto}/json/list", timeout=ESPERA_LISTA_S) as r:  # noqa: S310
        datos = json.loads(r.read().decode("utf-8"))
    if not isinstance(datos, list):
        raise ValueError("respuesta rara de /json/list")
    return datos


def pestanas_abiertas(lista=_lista_cdp) -> int | None:
    """Pestañas del Chrome de inicio de sesión. None = no se puede saber (sin puerto, o no contesta)."""
    from bot.agente import navegador

    try:
        primera = (navegador.carpeta_perfil() / ARCHIVO_PUERTO).read_text(encoding="utf-8").splitlines()[0]
        puerto = int(primera.strip())
    except (OSError, ValueError, IndexError):
        return None
    if not 0 < puerto < 65536:
        return None
    try:
        objetivos = lista(puerto)
    except Exception as e:  # noqa: BLE001 — Chrome arrancando, cerrándose…: no se sabe
        log.debug("No se pudieron contar las pestañas de la ventana de inicio de sesión: %s", e)
        return None
    return sum(1 for o in objetivos if isinstance(o, dict) and o.get("type") == "page")


def ventana_abierta(lista=_lista_cdp) -> bool:
    """¿Sigue abierta la ventana de inicio de sesión? Su Chrome vivo y con alguna pestaña. En Mac, cerrar la ventana
    con el botón rojo deja Chrome abierto sin pestañas: eso cuenta como cerrada (CONTRATOS §15.3)."""
    try:
        pid = int(archivo_pid().read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        return False
    if not _pid_vivo(pid):
        archivo_pid().unlink(missing_ok=True)  # 11 dic: un pid viejo no se guarda (Windows lo reutiliza)
        return False
    if pestanas_abiertas(lista) == 0:
        log.info("La ventana de inicio de sesión ya no tiene pestañas: se da por cerrada")
        return False
    return True


def cerrar_si_sin_pestanas(lista=_lista_cdp) -> bool:
    """Mac: tras el botón rojo, el Chrome de inicio de sesión sigue vivo, sin pestañas, y con el perfil ocupado (el
    navegador del bot no podría abrirlo). Se cierra con un cierre normal. Solo si se pudo preguntar a ESE Chrome por
    su puerto y dijo que no tiene pestañas (un pid viejo podría ser ya de otro programa)."""
    try:
        pid = int(archivo_pid().read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        return False
    if not _pid_vivo(pid) or pestanas_abiertas(lista) != 0:
        return False
    log.info("Se cierra el Chrome de inicio de sesión que quedó sin pestañas")
    return cerrar_ventana(espera_s=10)


def cerrar_ventana(espera_s: float = 20) -> bool:
    """«Ya entré» en el panel: cierra el Chrome de inicio de sesión con un cierre normal (guarda las cookies)."""
    import os
    import signal

    try:
        pid = int(archivo_pid().read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        return False
    if not _pid_vivo(pid):
        archivo_pid().unlink(missing_ok=True)
        return False
    if sys.platform.startswith("win"):
        subprocess.run(["taskkill", "/PID", str(pid)], capture_output=True, **sin_ventana(), check=False)  # sin /F: como pulsar X
    else:
        os.kill(pid, signal.SIGTERM)
    limite = time.monotonic() + espera_s
    while time.monotonic() < limite and _pid_vivo(pid):
        time.sleep(0.5)
    if sys.platform.startswith("win") and _pid_vivo(pid):
        # 11 dic: si no se cerró, se fuerza (como hace el instalador). Abierto, se queda con el perfil y el agente no
        # puede abrir su Chrome ni comprobar la sesión: el perfil no detectaba la cuenta ni empezaba a trabajar.
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(pid)], capture_output=True, **sin_ventana(), check=False)
    archivo_pid().unlink(missing_ok=True)
    return True


def iniciar_sesion(espera_perfil_s: float = 0) -> None:  # pragma: no cover — abre Chrome de verdad
    """Botón INICIAR-SESION: abre la ventana y espera a que la persona la cierre (o pulse Enter aquí)."""
    import threading

    abrir_ventana(espera_perfil_s)
    print("Se ha abierto Chrome con el perfil del bot.", flush=True)
    print("1. Entra en Facebook con la cuenta del perfil (contraseña y código, tú mismo).", flush=True)
    print("   Mejor con correo y contraseña que con el QR. Si usas el QR: Bluetooth encendido en los dos y, si la Mac",
          flush=True)
    print("   pregunta si «Google Chrome» puede usar Bluetooth, «Permitir».", flush=True)
    print("2. Marca «Confiar en este navegador» y, si lo pide, pon el PIN de los chats.", flush=True)
    print("3. Cuando veas tu cuenta, vuelve a esta ventana y pulsa Enter (o cierra ese Chrome).", flush=True)
    listo = threading.Event()
    if sys.stdin is not None and sys.stdin.isatty():
        threading.Thread(target=lambda: (sys.stdin.readline(), listo.set()), daemon=True).start()
    try:
        while ventana_abierta() and not listo.is_set():
            time.sleep(0.5)
    finally:
        cerrar_ventana()
    print("Listo. La sesión queda guardada en el perfil del bot.")


# Proceso principal de Google Chrome (no los Helpers ni Chrome for Testing).
_RE_CHROME_PRINCIPAL = re.compile(r"Google Chrome\.app/Contents/MacOS/Google Chrome(?:\s|$)")


def otro_chrome_abierto(perfil: Path, run=None) -> bool:
    """Mac: ¿hay un Google Chrome abierto que NO es el del perfil del bot? Si lo hay, macOS activa ese al traer
    Chrome al frente y la ventana de Facebook queda detrás (5 dic). Nunca se cierra el Chrome de la persona."""
    run = run or subprocess.run
    try:
        r = run(["ps", "-axww", "-o", "pid=,command="], capture_output=True, text=True, check=False)
    except OSError:
        return False
    propio = f"--user-data-dir={perfil}"
    for linea in (r.stdout or "").splitlines():
        if _RE_CHROME_PRINCIPAL.search(linea) and propio not in linea:
            return True
    return False


def _traer_al_frente(run=None, intentos: int = 3, pausa_s: float = 1) -> None:
    """Mac: trae Google Chrome al frente por su bundle id. `open -n -a` desde un proceso de fondo no lo hace
    (5 dic). Se reintenta: recién abierto, Chrome a veces aún no acepta la orden."""
    if sys.platform != "darwin":
        return
    run = run or subprocess.run
    for _ in range(intentos):
        time.sleep(pausa_s)
        run(["osascript", "-e", 'tell application id "com.google.Chrome" to activate'],
            capture_output=True, check=False)
