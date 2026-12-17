"""Ritmo del perfil (DISENO-PERFIL.md §5; CONTRATOS.md §9.5). Cuándo encarga el VPS el siguiente trabajo. El agente
solo añade el tecleo humano.

- Plan 2.0 (D3): sin descanso de noche ni descansos largos. Si Facebook avisa «vas demasiado rápido», paran los
  frenos de 24 y 48 h (`freno.py`): son de Facebook, no un descanso.
- Pausa entre comentarios: «Cada cuánto escribe» (`perfil_cada_dm`, CONTRATOS §14.1; 60 s de fábrica) ±15 s al azar
  (Plan 2.0, D2: 45-75 s), nunca menos de 30 s. Entre la respuesta pública y su DM, 5 s (`procesar.ESPERA_ANTES_DEL_DM`). También durante el calentamiento (CONTRATOS §21): el calentamiento solo limita el tope diario
  (100 → 250 → elegido, `bot.ritmo.tope_dm`), no la pausa.
- Tras un intento que no sacó nada (CONTRATOS §22): 30–60 s, sin gastar el turno.
- Lo antiguo (CONTRATOS §38 y §42): la misma pausa entre antiguos; si entra un
  comentario nuevo durante esa pausa, el siguiente paso va a los 30 s (`PAUSA_MINIMA`).
- Desborde con el perfil frenado: 20–40 s entre respuestas (el mínimo de 20 s lo pone también `procesar`).
- Lecturas de comentarios: sin tope por hora (Plan 2.0, C9: leer sin abrir la página es rápido). Bandeja: cada
  3–6 min, 20 por hora como mucho.
- Notificaciones (Plan 2.0, §4.1): cada 20–30 s, 180 por hora como mucho. Traen el `comment_id`: el comentario entra
  en la cola sin esperar a la vuelta de lectura.
"""

from __future__ import annotations

import random
import sqlite3
from datetime import datetime, timedelta

from bot import config
from bot.perfil import trabajos

PAUSA_MINIMA = timedelta(seconds=30)
AZAR_PAUSA = 15.0  # Plan 2.0 (D2): ±15 s alrededor de «Cada cuánto escribe» (antes ±50 %)
PAUSA_SIN_SALIDA = (30.0, 60.0)  # tras un intento que no sacó nada (CONTRATOS §22)
NOTIFICACIONES_CADA = (20, 30)  # Plan 2.0 (§4.1); antes (30, 60)
NOTIFICACIONES_HORA = 3600 // NOTIFICACIONES_CADA[0]  # 180: una cada 20 s cabe entera
BANDEJA_HORA = 20
BANDEJA_CADA = (3 * 60, 6 * 60)


def pausa_media(conn: sqlite3.Connection, ahora: datetime) -> timedelta:
    """La elegida en «Cada cuánto escribe», también durante el calentamiento (CONTRATOS §21)."""
    return timedelta(seconds=float(config.leer(conn, "perfil_cada_dm")))


def pausa(conn: sqlite3.Connection, ahora: datetime, rng: random.Random) -> timedelta:
    """Pausa al azar tras atender un comentario: media ±15 s (Plan 2.0, D2), nunca menos de 30 s."""
    media = pausa_media(conn, ahora).total_seconds()
    return max(PAUSA_MINIMA, timedelta(seconds=media + rng.uniform(-AZAR_PAUSA, AZAR_PAUSA)))


def pausa_sin_salida(rng: random.Random) -> timedelta:
    """Tras acciones que no sacaron nada en Facebook: no gastan el turno de un DM (CONTRATOS §22)."""
    return timedelta(seconds=rng.uniform(*PAUSA_SIN_SALIDA))


def cupo_notificaciones(conn: sqlite3.Connection, ahora: datetime) -> bool:
    return trabajos.contar_desde(conn, ("leer_notificaciones",), ahora - timedelta(hours=1)) < NOTIFICACIONES_HORA


def cada_notificaciones(rng: random.Random) -> timedelta:
    """Cada 20–30 s, al azar (Plan 2.0, §4.1)."""
    return timedelta(seconds=rng.uniform(*NOTIFICACIONES_CADA))


def cupo_bandeja(conn: sqlite3.Connection, ahora: datetime) -> bool:
    return trabajos.contar_desde(conn, ("leer_bandeja",), ahora - timedelta(hours=1)) < BANDEJA_HORA


def cada_bandeja(rng: random.Random) -> timedelta:
    return timedelta(seconds=rng.uniform(*BANDEJA_CADA))


def cada_comentarios(con_movimiento: bool, rng: random.Random) -> timedelta:
    """§36 (decisión del usuario, 15 dic): cada publicación, cada ~60 s (50–70 s), tenga o no movimiento. Cada lectura
    tarda ~25 s en el Facebook real: con muchas publicaciones, el navegador lee sin parar y cada una vuelve a tocar
    cuando le llega el turno. Antes: 3–5 min con movimiento, 6–12 min sin él."""
    return timedelta(seconds=rng.uniform(50, 70))
