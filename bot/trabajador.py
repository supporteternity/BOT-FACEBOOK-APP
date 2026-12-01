"""Proceso «trabajar» (CONTRATOS.md §5): la cola de trabajo. ESQUELETO: lo implementa la fase 2.

Latido en `estado_bot`, pausa desde el panel, tope diario, escalera de pausas por el límite de Meta y llamadas a
`procesar.procesar_lote` / `procesar.procesar_mensajes`.
"""

from __future__ import annotations

import threading

from bot import graph


def bucle(parar: threading.Event, graph_factory=graph.desde_entorno) -> None:
    """Trabaja hasta que `parar` se active."""
    raise NotImplementedError
