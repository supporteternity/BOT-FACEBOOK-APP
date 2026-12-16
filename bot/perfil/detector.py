"""Guardar lo que el agente lee en el perfil (DISENO-PERFIL.md §3.1 y §3.2; CONTRATOS.md §9.5). La lectura la hace el
agente; guardar y decidir, el VPS. Todo con `INSERT OR IGNORE`: un resultado repetido o tardío no duplica nada.

- Publicación: `perfil:<id>`. Con `perfil_publicaciones = 'activadas'` (respuesta del dueño) nace desactivada.
- Comentario: `perfil:<post>_<id>` (ids numéricos de Facebook). Sin id numérico → no se guarda (nunca se inventa).
- Persona: `perfil:<número>`; solo con alias, `perfil:u:<alias>`. Sin ninguno → `saltado/sin_autor`.
- Respuesta a otro comentario → `es_respuesta = 1` (procesar la salta).
- Lo comentado antes de vincular el perfil → `saltado/anterior`. Sin fecha, en la primera lectura de una publicación,
  también: nunca se escribe a quien comentó antes de vincular. Así esos comentarios cuentan como conocidos.
  §42: si la publicación entró por un aviso «comentó tu publicación» nuevo (`aviso_nuevo`), el primero sin fecha de la
  lista («Más recientes» puesto) es el del aviso y queda pendiente; el resto sin fecha, `anterior`.
- `vista_en` (§42): última vez que la publicación salió en la biografía o en un aviso. La ventana de
  `perfil_dias_publicaciones` cuenta desde ahí (o desde su último comentario), no desde `primera_vez`.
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
# §44.5 a: más comentarios nuevos que esto, en una lectura de una publicación que ya tenía comentarios guardados, es
# sospechoso (16 dic: una lectura metió 236 de otro reel). Ese lote no entra en la cola: `saltado/lote_sospechoso`.
LOTE_SOSPECHOSO = 30
LOTE = "lote_sospechoso"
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
            pid = f"perfil:{p['id']}"
            nuevas += conn.execute(
                "INSERT OR IGNORE INTO publicaciones (id, tipo, enlace, primera_vez, activa, plataforma, vista_en) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)", (pid, tipo, url, iso(ahora), activa, PERFIL.plataforma,
                                                 iso(ahora))).rowcount
            # §42: sigue en la biografía → sigue viva. Una dada de alta por un aviso coge aquí su enlace si no tenía.
            conn.execute("UPDATE publicaciones SET vista_en = ?, enlace = COALESCE(enlace, ?) WHERE id = ?",
                         (iso(ahora), url, pid))
    return nuevas


def alta_por_aviso(conn: sqlite3.Connection, aviso: dict, ahora: datetime) -> bool:
    """§42: una publicación propia que aún no conocemos (p. ej. un reel más antiguo que los 30 primeros de la
    biografía) se da de alta con el id y la dirección que trae el propio aviso. True si es nueva."""
    numero = str(aviso.get("id") or "")
    if not RE_ID.fullmatch(numero):
        return False
    url = _texto(aviso.get("url"), 500)
    url = url if re.match(r"https://(www\.|m\.)?facebook\.com/", url) else None
    tipo = "reel" if url and "/reel/" in url else "post"
    activa = 0 if config.leer(conn, "perfil_publicaciones") == "activadas" else 1
    with db.junto(conn, inmediata=True):
        nueva = conn.execute(
            "INSERT OR IGNORE INTO publicaciones (id, tipo, enlace, primera_vez, activa, plataforma, vista_en) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)", (f"perfil:{numero}", tipo, url, iso(ahora), activa, PERFIL.plataforma,
                                             iso(ahora))).rowcount
        if nueva:
            _evento(conn, "perfil_alta_aviso", f"perfil:{numero}: publicación propia dada de alta por un aviso "
                    "de comentario (no estaba en la biografía)", ahora)
    return bool(nueva)


def marcar_vista(conn: sqlite3.Connection, post_id: str, ahora: datetime) -> None:
    """§42: un aviso nuevo de una publicación conocida la vuelve a poner dentro de la ventana."""
    with db.junto(conn):
        conn.execute("UPDATE publicaciones SET vista_en = ? WHERE id = ?", (iso(ahora), post_id))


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


def guardar_comentarios(conn: sqlite3.Connection, post_id: str, lista, ahora: datetime,
                        aviso_nuevo: bool = False) -> int:
    """Comentarios de una publicación (`post_id` = `perfil:<id>`). Devuelve cuántos son nuevos y quedan pendientes.
    `aviso_nuevo` (§42): la publicación se dio de alta por un aviso de comentario nuevo y la lista viene con «Más
    recientes» puesto. Solo cuenta en su primera lectura y si ningún comentario trae fecha posterior a vincular.
    §44.5 a: si la publicación ya tenía comentarios y esta lectura deja más de `LOTE_SOSPECHOSO` nuevos en la cola,
    ninguno entra: quedan `saltado/lote_sospechoso` (el dueño los libera con «Reintentar») y un evento
    `lote_sospechoso`. En la primera lectura no cuenta: ahí ya está la regla de `anterior`."""
    if not isinstance(lista, list) or not post_id.startswith("perfil:"):
        return 0
    vinculado = vinculo.vinculado_en(conn)
    pendientes = []
    sin_id = 0
    repetidos = 0
    with db.junto(conn, inmediata=True):
        conn.execute("INSERT OR IGNORE INTO publicaciones (id, primera_vez, activa, plataforma) VALUES (?, ?, ?, ?)",
                     (post_id, iso(ahora), 0 if config.leer(conn, "perfil_publicaciones") == "activadas" else 1,
                      PERFIL.plataforma))
        primera_lectura = conn.execute("SELECT 1 FROM comentarios WHERE post_id = ? LIMIT 1",
                                       (post_id,)).fetchone() is None
        # §42: el comentario del aviso. Si alguno trae fecha posterior a vincular, ese es el del aviso: nada más.
        del_aviso = aviso_nuevo and primera_lectura and vinculado is not None and not any(
            isinstance(c, dict) and (f := _fecha(c.get("fecha"))) is not None and f >= vinculado
            for c in lista[:MAX_COMENTARIOS])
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
            if fecha is None and del_aviso and not respuesta:
                del_aviso = False  # solo el primero (el más reciente): el resto sin fecha, `anterior`
            elif vinculado is None or (fecha is not None and fecha < vinculado) or (fecha is None and primera_lectura):
                estado, motivo = "saltado", "anterior"
            if estado == "pendiente" and user_id is None:
                estado, motivo = "saltado", "sin_autor"
            n = conn.execute(
                "INSERT OR IGNORE INTO comentarios (id, post_id, user_id, nombre, texto, plataforma, comentado_en, "
                "recibido_en, estado, motivo, es_respuesta, actualizado_en) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (cid, post_id, user_id, _texto(c.get("autor_nombre"), 200) or None, _texto(c.get("texto"), 5000),
                 PERFIL.plataforma, iso(fecha) if fecha else None, iso(ahora), estado, motivo, int(respuesta),
                 iso(ahora))).rowcount
            if n and estado == "pendiente":
                pendientes.append(cid)
        if not primera_lectura and len(pendientes) > LOTE_SOSPECHOSO:
            conn.executemany(
                "UPDATE comentarios SET estado = 'saltado', motivo = ? WHERE id = ? AND estado = 'pendiente'",
                [(LOTE, cid) for cid in pendientes])
            _evento(conn, LOTE, f"{post_id}: {len(pendientes)} comentario(s) nuevos de golpe en una publicación ya "
                                f"leída: no entran en la cola (Registro → «Reintentar» para soltarlos)", ahora)
            log.warning("Publicación %s: %s comentario(s) nuevos de golpe: lote sospechoso, no entran en la cola",
                        post_id, len(pendientes))
            pendientes = []
        if repetidos:
            log.info("Publicación %s: %s comentario(s) ya guardados en otra publicación (la misma con otro id): no se "
                     "guardan otra vez", post_id, repetidos)
        if sin_id:
            _evento(conn, "perfil_sin_id", f"{post_id}: {sin_id} comentario(s) sin id numérico: no se guardan", ahora)
    if pendientes:
        log.info("Publicación %s: %s comentario(s) nuevo(s)", post_id, len(pendientes))
    return len(pendientes)
