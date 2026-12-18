"""Vigilante de cuelgues del agente (copiado del bot de TikTok, D68; adaptado: la computadora no tiene base).

- El agente da un «toque» (`latido()`) en cada vuelta del bucle, mientras espera al VPS y en cada paso dentro de
  Facebook (cada vez que el vigía revisa la página).
- Un hilo aparte mira cada 30 s. Si pasan `LIMITE` (3 min, Plan 2.0) sin ningún toque, el agente está colgado: apunta dónde
  estaba (archivo `cuelgues.log` de su carpeta de datos), cierra su Chrome y sale. El arranque automático lo reabre.
- No duplica nada: un trabajo cortado a medias se queda en el diario y se devuelve como incierto o «antes de enviar»
  según conste (ver bucle.py). El VPS, por su parte, lo da por caducado.
- El latido dice cuántos cuelgues hubo en 24 h: el VPS avisa a soporte si son 3 o más.
"""

from __future__ import annotations

import logging
import os
import signal
import subprocess
import sys
import threading
import time
import traceback
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path

from bot.agente.procesos import sin_ventana

log = logging.getLogger("bot.agente.vigilante")

LIMITE = 3 * 60  # segundos sin ningún toque = colgado (Plan 2.0: antes 10 min)
CADA = 30  # cada cuánto mira el hilo
CODIGO_SALIDA = 3  # «reiniciado por cuelgue»
ESPERA_CIERRE_S = 10  # lo que se deja a Chrome para cerrarse bien (guarda las cookies) antes de forzarlo
ARCHIVO = "cuelgues.log"


class Vigilante:
    def __init__(self, limite: float = LIMITE, reloj: Callable[[], float] = time.monotonic):
        self.limite, self.reloj = limite, reloj
        self._ultimo = reloj()
        self._hilo: threading.Thread | None = None

    def latido(self) -> None:
        self._ultimo = self.reloj()

    def sin_toques(self) -> float:
        return self.reloj() - self._ultimo

    def colgado(self) -> bool:
        return self.sin_toques() > self.limite

    def empezar(self, al_colgarse: Callable[[str], None], cada: float = CADA, dormir=time.sleep) -> None:
        """Arranca el hilo vigilante (una sola vez). `al_colgarse(pila)` recibe dónde estaba atascado el agente."""
        if self._hilo is not None:
            return
        self.latido()
        hilo_principal = threading.main_thread()

        def vigilar() -> None:
            while True:
                antes = self.reloj()
                dormir(cada)
                if self.reloj() - antes > self.limite:
                    # La computadora estuvo dormida (en Windows ese tiempo cuenta): no es un cuelgue.
                    self.latido()
                    continue
                if self.colgado():
                    al_colgarse(pila_de(hilo_principal))
                    return

        self._hilo = threading.Thread(target=vigilar, name="vigilante-cuelgues", daemon=True)
        self._hilo.start()


VIGILANTE = Vigilante()


def latido() -> None:
    VIGILANTE.latido()


def pila_de(hilo: threading.Thread) -> str:
    marco = sys._current_frames().get(hilo.ident) if hilo.ident is not None else None
    if marco is None:
        return "(no se pudo leer dónde estaba)"
    return "".join(traceback.format_stack(marco)[-12:])


# ---------------------------------------------------------------- apuntar y contar (sin base: un archivo)


def apuntar_cuelgue(carpeta: Path, minutos: float, pila: str, ahora: datetime | None = None) -> None:
    """Una línea por cuelgue: «momento ISO<TAB>minutos». La pila va al log (puede ser larga)."""
    momento = (ahora or datetime.now(UTC)).isoformat(timespec="seconds")
    try:
        carpeta.mkdir(parents=True, exist_ok=True)
        with open(carpeta / ARCHIVO, "a", encoding="utf-8") as f:
            f.write(f"{momento}\t{minutos:.0f}\n")
    except OSError as e:  # sin apuntarlo también hay que reiniciar
        log.error("No se pudo apuntar el cuelgue: %s", e)
    log.error("Cuelgue: sin avanzar %.0f min; estaba en:\n%s", minutos, pila[:4000])


def cuelgues_24h(carpeta: Path, ahora: datetime | None = None) -> int:
    ahora = ahora or datetime.now(UTC)
    try:
        lineas = (carpeta / ARCHIVO).read_text(encoding="utf-8").splitlines()
    except OSError:
        return 0
    n = 0
    for linea in lineas:
        try:
            if ahora - datetime.fromisoformat(linea.split("\t", 1)[0]) <= timedelta(hours=24):
                n += 1
        except ValueError:
            continue
    return n


# ---------------------------------------------------------------- salir a la fuerza (agente de verdad)


def _descendientes(pid: int) -> list[int]:
    todos, pendientes = [], [pid]
    while pendientes:
        r = subprocess.run(["pgrep", "-P", str(pendientes.pop())], capture_output=True, text=True, check=False)
        hijos = [int(x) for x in r.stdout.split() if x.isdigit()]
        todos += hijos
        pendientes += hijos
    return todos


def _vivo(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def cerrar_procesos_del_agente(espera_s: float = ESPERA_CIERRE_S) -> None:  # pragma: no cover — cierra procesos reales
    """Cierra el Chrome del agente (y sus procesos hijos). Nunca toca el Chrome personal del cliente."""
    if sys.platform == "win32":
        subprocess.run(["taskkill", "/T", "/PID", str(os.getpid())], capture_output=True, **sin_ventana(), check=False)
        time.sleep(espera_s)
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(os.getpid())], capture_output=True, **sin_ventana(), check=False)
        return
    hijos = _descendientes(os.getpid())
    for pid in hijos:
        try:
            os.kill(pid, signal.SIGTERM)
        except OSError:
            pass
    limite = time.monotonic() + espera_s
    while time.monotonic() < limite and any(_vivo(p) for p in hijos):
        time.sleep(0.5)
    for pid in hijos:
        if _vivo(pid):
            try:
                os.kill(pid, signal.SIGKILL)
            except OSError:
                pass


def reiniciar_por_cuelgue(carpeta: Path) -> Callable[[str], None]:  # pragma: no cover — sale del proceso
    def al_colgarse(pila: str) -> None:
        apuntar_cuelgue(carpeta, VIGILANTE.sin_toques() / 60, pila)
        logging.shutdown()
        try:
            cerrar_procesos_del_agente()
        except Exception:  # noqa: BLE001, S110 — salir es lo importante
            pass
        os._exit(CODIGO_SALIDA)

    return al_colgarse
