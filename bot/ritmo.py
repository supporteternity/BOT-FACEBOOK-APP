"""Ritmo (copiado del bot de TikTok y reducido).

En TikTok el bot imitaba a una persona (pausas, descansos, niveles de velocidad) porque manejaba Chrome. Con la Graph
API no hace falta: lo único que se controla es el **tope diario de mensajes privados** (`tope_diario_dm`, contado en
las últimas 24 h desde `acciones`). La pausa escalonada por límite de Meta (1 h → 4 h → 24 h) está en
`reglas.PAUSAS_LIMITE`.

Cada canal cuenta solo sus DMs (`acciones.plataforma`) y lee su propio tope (CONTRATOS §8.4). El perfil, además, se
calienta: como mucho 100 al día la primera semana y 250 la segunda (respuesta del dueño, 1 dic).

Aquí quedan además las utilidades de fecha que usa todo el bot (`iso`, `_fecha`, `ZONA`).
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import UTC, datetime, time, timedelta
from zoneinfo import ZoneInfo

from bot import config
from bot.canal import PAGINA, Canal, clave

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


def _tipos(canal: Canal) -> tuple[str, ...]:
    """Acciones que cuentan para el tope del canal. En el perfil también los mensajes por Messenger (información y
    `confirmar_numero`, acciones `chat`; CONTRATOS §15, punto 5): para Facebook son mensajes igual que los DM."""
    return ("dm", "chat") if canal.nombre == "perfil" else ("dm",)


def _filtro_24h(canal: Canal) -> str:
    return (f"FROM acciones WHERE plataforma = ? AND tipo IN ({','.join('?' * len(_tipos(canal)))}) "
            f"AND resultado IN ({','.join('?' * len(RESULTADOS_QUE_CUENTAN))}) AND hecho_en > ?")


def _args_24h(canal: Canal, ahora: datetime) -> tuple:
    return (canal.plataforma, *_tipos(canal), *RESULTADOS_QUE_CUENTAN, iso(ahora - timedelta(hours=24)))


def dm_ultimas_24h(conn: sqlite3.Connection, ahora: datetime, canal: Canal = PAGINA) -> list[datetime]:
    """Momentos de los mensajes privados enviados en las últimas 24 h, del más antiguo al más nuevo."""
    filas = conn.execute(f"SELECT hecho_en {_filtro_24h(canal)} ORDER BY hecho_en", _args_24h(canal, ahora)).fetchall()
    return [_fecha(f[0]) for f in filas]


def dm_24h(conn: sqlite3.Connection, ahora: datetime, canal: Canal = PAGINA) -> int:
    """Cuántos mensajes privados salieron en las últimas 24 h (la misma cuenta que `dm_ultimas_24h`, sin cargarlos)."""
    return conn.execute(f"SELECT COUNT(*) {_filtro_24h(canal)}", _args_24h(canal, ahora)).fetchone()[0]


# Calentamiento del perfil: (días desde el primer DM, tope máximo). Era 100 la 1.ª semana y 250 la 2.ª (respuesta del
# dueño, 1 dic). Quitado por decisión del usuario (15 dic, CONTRATOS §37): vale siempre el tope elegido en el panel.
CALENTAMIENTO: tuple[tuple[timedelta, int], ...] = ()


def tope_dm(conn: sqlite3.Connection, ahora: datetime, canal: Canal = PAGINA) -> int:
    """Tope de DMs en 24 h de ese canal. En el perfil, con el calentamiento contado desde su primer DM enviado (sin
    ninguno, la primera semana)."""
    tope = config.leer(conn, clave(canal, "tope_diario_dm"))
    if canal.nombre != "perfil":
        return tope
    primero = conn.execute("SELECT MIN(hecho_en) FROM acciones WHERE plataforma = ? AND tipo IN ('dm', 'chat') "
                           "AND resultado = 'ok'", (canal.plataforma,)).fetchone()[0]
    edad = ahora - _fecha(primero) if primero else timedelta(0)
    for hasta, maximo in CALENTAMIENTO:
        if edad < hasta:
            return min(tope, maximo)
    return tope


def cupo_dm(conn: sqlite3.Connection, ahora: datetime, canal: Canal = PAGINA) -> Decision:
    """¿Queda cupo de mensajes privados en las últimas 24 h? Si no, hasta cuándo esperar.

    Se cuenta en SQLite y solo se lee una fecha: con el tope en 1000, cargar y leer las 1000 fechas por cada
    comentario costaba ~0,56 ms por llamada. Hay hueco cuando quedan menos que el tope: si se bajó el tope por debajo
    de lo ya enviado, eso no es cuando sale el más antiguo, sino el que ocupa el puesto `enviados - tope`.
    """
    tope = tope_dm(conn, ahora, canal)
    enviados = dm_24h(conn, ahora, canal)
    if enviados < tope:
        return Decision(True)
    if not enviados:  # tope 0 y nada enviado: se vuelve a mirar mañana
        return Decision(False, ahora + timedelta(hours=24, seconds=1), "tope_dia")
    salto = max(0, enviados - max(tope, 1))  # con tope 0 no hay hueco nunca: se mira al salir el más antiguo
    fila = conn.execute(f"SELECT hecho_en {_filtro_24h(canal)} ORDER BY hecho_en LIMIT 1 OFFSET ?",
                        (*_args_24h(canal, ahora), salto)).fetchone()
    return Decision(False, _fecha(fila[0]) + timedelta(hours=24, seconds=1), "tope_dia")


def fin_franja(franja: str, zona: str, ahora: datetime) -> datetime | None:
    """Si `ahora` cae dentro de la franja «HH:MM-HH:MM» (hora de `zona`; puede cruzar la medianoche), cuándo acaba;
    si no, o la franja está vacía, None."""
    if not franja:
        return None
    a, b = franja.split("-")
    inicio, fin = time.fromisoformat(a), time.fromisoformat(b)
    local = ahora.astimezone(ZoneInfo(zona))
    hora = local.time().replace(tzinfo=None)
    dentro = inicio <= hora < fin if inicio < fin else (hora >= inicio or hora < fin)
    if not dentro:
        return None
    dia = local.date() if hora < fin else local.date() + timedelta(days=1)
    return datetime.combine(dia, fin, tzinfo=local.tzinfo)


def fin_descanso(conn: sqlite3.Connection, ahora: datetime) -> datetime | None:
    """Descanso de noche de la Página (CONTRATOS §12, punto 7): ajuste `descanso` en la zona del cliente
    (`perfil_zona`, compartida con el perfil). Si ahora es hora de descanso, cuándo acaba; si no, None."""
    return fin_franja(config.leer(conn, "descanso"), config.leer(conn, "perfil_zona"), ahora)
