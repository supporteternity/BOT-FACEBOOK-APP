"""Ritmo (copiado del bot de TikTok y reducido).

En TikTok el bot imitaba a una persona (pausas, descansos, niveles de velocidad) porque manejaba Chrome. Con la Graph
API no hace falta: lo único que se controla es el **tope diario de mensajes privados** (`tope_diario_dm`, contado en
las últimas 24 h desde `acciones`). La pausa escalonada por límite de Meta (1 h → 4 h → 24 h) está en
`reglas.PAUSAS_LIMITE`.

Aquí quedan además las utilidades de fecha que usa todo el bot (`iso`, `_fecha`, `ZONA`).
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

from bot import config

ZONA = ZoneInfo(config.ZONA_HORARIA)
# Mensajes privados que cuentan para el tope diario: los que salieron de verdad (no los simulados ni los fallidos).
RESULTADOS_QUE_CUENTAN = ("ok",)


def iso(dt: datetime) -> str:
    return dt.astimezone(UTC).isoformat(timespec="seconds")


def _fecha(texto: str) -> datetime:
    dt = datetime.fromisoformat(texto)
    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)


@dataclass(frozen=True)
class Decision:
    ok: bool
    hasta: datetime | None = None  # si no se puede, a partir de cuándo volver a preguntar
    motivo: str = ""


def dm_ultimas_24h(conn: sqlite3.Connection, ahora: datetime) -> list[datetime]:
    """Momentos de los mensajes privados enviados en las últimas 24 h, del más antiguo al más nuevo."""
    marcas = ",".join("?" * len(RESULTADOS_QUE_CUENTAN))
    filas = conn.execute(
        f"SELECT hecho_en FROM acciones WHERE tipo = 'dm' AND resultado IN ({marcas}) AND hecho_en > ? "
        "ORDER BY hecho_en", (*RESULTADOS_QUE_CUENTAN, iso(ahora - timedelta(hours=24)))).fetchall()
    return [_fecha(f[0]) for f in filas]


_FILTRO_24H = (f"FROM acciones WHERE tipo = 'dm' AND resultado IN ({','.join('?' * len(RESULTADOS_QUE_CUENTAN))}) "
               "AND hecho_en > ?")


def dm_24h(conn: sqlite3.Connection, ahora: datetime) -> int:
    """Cuántos mensajes privados salieron en las últimas 24 h (la misma cuenta que `dm_ultimas_24h`, sin cargarlos)."""
    return conn.execute(f"SELECT COUNT(*) {_FILTRO_24H}",
                        (*RESULTADOS_QUE_CUENTAN, iso(ahora - timedelta(hours=24)))).fetchone()[0]


def cupo_dm(conn: sqlite3.Connection, ahora: datetime) -> Decision:
    """¿Queda cupo de mensajes privados en las últimas 24 h? Si no, hasta cuándo esperar.

    Se cuenta en SQLite y solo se lee una fecha: con el tope en 1000, cargar y leer las 1000 fechas por cada
    comentario costaba ~0,56 ms por llamada. Hay hueco cuando quedan menos que el tope: si se bajó el tope por debajo
    de lo ya enviado, eso no es cuando sale el más antiguo, sino el que ocupa el puesto `enviados - tope`.
    """
    tope = config.leer(conn, "tope_diario_dm")
    enviados = dm_24h(conn, ahora)
    if enviados < tope:
        return Decision(True)
    if not enviados:  # tope 0 y nada enviado: se vuelve a mirar mañana
        return Decision(False, ahora + timedelta(hours=24, seconds=1), "tope_dia")
    salto = max(0, enviados - max(tope, 1))  # con tope 0 no hay hueco nunca: se mira al salir el más antiguo
    fila = conn.execute(f"SELECT hecho_en {_FILTRO_24H} ORDER BY hecho_en LIMIT 1 OFFSET ?",
                        (*RESULTADOS_QUE_CUENTAN, iso(ahora - timedelta(hours=24)), salto)).fetchone()
    return Decision(False, _fecha(fila[0]) + timedelta(hours=24, seconds=1), "tope_dia")
