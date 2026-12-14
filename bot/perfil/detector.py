"""Guardar lo que el agente lee en el perfil (DISENO-PERFIL.md §3.1 y §3.2; CONTRATOS.md §9.5). La lectura la hace el
agente; guardar y decidir, el VPS. Todo con `INSERT OR IGNORE`: un resultado repetido o tardío no duplica nada.

- Publicación: `perfil:<id>`. Con `perfil_publicaciones = 'activadas'` (respuesta del dueño) nace desactivada.
- Comentario: `perfil:<post>_<id>` (ids numéricos de Facebook). Sin id numérico → no se guarda (nunca se inventa).
- Persona: `perfil:<número>`; solo con alias, `perfil:u:<alias>`. Sin ninguno → `saltado/sin_autor`.
- Respuesta a otro comentario → `es_respuesta = 1` (procesar la salta).
- Lo comentado antes de vincular el perfil → `saltado/anterior`. Sin fecha, en la primera lectura de una publicación,
  también: nunca se escribe a quien comentó antes de vincular. Así esos comentarios cuentan como conocidos.
"""

from __future__ import annotations

import logging
import re
import sqlite3
from datetime import UTC, datetime

from bot import config, db
from bot.canal import PERFIL
from bot.perfil import vinculo
from bot.ritmo import iso

log = logging.getLogger("bot.perfil.detector")

RE_ID = re.compile(r"\d{1,30}")
RE_ALIAS = re.compile(r"[A-Za-z0-9.\-_]{1,100}")
MAX_COMENTARIOS = 2000
MAX_PUBLICACIONES = 500
CONOCIDOS = 200


def _texto(valor, largo: int) -> str:
    return valor[:largo] if isinstance(valor, str) else ""


def _evento(conn: sqlite3.Connection, tipo: str, detalle: str, ahora: datetime) -> None:
    conn.execute("INSERT INTO eventos (tipo, detalle, creado_en, plataforma) VALUES (?, ?, ?, ?)",
                 (tipo, detalle[:500], iso(ahora), PERFIL.plataforma))


def guardar_publicaciones(conn: sqlite3.Connection, lista, ahora: datetime) -> int:
    """Publicaciones leídas en la biografía. Devuelve cuántas son nuevas."""
    if not isinstance(lista, list):
        return 0
    activa = 0 if config.leer(conn, "perfil_publicaciones") == "activadas" else 1
    nuevas = 0
    with db.junto(conn, inmediata=True):
        for p in lista[:MAX_PUBLICACIONES]:
            if not isinstance(p, dict) or not RE_ID.fullmatch(str(p.get("id") or "")):
                continue
            url = _texto(p.get("url"), 500)
            url = url if re.match(r"https://(www\.|m\.)?facebook\.com/", url) else None
            tipo = "reel" if p.get("tipo") == "reel" else "post"
            nuevas += conn.execute(
                "INSERT OR IGNORE INTO publicaciones (id, tipo, enlace, primera_vez, activa, plataforma) "
                "VALUES (?, ?, ?, ?, ?, ?)", (f"perfil:{p['id']}", tipo, url, iso(ahora), activa,
                                              PERFIL.plataforma)).rowcount
    return nuevas


def conocidos(conn: sqlite3.Connection, post_id: str, maximo: int = CONOCIDOS) -> list[str]:
    """Los últimos ids (solo el número del comentario) ya guardados de esa publicación: el agente para al llegar a
    uno."""
    filas = conn.execute("SELECT id FROM comentarios WHERE post_id = ? ORDER BY recibido_en DESC, id DESC LIMIT ?",
                         (post_id, maximo)).fetchall()
    return [f[0].rsplit("_", 1)[-1] for f in filas]


def _fecha(valor) -> datetime | None:
    if isinstance(valor, bool) or not isinstance(valor, int | float) or not 0 < valor < 4_102_444_800:
        return None
    return datetime.fromtimestamp(valor, UTC)


def _en_otra_publicacion(conn: sqlite3.Connection, cid: str, numero: str) -> bool:
    """¿Ese comentario (por su número de Facebook, único) ya está guardado bajo OTRA publicación? Una misma publicación
    puede salir con dos ids (foto y story, vídeo y post): guardarlo dos veces daba dos DMs y dos respuestas a la misma
    persona (CONTRATOS §29, auditoría H5)."""
    return conn.execute("SELECT 1 FROM comentarios WHERE plataforma = ? AND id LIKE ? ESCAPE '\\' AND id != ? LIMIT 1",
                        (PERFIL.plataforma, f"perfil:%\\_{numero}", cid)).fetchone() is not None


def guardar_comentarios(conn: sqlite3.Connection, post_id: str, lista, ahora: datetime) -> int:
    """Comentarios de una publicación (`post_id` = `perfil:<id>`). Devuelve cuántos son nuevos y quedan pendientes."""
    if not isinstance(lista, list) or not post_id.startswith("perfil:"):
        return 0
    vinculado = vinculo.vinculado_en(conn)
    pendientes = 0
    sin_id = 0
    repetidos = 0
    with db.junto(conn, inmediata=True):
        conn.execute("INSERT OR IGNORE INTO publicaciones (id, primera_vez, activa, plataforma) VALUES (?, ?, ?, ?)",
                     (post_id, iso(ahora), 0 if config.leer(conn, "perfil_publicaciones") == "activadas" else 1,
                      PERFIL.plataforma))
        primera_lectura = conn.execute("SELECT 1 FROM comentarios WHERE post_id = ? LIMIT 1",
                                       (post_id,)).fetchone() is None
        for c in lista[:MAX_COMENTARIOS]:
            if not isinstance(c, dict) or not RE_ID.fullmatch(str(c.get("id") or "")):
                sin_id += 1
                continue
            cid = f"{post_id}_{c['id']}"
            if _en_otra_publicacion(conn, cid, c["id"]):
                repetidos += 1
                continue
            autor = str(c.get("autor_id") or "")
            alias = str(c.get("autor_alias") or "").lstrip("@")
            if RE_ID.fullmatch(autor):
                user_id = f"perfil:{autor}"
            elif RE_ALIAS.fullmatch(alias):
                user_id = f"perfil:u:{alias}"
            else:
                user_id = None
            fecha = _fecha(c.get("fecha"))
            respuesta = c.get("respuesta_a") not in (None, "", False)
            estado, motivo = "pendiente", None
            if vinculado is None or (fecha is not None and fecha < vinculado) or (fecha is None and primera_lectura):
                estado, motivo = "saltado", "anterior"
            elif user_id is None:
                estado, motivo = "saltado", "sin_autor"
            n = conn.execute(
                "INSERT OR IGNORE INTO comentarios (id, post_id, user_id, nombre, texto, plataforma, comentado_en, "
                "recibido_en, estado, motivo, es_respuesta, actualizado_en) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (cid, post_id, user_id, _texto(c.get("autor_nombre"), 200) or None, _texto(c.get("texto"), 5000),
                 PERFIL.plataforma, iso(fecha) if fecha else None, iso(ahora), estado, motivo, int(respuesta),
                 iso(ahora))).rowcount
            pendientes += n if estado == "pendiente" else 0
        if repetidos:
            log.info("Publicación %s: %s comentario(s) ya guardados en otra publicación (la misma con otro id): no se "
                     "guardan otra vez", post_id, repetidos)
        if sin_id:
            _evento(conn, "perfil_sin_id", f"{post_id}: {sin_id} comentario(s) sin id numérico: no se guardan", ahora)
    if pendientes:
        log.info("Publicación %s: %s comentario(s) nuevo(s)", post_id, pendientes)
    return pendientes
