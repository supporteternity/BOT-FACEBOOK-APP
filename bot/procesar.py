"""Flujo de un comentario y de los mensajes entrantes (CONTRATOS.md §2 y §5). ESQUELETO: lo implementa la fase 2.

Máquina de estados de `comentarios.estado`: pendiente, reintentar, dm_enviado, completado, completado_alt, saltado,
simulado, fallido. Antes de cada llamada a Graph se marca el paso en la base y se hace commit.
"""

from __future__ import annotations

import random
import sqlite3
from datetime import datetime

from bot.graph import Graph


def procesar_comentario(conn: sqlite3.Connection, graph: Graph, comment_id: str, ahora: datetime,
                        rng: random.Random) -> str:
    """Atiende un comentario de la cola. Devuelve el estado final o el nuevo."""
    raise NotImplementedError


def procesar_lote(conn: sqlite3.Connection, graph: Graph, ahora: datetime, rng: random.Random,
                  maximo: int = 10) -> int:
    """Toma de la cola por orden de llegada, como mucho `maximo`. Devuelve cuántos atendió."""
    raise NotImplementedError


def procesar_mensajes(conn: sqlite3.Connection, graph: Graph, ahora: datetime) -> int:
    """Leads básicos: un mensaje con teléfono → lead + `confirmar_numero`. Devuelve cuántos mensajes revisó."""
    raise NotImplementedError
