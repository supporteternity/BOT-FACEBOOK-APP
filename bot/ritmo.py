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


def cupo_dm(conn: sqlite3.Connection, ahora: datetime) -> Decision:
    """¿Queda cupo de mensajes privados en las últimas 24 h? Si no, hasta cuándo esperar."""
    tope = config.leer(conn, "tope_diario_dm")
    enviados = dm_ultimas_24h(conn, ahora)
    if len(enviados) < tope:
        return Decision(True)
    primera = enviados[0] if enviados else ahora
    return Decision(False, primera + timedelta(hours=24, seconds=1), "tope_dia")
