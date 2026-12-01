"""Logs en JSON (una línea por evento) con rotación 10 MB × 5, en `logs/` de la carpeta de datos."""

from __future__ import annotations

import json
import logging
import sys
from datetime import UTC, datetime
from logging.handlers import RotatingFileHandler
from pathlib import Path

TAMANO = 10 * 1024 * 1024
COPIAS = 5
_ESTANDAR = set(vars(logging.LogRecord("", 0, "", 0, "", None, None))) | {"message", "asctime"}


class FormatoJSON(logging.Formatter):
    def format(self, r: logging.LogRecord) -> str:
        datos = {
            "momento": datetime.fromtimestamp(r.created, UTC).isoformat(timespec="seconds"),
            "nivel": r.levelname,
            "origen": r.name,
            "mensaje": r.getMessage(),
        }
        datos.update({k: v for k, v in vars(r).items() if k not in _ESTANDAR})
        if r.exc_info:
            datos["error"] = self.formatException(r.exc_info)
        return json.dumps(datos, ensure_ascii=False, default=str)


def configurar(carpeta: Path, consola: bool | None = None, nombre: str = "bot.log",
               origenes: tuple[str, ...] = ("bot",)) -> logging.Logger:
    """`consola=None`: también en pantalla solo si hay una terminal. Auditoría 29 nov #10: como servicio la salida va
    a logs/bot.salida.log (launchd, pythonw), que no rota; copiar ahí cada línea lo hacía crecer sin tope.
    Cada proceso escribe su archivo (`trabajar` → bot.log, `web` → web.log): RotatingFileHandler no se puede
    compartir entre procesos. `origenes`: los loggers que van a ese archivo."""
    if consola is None:
        consola = sys.stdout is not None and sys.stdout.isatty()
    carpeta.mkdir(parents=True, exist_ok=True)
    limpiar(origenes)
    archivo = RotatingFileHandler(carpeta / nombre, maxBytes=TAMANO, backupCount=COPIAS, encoding="utf-8")
    archivo.setFormatter(FormatoJSON())
    pantalla = None
    if consola:
        pantalla = logging.StreamHandler(sys.stdout)
        pantalla.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s", "%H:%M:%S"))
    for origen in origenes:
        log = logging.getLogger(origen)
        log.setLevel(logging.INFO)
        log.addHandler(archivo)
        if pantalla:
            log.addHandler(pantalla)
    return logging.getLogger(origenes[0])


def limpiar(origenes: tuple[str, ...] = ("bot",)) -> None:
    for origen in origenes:
        log = logging.getLogger(origen)
        for h in list(log.handlers):
            h.close()
            log.removeHandler(h)
