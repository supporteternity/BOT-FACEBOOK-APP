"""Reglas de un comentario (copiado del bot de TikTok y reducido a lo genérico).

Lo que decide si a un comentario se le contesta, sin llamar a Meta:
- `es_propio`: lo escribió la propia Página.
- `es_equipo`: lo escribió alguien de `cuentas_equipo` (por nombre o id, sin mayúsculas ni tildes; en el perfil,
  el número o el alias con o sin `perfil:`).
- `es_ofensivo`: lleva alguna de `palabras_ofensivas` como palabra entera (sin mayúsculas ni tildes).
- `ya_atendido`: esa persona ya recibió un DM en esa publicación (una vez por persona y publicación; lo garantiza
  también el índice único `un_dm_por_persona_y_post`).
- Escalera de pausas cuando Meta dice «límite de envíos» (códigos 613, 4, 32): 1 h → 4 h → 24 h y se queda en 24 h
  (`duracion_pausa`). Cuándo sube y cuándo vuelve a empezar lo decide el proceso «trabajar».

La máquina de estados de un comentario vive en `bot/procesar.py` (CONTRATOS.md §2 y §5).
"""

from __future__ import annotations

import re
import sqlite3
import unicodedata
from datetime import timedelta

# Estados en los que la persona ya recibió el DM de esa publicación (los mismos del índice único).
CON_DM = ("dm_enviado", "completado")
# Motivos de `saltado` (CONTRATOS §2).
MOTIVOS_SALTO = ("propio", "equipo", "ofensivo", "ya_atendido", "respuesta_a_comentario", "publicacion_inactiva",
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


def _sin_prefijo_perfil(valor: str) -> str:
    """«perfil:123» → «123»; «perfil:u:ana.lopez» y «u:ana.lopez» → «ana.lopez» (ya normalizados)."""
    return valor.removeprefix(PREFIJO_PERFIL).removeprefix(PREFIJO_ALIAS)


def _id_de_perfil(entrada: str) -> str | None:
    """La entrada de `cuentas_equipo` como número o alias del perfil, si tiene forma de id: con `perfil:`, `u:` o
    `@` delante, solo dígitos o con un punto (los nombres visibles no llevan). Un nombre suelto («Salvaje») no:
    si no, un desconocido con alias `salvaje` en el perfil se saltaría como equipo (revisión P5, D4)."""
    e = " ".join(_normalizar(entrada.strip()).split())
    if e.startswith(("@", PREFIJO_PERFIL, PREFIJO_ALIAS)):
        return _sin_prefijo_perfil(e.lstrip("@")) or None
    if " " not in e and (e.isdigit() or "." in e):
        return e
    return None


def es_equipo(user_id: str | None, nombre: str | None, equipo: list[str]) -> bool:
    """¿Lo escribió alguien del equipo? `equipo` admite ids de Facebook o nombres visibles.
    En el perfil (ids `perfil:<número>` o `perfil:u:<alias>`), la lista vale con el número, o con el alias con
    `@`/`perfil:`/`u:` delante (o con un punto), como `perfil_usuarios_prueba` (ver `procesar.es_usuario_prueba`)."""
    entradas = [e for e in equipo if e and e.strip()]
    lista = {_nombre(e) for e in entradas}
    if not lista or not (user_id or nombre):
        return False
    uid = _nombre(user_id)
    candidatos = {uid, _nombre(nombre)} - {""}
    if candidatos & lista:
        return True
    if uid.startswith(PREFIJO_PERFIL):
        ids = {i for i in (_id_de_perfil(e) for e in entradas) if i}
        return _sin_prefijo_perfil(uid) in ids
    return False


def es_ofensivo(texto: str | None, palabras: list[str]) -> bool:
    if not texto:
        return False
    limpio = _normalizar(texto)
    return any(re.search(rf"(?<!\w){re.escape(_normalizar(p))}(?!\w)", limpio) for p in palabras if p.strip())


def ya_atendido(conn: sqlite3.Connection, user_id: str | None, post_id: str, sin: str | None = None) -> bool:
    """¿Esa persona ya recibió un DM en esa publicación? `sin`: el comentario que se está mirando (no cuenta).
    También cuenta un comentario con `dm_en` aunque después quedara `fallido` (la pública falló: el DM sí llegó) y uno
    con el DM «en el aire» (`motivo = 'dm_incierto'`): puede que le llegara. Y uno con `dm_texto_id` (se le escribió,
    aunque saliera un aviso después, CONTRATOS §29; o, en el perfil, su DM quedó sin confirmar y se le contestó con
    `respuesta_error`: `completado_error` con `dm_texto_id`, CONTRATOS §41). Nunca se arriesga un segundo DM."""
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
