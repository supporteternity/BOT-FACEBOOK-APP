"""Cerebro del perfil personal en el VPS (DISENO-PERFIL.md §2; CONTRATOS.md §9). Fase P2: sin navegador.

El VPS decide; la computadora del cliente (el agente, `bot/agente/`) ejecuta. Aquí viven la API que usa el agente
(`api`), la cola de trabajos (`trabajos`), el adaptador que `procesar` usa como si fuera Graph (`remoto`), la
vinculación (`vinculo`), el estado de la computadora (`computadora`) y el proceso `perfil` (`bucle`, con `freno`,
`ritmo`, `detector` y `bandeja`).
"""

from __future__ import annotations

PROTOCOLO = 1  # versión del protocolo PC ↔ VPS (CONTRATOS §9). Igual que `bot.agente.PROTOCOLO`.
VERSION_MINIMA_AGENTE = "2.0.0"  # la sube cada versión del VPS que necesita un agente más nuevo. Plan 2.0: los
# trabajos cambiaron (responder devuelve `via`/`existe`; sin `dm_ya_enviado` ni `ya_respondido`)


def version_tupla(texto: str | None) -> tuple[int, ...] | None:
    """«1.2.3» → (1, 2, 3). None si no es una versión."""
    partes = (texto or "").strip().split(".")
    if not 1 <= len(partes) <= 4 or not all(p.isdigit() and len(p) <= 6 for p in partes):
        return None
    return tuple(int(p) for p in partes)
