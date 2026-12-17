"""Reglas de un comentario (copiado del bot de TikTok y reducido a lo genérico).

Lo que decide si a un comentario se le contesta, sin llamar a Meta:
- `es_propio`: lo escribió la propia Página.
- Plan 2.0 (P5): ya no se saltan las cuentas del equipo ni los comentarios con palabras ofensivas.
- `ya_atendido`: esa persona ya recibió un DM en esa publicación (una vez por persona y publicación; lo garantiza
  también el índice único `un_dm_por_persona_y_post`).
- Escalera de pausas cuando Meta dice «límite de envíos» (códigos 613, 4, 32): 1 h → 4 h → 24 h y se queda en 24 h
  (`duracion_pausa`). Cuándo sube y cuándo vuelve a empezar lo decide el proceso «trabajar».

La máquina de estados de un comentario vive en `bot/procesar.py` (CONTRATOS.md §2 y §5).
"""

from __future__ import annotations

import sqlite3
import unicodedata
from datetime import timedelta

# Estados en los que la persona ya recibió el DM de esa publicación (los mismos del índice único).
CON_DM = ("dm_enviado", "completado")
# Motivos de `saltado` (CONTRATOS §2). "no_esta" ya no lo asigna nadie: queda por las filas viejas de la base,
# igual que "equipo" y "ofensivo" (quitados en el Plan 2.0 P5), que el panel ya no muestra con etiqueta propia.
MOTIVOS_SALTO = ("propio", "ya_atendido", "respuesta_a_comentario", "publicacion_inactiva",
                 "caducado", "comentario_borrado", "no_esta")
PAUSAS_LIMITE = (timedelta(hours=1), timedelta(hours=4), timedelta(hours=24))


def _normalizar(texto: str) -> str:
    sin_tildes = unicodedata.normalize("NFKD", texto)
    return "".join(c for c in sin_tildes if not unicodedata.combining(c)).casefold()


def _nombre(texto: str | None) -> str:
    return " ".join(_normalizar((texto or "").strip().lstrip("@")).split())


def es_propio(user_id: str | None, page_id: str | None) -> bool:
    """¿El comentario es de la propia Página?"""
    return bool(user_id) and bool(page_id) and str(user_id) == str(page_id)


PREFIJO_PERFIL = "perfil:"
PREFIJO_ALIAS = "u:"


def ya_atendido(conn: sqlite3.Connection, user_id: str | None, post_id: str, sin: str | None = None) -> bool:
    """¿Esa persona ya recibió un DM en esa publicación? `sin`: el comentario que se está mirando (no cuenta).
    También cuenta un comentario con `dm_en` aunque después quedara `fallido` (la pública falló: el DM sí llegó) y uno
    con el DM «en el aire» (`motivo = 'dm_incierto'`): puede que le llegara. Y uno con `dm_texto_id` (se le escribió,
    aunque saliera un aviso después, CONTRATOS §29). Nunca se arriesga un segundo DM."""
    if not user_id:
        return False
    # Plan 2.0 (data-model.md §3): con la pública antes del DM, `completado` ya no quiere decir «con DM».
    return conn.execute(
        "SELECT 1 FROM comentarios WHERE user_id = ? AND post_id = ? AND (dm_en IS NOT NULL "
        "OR dm_texto_id IS NOT NULL OR motivo = 'dm_incierto') AND id != ? LIMIT 1", (user_id, post_id, sin or "")).fetchone() is not None


def duracion_pausa(nivel: int) -> timedelta:
    """Pausa n.º `nivel` (1, 2, 3…) de la escalera: 1 h, 4 h y después siempre 24 h."""
    return PAUSAS_LIMITE[min(max(nivel, 1), len(PAUSAS_LIMITE)) - 1]


def texto_duracion(d: timedelta) -> str:
    return f"{int(d.total_seconds() // 3600)} h"
