"""Agente del perfil: corre en la computadora del cliente (`python -m bot agente`). DISENO-PERFIL.md §2.7 y §3.

- El VPS decide; el agente ejecuta. No tiene base de datos ni toma decisiones sobre comentarios o personas.
- Pide un trabajo al VPS, lo hace en Chrome (Playwright) y devuelve el resultado. Un trabajo a la vez.
- Sus datos (perfil de Chrome, `agente.env` con el token, capturas, logs y el diario de trabajos) viven en su
  carpeta de datos, nunca dentro del código. El protocolo con el VPS está escrito en `PROTOCOLO.md`.

Este módulo no importa Playwright: así el VPS y los tests sin Chrome pueden importar `bot.agente`.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

from dotenv import dotenv_values

from bot import __version__

VERSION = __version__  # la del código instalado: va en cada petición y en el latido
PROTOCOLO = 1  # versión del protocolo PC ↔ VPS (§2.7). Sube solo si cambia el formato.

# Carpeta de datos del agente. Se puede cambiar con esta variable (tests, pruebas). Nunca dentro del código.
VAR_CARPETA = "BOT_FB_AGENTE_DATOS"
NOMBRE_APP = "Bot Facebook Perfil"
ARCHIVO_AJUSTES = "agente.env"
# Claves de `agente.env` (las escribe el instalador al vincular; el agente solo las lee).
CLAVE_URL = "PERFIL_VPS_URL"
CLAVE_TOKEN = "PERFIL_AGENTE_TOKEN"


def carpeta_datos(crear: bool = False) -> Path:
    """Mac: ~/Library/Application Support/Bot Facebook Perfil. Windows: %LOCALAPPDATA%\\Bot Facebook Perfil.
    Otro sistema: ~/.bot-facebook-perfil. `BOT_FB_AGENTE_DATOS` manda sobre todo."""
    propia = os.environ.get(VAR_CARPETA)
    if propia:
        ruta = Path(propia)
    elif sys.platform == "darwin":
        ruta = Path.home() / "Library" / "Application Support" / NOMBRE_APP
    elif sys.platform == "win32":
        ruta = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local") / NOMBRE_APP
    else:
        ruta = Path.home() / ".bot-facebook-perfil"
    if crear:
        ruta.mkdir(mode=0o700, parents=True, exist_ok=True)  # solo para su usuario: lleva el token y las cookies
    return ruta


def leer_ajustes() -> dict[str, str]:
    """`agente.env`: dirección del panel y token. Vacío si aún no está vinculado. Nunca se escribe en un log."""
    archivo = carpeta_datos() / ARCHIVO_AJUSTES
    if not archivo.is_file():
        return {}
    return {k: (v or "").strip() for k, v in dotenv_values(archivo).items() if k}


def guardar_ajustes(valores: dict[str, str]) -> Path:
    """Escribe `agente.env` (solo para su usuario). Lo usa el alta (vincular); conserva las claves que no cambian."""
    carpeta = carpeta_datos(crear=True)
    actuales = leer_ajustes()
    actuales.update({k: str(v) for k, v in valores.items()})
    archivo = carpeta / ARCHIVO_AJUSTES
    tmp = archivo.with_suffix(".tmp")
    tmp.write_text("".join(f"{k}={v}\n" for k, v in actuales.items()), encoding="utf-8")
    try:
        os.chmod(tmp, 0o600)
    except OSError:  # Windows: la carpeta ya es solo del usuario
        pass
    os.replace(tmp, archivo)
    return archivo
