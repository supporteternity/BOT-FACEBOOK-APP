"""Freno (copiado del bot de TikTok y reducido). Ante la duda, parar; nunca resolver nada solo.

Modos de `estado_bot.modo` (CONTRATOS.md §5): `activo`, `pausado`, `parado_revision`, `token_invalido`,
`limite_meta` (y `apagado` desde el panel).

| Situación                                   | Modo              | Quién lo quita                                  |
|---------------------------------------------|-------------------|-------------------------------------------------|
| Meta: falta permiso (200, 10904, 3, 10…)     | `parado_revision` | solo a los 15 min (Página) o «Reanudar»         |
| Meta: token inválido o caducado              | `token_invalido`  | solo a los 15 min (Página), «Reanudar» o token  |
| Meta: límite de envíos (613, 4, 32)          | `limite_meta`     | solo, al pasar `frenado_hasta` (`estado`)       |

Quién pone cada modo lo decide `bot/procesar.py` / `bot/trabajador.py`; aquí está lo común: qué modos paran al bot,
la vuelta sola a `activo` al acabar la espera y «Reanudar». Cada caso devuelve una `Alerta` para el email.

«Que el bot no se frene» (CONTRATOS §12): en la Página (`canal.sigue_solo`), `parado_revision` y `token_invalido` se
ponen con `frenado_hasta` (15 min) y vuelven solos a `activo` al pasar, para probar otra vez (evento
`reintento_meta`). En el perfil siguen esperando a una persona.

Cada canal tiene su fila de `estado_bot` (`Freno(conn, canal)`; la Página, la 1; el perfil, la 2) y sus eventos llevan
su `plataforma`. El freno de un canal nunca toca la fila del otro.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import datetime

from bot.canal import PAGINA, Canal
from bot.ritmo import _fecha, iso

# Modos en que el bot no escribe a nadie hasta que pase algo (una espera o una persona). «Apagar» y «Encender» no
# los borran: si no, apagar y encender saltaría una parada sin resolver.
MODOS_PARADO = ("parado_revision", "token_invalido", "limite_meta")
# Los que solo quita una persona.
MODOS_PERSONA = ("parado_revision", "token_invalido")


@dataclass(frozen=True)
class Alerta:
    tipo: str  # frenado | necesita_persona
    asunto: str
    cuerpo: str
    captura: str | None = None


@dataclass(frozen=True)
class Resultado:
    modo: str
    hasta: datetime | None = None
    alerta: Alerta | None = None


class Freno:
    def __init__(self, conn: sqlite3.Connection, canal: Canal = PAGINA):
        self.conn = conn
        self.canal = canal

    def _evento(self, tipo: str, detalle: str, ahora: datetime) -> None:
        self.conn.execute("INSERT INTO eventos (tipo, detalle, creado_en, plataforma) VALUES (?, ?, ?, ?)",
                          (tipo, detalle, iso(ahora), self.canal.plataforma))

    def _poner_modo(self, modo: str, hasta: datetime | None, mensaje: str) -> None:
        self.conn.execute(
            "UPDATE estado_bot SET modo = ?, frenado_hasta = ?, mensaje = ? WHERE id = ?",
            (modo, iso(hasta) if hasta else None, mensaje, self.canal.fila_estado),
        )

    def estado(self, ahora: datetime) -> Resultado:
        """Modo actual. Si la espera de `limite_meta` ya pasó, vuelve a `activo` (y lo apunta). (El fin de la espera
        del perfil, `frenado`, lo decide su propio freno, fase P2.)"""
        e = self.conn.execute("SELECT modo, frenado_hasta FROM estado_bot WHERE id = ?",
                              (self.canal.fila_estado,)).fetchone()
        if e["modo"] == "limite_meta" and e["frenado_hasta"] and ahora >= _fecha(e["frenado_hasta"]):
            with self.conn:
                self._evento("reanudar", "fin de la espera por el límite de Meta", ahora)
                self._poner_modo("activo", None, "Activo")
            return Resultado("activo")
        if (self.canal.sigue_solo and e["modo"] in MODOS_PERSONA and e["frenado_hasta"]
                and ahora >= _fecha(e["frenado_hasta"])):
            with self.conn:
                self._evento("reintento_meta", f"se prueba otra vez solo ({e['modo']})", ahora)
                self._poner_modo("activo", None, "Activo")
            return Resultado("activo")
        hasta = _fecha(e["frenado_hasta"]) if e["frenado_hasta"] else None
        return Resultado(e["modo"], hasta)

    def poner(self, modo: str, ahora: datetime, mensaje: str, evento: str, detalle: str,
              hasta: datetime | None = None) -> None:
        """Pone el bot en `modo` y apunta el evento, juntos (lo usan `procesar` y `trabajador`)."""
        from bot import db

        with db.junto(self.conn):
            self._evento(evento, detalle, ahora)
            self._poner_modo(modo, hasta, mensaje)

    def reanudar_manual(self, ahora: datetime) -> None:
        """Una persona pulsa «Reanudar» en el panel (tras resolver lo que paró al bot)."""
        with self.conn:
            self._evento("reanudar", "reanudado a mano desde el panel", ahora)
            self._poner_modo("activo", None, "Activo")
