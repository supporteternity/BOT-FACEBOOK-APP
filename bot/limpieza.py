"""Poda diaria de lo que solo es registro (copiado del bot de TikTok). La llama el proceso «trabajar» una vez al día.

Se borra:
- `avisos_meta`: a los 7 días (solo sirven para ver en «Conexión» que llegan los avisos de Meta).
- `eventos`, `mensajes` y `auditoria`: a los 180 días (los mensajes llevan teléfonos; un mensaje aún sin revisar
  no se borra nunca: puede ser un lead).
- `acciones`: a los 400 días (el historial de un año sigue completo).
- `copias/`: las de más de 90 días, pero siempre quedan las 5 más recientes.
- `trabajos_perfil` terminados (`hecho`, `cancelado`, `caducado`): a los 30 días. Nunca uno pendiente o entregado.

Nunca se borra lo que sostiene las reglas: `contactos`, `comentarios` (si se borraran, un aviso repetido de Meta se
volvería a atender), `publicaciones`, `leads`, `textos`, `config` ni `usuarios`.
"""

from __future__ import annotations

import logging
import re
import sqlite3
from datetime import datetime, timedelta

from bot import config, db
from bot.ritmo import iso

log = logging.getLogger("bot.limpieza")

AVISOS_META = timedelta(days=7)
REGISTROS = timedelta(days=180)
ACCIONES = timedelta(days=400)
COPIAS = timedelta(days=90)
COPIAS_MINIMO = 5
TRABAJOS_PERFIL = timedelta(days=30)
_COPIA = re.compile(r"^bot-\d{8}.*\.db$")


def podar_base(conn: sqlite3.Connection, ahora: datetime) -> dict[str, int]:
    """Borra los registros viejos. Devuelve cuántas filas por tabla."""
    registros, acciones = iso(ahora - REGISTROS), iso(ahora - ACCIONES)
    with db.junto(conn):
        borrados = {
            "avisos_meta": conn.execute("DELETE FROM avisos_meta WHERE recibido_en < ?",
                                        (iso(ahora - AVISOS_META),)).rowcount,
            "eventos": conn.execute("DELETE FROM eventos WHERE creado_en < ?", (registros,)).rowcount,
            # Auditoría 1 dic (C5): nunca uno sin revisar (`procesado = 0`): puede llevar el teléfono de un lead.
            "mensajes": conn.execute("DELETE FROM mensajes WHERE creado_en < ? AND procesado = 1",
                                     (registros,)).rowcount,
            "auditoria": conn.execute("DELETE FROM auditoria WHERE creado_en < ?", (registros,)).rowcount,
            "acciones": conn.execute("DELETE FROM acciones WHERE hecho_en < ?", (acciones,)).rowcount,
            "trabajos_perfil": conn.execute(
                "DELETE FROM trabajos_perfil WHERE estado IN ('hecho', 'cancelado', 'caducado') "
                "AND COALESCE(terminado_en, creado_en) < ?", (iso(ahora - TRABAJOS_PERFIL),)).rowcount,
        }
    if any(borrados.values()):
        log.info("Registros viejos borrados: %s", borrados)
    return borrados


def podar_carpetas(ahora: datetime) -> dict[str, int]:
    """Borra las copias de seguridad viejas (quedan siempre las más recientes)."""
    borrados = {"copias": 0}
    carpeta = config.carpeta_datos() / "copias"
    if carpeta.is_dir():
        copias = sorted((c for c in carpeta.iterdir() if c.is_file() and _COPIA.match(c.name)),
                        key=lambda c: c.stat().st_mtime, reverse=True)
        limite = (ahora - COPIAS).timestamp()
        for copia in copias[COPIAS_MINIMO:]:
            try:
                if copia.stat().st_mtime < limite:
                    copia.unlink()
                    borrados["copias"] += 1
            except OSError as e:
                log.warning("No se pudo borrar la copia %s: %s", copia.name, e)
    if any(borrados.values()):
        log.info("Carpetas viejas borradas: %s", borrados)
    return borrados
