"""Webhook de Meta (CONTRATOS.md §4). Lógica de referencia: `src/parse.ts` y `src/verify.ts` de lakpriya1s/hushreply
(AGPL-3.0); el código es propio.

- GET /webhook: verificación (hub.mode=subscribe, hub.verify_token == META_VERIFY_TOKEN con compare_digest,
  devuelve hub.challenge). Si no, 403.
- POST /webhook: cuerpo de 1 MB como máximo (413), firma `X-Hub-Signature-256` sobre el cuerpo crudo con
  META_APP_SECRET (401 y `avisos_meta.firma_ok=0` si no vale o falta el secreto), JSON ilegible (400). Si todo va bien
  guarda con `guardar`, contesta `200 EVENT_RECEIVED` y no hace nada más: el envío lo hace `python -m bot trabajar`.
  Nunca llama a Graph.
- Si META_PAGE_ID está puesto, los avisos de otras Páginas se ignoran.
- Comentarios: solo `object=page`, `field=feed`, `item=comment`, `verb=add`. Un comentario con solo sticker o foto
  (sin `message`) entra con texto ''. Las respuestas a otros comentarios (`parent_id != post_id`) se guardan con
  `es_respuesta=1` y `procesar` decide. Los comentarios de la propia Página también se guardan tal cual y
  `procesar` los marca `saltado/propio` (una sola regla, en un solo sitio).
- Comentarios borrados (`verb=remove`): si aún no tenían DM, `saltado/comentario_borrado`; si ya, solo se anota.
- Mensajes: los `is_echo` (los manda la propia Página), los avisos de entrega/lectura y los que no traen texto se
  ignoran. Los entrantes van a `mensajes` con `de='persona'` y `procesado=0` (idempotencia por `mid`).
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import re
import sqlite3
import threading
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from fastapi import APIRouter, Request
from fastapi.responses import PlainTextResponse
from starlette.concurrency import run_in_threadpool

from bot import config, db
from bot.ritmo import iso

log = logging.getLogger("bot.webhook")

router = APIRouter()

MAX_CUERPO = 1024 * 1024  # 1 MB
AVISOS_DIAS = timedelta(days=7)
_ID = re.compile(r"^[0-9A-Za-z_\-]{1,100}$")


@dataclass
class EventoComentario:
    comment_id: str
    post_id: str
    user_id: str | None
    nombre: str | None
    texto: str
    comentado_en: str | None
    es_respuesta: bool
    page_id: str


@dataclass
class EventoMensaje:
    mid: str
    psid: str
    texto: str
    recibido_en: str
    page_id: str
    es_eco: bool


# ---------------------------------------------------------------- firma


def verificar_firma(cuerpo: bytes, cabecera: str | None, secreto: str) -> bool:
    """`sha256=<hex>` del cuerpo con META_APP_SECRET, comparado con hmac.compare_digest."""
    if not secreto or not cabecera or not isinstance(cabecera, str) or not cabecera.startswith("sha256="):
        return False
    esperado = hmac.new(secreto.encode(), cuerpo, hashlib.sha256).hexdigest()
    recibido = cabecera[len("sha256="):].strip().lower()
    return hmac.compare_digest(recibido.encode("ascii", "replace"), esperado.encode())


# ---------------------------------------------------------------- parseo (robusto a cualquier cosa)


def _texto(v) -> str | None:
    if isinstance(v, bool):
        return None
    if isinstance(v, str):
        return v
    if isinstance(v, int):
        return str(v)
    return None


def _id(v) -> str | None:
    t = _texto(v)
    return t if t and _ID.match(t) else None


def _dict(v) -> dict:
    return v if isinstance(v, dict) else {}


def _lista(v) -> list:
    return v if isinstance(v, list) else []


def _momento(v, milisegundos: bool = False) -> str | None:
    """created_time / timestamp de Meta (segundos o ms desde 1970, o ISO «2026-11-24T18:00:00+0000») → ISO UTC."""
    try:
        if isinstance(v, (int, float)) and not isinstance(v, bool):
            return iso(datetime.fromtimestamp(v / 1000 if milisegundos else v, UTC))
        if isinstance(v, str) and v.strip():
            s = v.strip()
            if s.isdigit():
                return _momento(int(s), milisegundos)
            s = re.sub(r"([+-]\d{2})(\d{2})$", r"\1:\2", s.replace("Z", "+00:00"))
            dt = datetime.fromisoformat(s)
            return iso(dt if dt.tzinfo else dt.replace(tzinfo=UTC))
    except (ValueError, OverflowError, OSError):
        return None
    return None


def parsear_comentarios(cuerpo: dict) -> list[EventoComentario]:
    """object=page, field=feed, item=comment, verb=add."""
    cuerpo = _dict(cuerpo)
    if cuerpo.get("object") != "page":
        return []
    eventos = []
    for entrada in _lista(cuerpo.get("entry")):
        entrada = _dict(entrada)
        page_id = _id(entrada.get("id")) or ""
        for cambio in _lista(entrada.get("changes")):
            cambio = _dict(cambio)
            if cambio.get("field") != "feed":
                continue
            v = _dict(cambio.get("value"))
            if v.get("item") != "comment" or v.get("verb") != "add":
                continue
            comment_id, post_id = _id(v.get("comment_id")), _id(v.get("post_id"))
            if not comment_id or not post_id:
                continue
            de = _dict(v.get("from"))
            padre = _texto(v.get("parent_id"))
            nombre = _texto(de.get("name"))
            eventos.append(EventoComentario(
                comment_id=comment_id, post_id=post_id, user_id=_id(de.get("id")),
                nombre=nombre[:200] if nombre else None, texto=(_texto(v.get("message")) or "")[:5000],
                comentado_en=_momento(v.get("created_time")), es_respuesta=bool(padre) and padre != post_id,
                page_id=page_id))
    return eventos


def parsear_borrados(cuerpo: dict) -> list[str]:
    """comment_id de los comentarios borrados (object=page, field=feed, item=comment, verb=remove)."""
    cuerpo = _dict(cuerpo)
    if cuerpo.get("object") != "page":
        return []
    borrados = []
    for entrada in _lista(cuerpo.get("entry")):
        entrada = _dict(entrada)
        for cambio in _lista(_dict(entrada).get("changes")):
            cambio = _dict(cambio)
            v = _dict(cambio.get("value"))
            cid = _id(v.get("comment_id"))
            if cambio.get("field") == "feed" and v.get("item") == "comment" and v.get("verb") == "remove" and cid:
                borrados.append(cid)
    return borrados


def _paginas(cuerpo) -> set[str]:
    return {_id(_dict(e).get("id")) or "" for e in _lista(_dict(cuerpo).get("entry"))}


def parsear_mensajes(cuerpo: dict) -> list[EventoMensaje]:
    """object=page, entry[].messaging[] con message.text. Sin ecos, entregas, lecturas ni mensajes sin texto."""
    cuerpo = _dict(cuerpo)
    if cuerpo.get("object") != "page":
        return []
    eventos = []
    for entrada in _lista(cuerpo.get("entry")):
        entrada = _dict(entrada)
        page_id = _id(entrada.get("id")) or ""
        for m in _lista(entrada.get("messaging")):
            m = _dict(m)
            mensaje = _dict(m.get("message"))
            if not mensaje or mensaje.get("is_echo"):
                continue
            psid, mid, texto = _id(_dict(m.get("sender")).get("id")), _texto(mensaje.get("mid")), \
                _texto(mensaje.get("text"))
            if not psid or not mid or not texto or not texto.strip() or (page_id and psid == page_id):
                continue
            eventos.append(EventoMensaje(mid=mid[:300], psid=psid, texto=texto[:5000],
                                         recibido_en=_momento(m.get("timestamp"), milisegundos=True) or "",
                                         page_id=page_id, es_eco=False))
    return eventos


# ---------------------------------------------------------------- guardar


def _campos(cuerpo) -> str:
    campos = []
    for entrada in _lista(_dict(cuerpo).get("entry")):
        entrada = _dict(entrada)
        campos += [_texto(_dict(c).get("field")) or "?" for c in _lista(entrada.get("changes"))]
        if _lista(entrada.get("messaging")):
            campos.append("messages")
    return ",".join(sorted(set(campos)))[:100] or "?"


def _aviso(conn: sqlite3.Connection, ahora: datetime, campo: str | None, resumen: str, firma_ok: bool) -> None:
    """Apunta el aviso (sin datos personales) y poda los de más de 7 días."""
    conn.execute("INSERT INTO avisos_meta (recibido_en, campo, resumen, firma_ok) VALUES (?, ?, ?, ?)",
                 (iso(ahora), campo, resumen[:300], int(firma_ok)))
    conn.execute("DELETE FROM avisos_meta WHERE recibido_en < ?", (iso(ahora - AVISOS_DIAS),))


def guardar(conn: sqlite3.Connection, comentarios: list[EventoComentario], mensajes: list[EventoMensaje],
            ahora: datetime, campo: str | None = None, borrados: list[str] = ()) -> None:
    """INSERT OR IGNORE por comment_id (y por mid); crea las publicaciones nuevas; apunta el aviso en `avisos_meta`.
    Los comentarios borrados que aún no tienen DM (ni uno «en el aire») pasan a `saltado/comentario_borrado`; si ya
    tenían DM, solo se anota. Todo en UNA transacción. Nunca llama a Graph."""
    momento = iso(ahora)
    with db.junto(conn, inmediata=True):
        nuevos = 0
        for c in comentarios:
            conn.execute("INSERT OR IGNORE INTO publicaciones (id, primera_vez) VALUES (?, ?)", (c.post_id, momento))
            nuevos += conn.execute(
                "INSERT OR IGNORE INTO comentarios (id, post_id, user_id, nombre, texto, comentado_en, recibido_en, "
                "estado, es_respuesta, actualizado_en) VALUES (?, ?, ?, ?, ?, ?, ?, 'pendiente', ?, ?)",
                (c.comment_id, c.post_id, c.user_id, c.nombre, c.texto, c.comentado_en, momento,
                 int(c.es_respuesta), momento)).rowcount
        # Los borrados, después de las altas: si el mismo aviso trae el alta y el borrado de un comentario, queda
        # saltado (antes el borrado no encontraba nada y el comentario borrado se quedaba en la cola).
        for cid in borrados:
            saltado = conn.execute(
                "UPDATE comentarios SET estado = 'saltado', motivo = 'comentario_borrado', listo_desde = NULL, "
                "actualizado_en = ? WHERE id = ? AND dm_en IS NULL AND estado IN ('pendiente', 'reintentar') "
                "AND (motivo IS NULL OR motivo != 'dm_incierto')", (momento, cid)).rowcount
            if not saltado and conn.execute("SELECT 1 FROM comentarios WHERE id = ?", (cid,)).fetchone():
                conn.execute("INSERT INTO eventos (tipo, detalle, creado_en) VALUES ('comentario_borrado', ?, ?)",
                             (f"{cid}: la persona borró el comentario (ya estaba atendido o en curso)", momento))
        nuevos_m = 0
        for m in mensajes:
            nuevos_m += conn.execute(
                "INSERT OR IGNORE INTO mensajes (user_id, de, texto, creado_en, procesado, mid) "
                "VALUES (?, 'persona', ?, ?, 0, ?)", (m.psid, m.texto, m.recibido_en or momento, m.mid)).rowcount
        resumen = (f"{len(comentarios)} comentario(s) ({nuevos} nuevo(s)), "
                   f"{len(mensajes)} mensaje(s) ({nuevos_m} nuevo(s))"
                   + (f", {len(borrados)} borrado(s)" if borrados else ""))
        _aviso(conn, ahora, campo, resumen, True)


# ---------------------------------------------------------------- rutas


@router.get("/webhook")
def verificar(request: Request):
    q = request.query_params
    modo, token, reto = q.get("hub.mode"), q.get("hub.verify_token"), q.get("hub.challenge")
    esperado = config.cargar_secretos().get("META_VERIFY_TOKEN")
    if (modo == "subscribe" and token and reto and esperado and len(reto) <= 200
            and hmac.compare_digest(token.encode(), esperado.encode())):
        return PlainTextResponse(reto)
    return PlainTextResponse("Forbidden", status_code=403)


def _con_base(funcion, *args) -> None:
    conn = db.conectar()
    try:
        funcion(conn, *args)
    finally:
        conn.close()


# Rechazos de firma: se cuentan en memoria y se apuntan como mucho una vez por minuto (alguien que martillee el
# webhook con firmas malas no puede llenar la base ni bloquearla).
RECHAZOS_CADA = timedelta(minutes=1)
_rechazos = {"n": 0, "ultimo": None}
_rechazos_candado = threading.Lock()


def _rechazo_a_apuntar(ahora: datetime) -> int:
    """Cuenta el rechazo. Devuelve cuántos apuntar ahora (0 = todavía no toca)."""
    with _rechazos_candado:
        _rechazos["n"] += 1
        if _rechazos["ultimo"] is not None and ahora - _rechazos["ultimo"] < RECHAZOS_CADA:
            return 0
        n, _rechazos["n"], _rechazos["ultimo"] = _rechazos["n"], 0, ahora
        return n


def _rechazo(conn: sqlite3.Connection, ahora: datetime, resumen: str, veces: int) -> None:
    with db.junto(conn, inmediata=True):
        _aviso(conn, ahora, None, f"{resumen} ({veces} rechazo(s) desde el último apunte)", False)


@router.post("/webhook")
async def recibir(request: Request):
    largo = request.headers.get("content-length")
    if largo and (not largo.isdigit() or int(largo) > MAX_CUERPO):
        return PlainTextResponse("Payload Too Large", status_code=413)
    trozos, total = [], 0
    async for trozo in request.stream():
        total += len(trozo)
        if total > MAX_CUERPO:
            return PlainTextResponse("Payload Too Large", status_code=413)
        trozos.append(trozo)
    cuerpo = b"".join(trozos)
    ahora = datetime.now(UTC)
    secretos = config.cargar_secretos()
    secreto = secretos.get("META_APP_SECRET")
    if not verificar_firma(cuerpo, request.headers.get("x-hub-signature-256"), secreto or ""):
        motivo = "firma no válida" if secreto else "falta META_APP_SECRET: no se puede comprobar la firma"
        if veces := _rechazo_a_apuntar(ahora):
            log.warning("Aviso de Meta rechazado: %s (%s)", motivo, veces)
            await run_in_threadpool(_con_base, _rechazo, ahora, motivo, veces)
        return PlainTextResponse("Unauthorized", status_code=401)
    try:
        datos = json.loads(cuerpo)
    except (ValueError, UnicodeDecodeError, RecursionError):
        return PlainTextResponse("Bad Request", status_code=400)
    comentarios, mensajes = parsear_comentarios(datos), parsear_mensajes(datos)
    pagina = secretos.get("META_PAGE_ID")
    borrados = parsear_borrados(datos) if not pagina or pagina in _paginas(datos) else []
    if pagina:  # solo la Página conectada
        comentarios = [c for c in comentarios if c.page_id == pagina]
        mensajes = [m for m in mensajes if m.page_id == pagina]
    await run_in_threadpool(_con_base, guardar, comentarios, mensajes, ahora, _campos(datos), borrados)
    return PlainTextResponse("EVENT_RECEIVED")
