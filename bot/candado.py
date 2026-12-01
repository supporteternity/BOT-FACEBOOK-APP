"""Candados entre procesos, en Mac/Linux (fcntl.flock) y en Windows (msvcrt.locking).

- `tomar(ruta)`: sin esperar. Devuelve el archivo abierto (mantenerlo abierto = mantener el candado) o None si otro
  proceso ya lo tiene. Para «trabajar», «perfil» y el agente: uno solo por carpeta de datos (así nunca salen dos DMs
  a la misma persona y publicación).
- `exclusivo(ruta)`: esperando su turno, para un trozo corto (escribir el .env).

En Windows se bloquea siempre el primer byte del archivo (posición 0): todos los procesos piden el mismo byte, crezca
o no el archivo. Cerrar el archivo suelta el candado.
"""

from __future__ import annotations

import os
import sys
import time
from contextlib import contextmanager
from pathlib import Path

PAUSA_WINDOWS = 0.05  # msvcrt no sabe esperar sin límite: se reintenta cada 50 ms


def _bloquear(archivo, esperar: bool) -> None:
    """Toma el candado o lanza OSError (si no se espera y otro lo tiene)."""
    if sys.platform == "win32":
        import msvcrt

        while True:
            archivo.seek(0)
            try:
                msvcrt.locking(archivo.fileno(), msvcrt.LK_NBLCK, 1)
                return
            except OSError:
                if not esperar:
                    raise
            time.sleep(PAUSA_WINDOWS)
    import fcntl

    fcntl.flock(archivo.fileno(), fcntl.LOCK_EX | (0 if esperar else fcntl.LOCK_NB))


def _soltar(archivo) -> None:
    if sys.platform == "win32":
        import msvcrt

        archivo.seek(0)
        msvcrt.locking(archivo.fileno(), msvcrt.LK_UNLCK, 1)
        return
    import fcntl

    fcntl.flock(archivo.fileno(), fcntl.LOCK_UN)


def tomar(ruta: Path, pid: bool = True):
    """El candado de `ruta`, sin esperar. Con `pid`, deja escrito el número del proceso (solo informativo)."""
    archivo = open(ruta, "a+", encoding="utf-8")  # noqa: SIM115 — se queda abierto a propósito
    try:
        _bloquear(archivo, esperar=False)
    except OSError:
        archivo.close()
        return None
    if pid:
        try:
            archivo.seek(0)
            archivo.truncate()
            archivo.write(f"{os.getpid()}\n")
            archivo.flush()
        except OSError:
            pass  # el número es solo informativo: el candado ya está tomado
    return archivo


@contextmanager
def exclusivo(ruta: Path):
    """Uno a la vez entre procesos (y entre hilos, cada uno con su archivo): espera su turno."""
    with open(ruta, "a+", encoding="utf-8") as archivo:
        _bloquear(archivo, esperar=True)
        try:
            yield
        finally:
            _soltar(archivo)
