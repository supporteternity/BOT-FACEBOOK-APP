"""Ventana de inicio de sesión de Facebook (adaptada de `iniciar_sesion` del bot de TikTok; DISENO-PERFIL.md §6.4).

El inicio de sesión se hace en un Chrome normal, SIN Playwright, con el mismo perfil del agente (lección de TikTok:
en el Chrome controlado, la web no deja entrar). La persona está delante de la computadora: contraseña, 2FA,
«Confiar en este navegador» y el PIN de los chats, a mano. El agente nunca escribe una contraseña.

- `iniciar_sesion()`: el botón INICIAR-SESION de la computadora (bloquea hasta que se cierra la ventana).
- `abrir_ventana()` / `cerrar_ventana()`: los trabajos `abrir_sesion` y `cerrar_sesion` que manda el panel.
"""

from __future__ import annotations

import logging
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


def _orden(chrome: Path, perfil: Path) -> list[str]:
    from bot.agente.navegador import ARGS_PERFIL

    return [str(chrome), f"--user-data-dir={perfil}", *ARGS_PERFIL, URL_INICIO_SESION]


def abrir_ventana(espera_perfil_s: float = 20, popen=subprocess.Popen) -> int:
    """Abre el Chrome normal con el perfil del agente en la página de inicio de sesión y devuelve su pid.
    El Chrome de Playwright tiene que estar ya cerrado (el perfil no se puede abrir dos veces)."""
    from bot.agente import navegador

    chrome = navegador.ruta_chrome()
    if chrome is None:
        raise navegador.FaltaNavegador("No encuentro el navegador del bot. Vuelve a ejecutar el instalador.")
    perfil = navegador.carpeta_perfil()
    perfil.mkdir(parents=True, exist_ok=True)
    limite = time.monotonic() + espera_perfil_s
    while navegador._perfil_en_uso(perfil):
        if time.monotonic() >= limite:
            raise navegador.PerfilOcupado("El perfil del bot ya está abierto en otra ventana de Chrome.")
        time.sleep(1)
    proc = popen(_orden(chrome, perfil), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    archivo_pid().write_text(str(proc.pid), encoding="utf-8")
    _traer_al_frente()
    log.info("Ventana de inicio de sesión abierta")
    return proc.pid


def _pid_vivo(pid: int) -> bool:
    import os

    if sys.platform.startswith("win"):
        r = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/NH"], capture_output=True, text=True, **sin_ventana(), check=False)
        return str(pid) in r.stdout
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def ventana_abierta() -> bool:
    try:
        return _pid_vivo(int(archivo_pid().read_text(encoding="utf-8").strip()))
    except (OSError, ValueError):
        return False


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
    archivo_pid().unlink(missing_ok=True)
    return True


def iniciar_sesion(espera_perfil_s: float = 0) -> None:  # pragma: no cover — abre Chrome de verdad
    """Botón INICIAR-SESION: abre la ventana y espera a que la persona la cierre (o pulse Enter aquí)."""
    import threading

    abrir_ventana(espera_perfil_s)
    print("Se ha abierto Chrome con el perfil del bot.", flush=True)
    print("1. Entra en Facebook con la cuenta del perfil (contraseña y código, tú mismo).", flush=True)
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


def _traer_al_frente() -> None:
    if sys.platform == "darwin":
        time.sleep(2)
        subprocess.run(["osascript", "-e", 'tell application id "com.google.chrome.for.testing" to activate'],
                       capture_output=True, check=False)
