"""Ayuda común para lanzar órdenes del sistema (auditoría #32)."""

from __future__ import annotations

import subprocess
import sys

# subprocess.CREATE_NO_WINDOW solo existe en Windows; su valor, para poder probarlo en Mac.
CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)


def sin_ventana() -> dict:
    """Argumentos para subprocess.run / Popen: `subprocess.run([...], **procesos.sin_ventana())`.
    En Windows, el bot y el panel corren con pythonw.exe (sin consola) y cada orden de consola que lanzan
    (schtasks, tasklist, taskkill, powershell) abría una ventana negra un instante: CREATE_NO_WINDOW lo evita.
    En Mac no hace falta nada. No se usa con lo que sí tiene que verse (el Chrome de «Iniciar sesión»)."""
    return {"creationflags": CREATE_NO_WINDOW} if sys.platform == "win32" else {}
