"""Lo antiguo con palabra clave (CONTRATOS §38, decisión del usuario, 15 dic).

Lo anterior a vincular el perfil se salta (`saltado/anterior`, §8 y §15.12). Con `perfil_antiguos` encendido, cuando
no queda nada nuevo, el perfil atiende uno por paso:
- un comentario `saltado/anterior` con una palabra de `perfil_palabras_antiguos` → el flujo nuevo del Plan 2.0 (D4):
  respuesta pública → 5 s → DM por la cola de siempre (un reintento a los 5 min, un DM por persona y publicación);
- un chat sin contestar cuyos últimos mensajes llevan la palabra → la información (texto `dm`).

Un solo mensaje por persona en total, como mucho `perfil_antiguos_dia` en 24 h, del más reciente al más viejo. Lo
incierto nunca se repite. Sin cambios de esquema: los estados nuevos van en `motivo` y `contactos.resultado`.
"""

from __future__ import annotations

import logging
import random
import sqlite3
from datetime import datetime, timedelta

from bot import config, db, procesar, reglas, ritmo, textos
from bot.canal import PERFIL, ParadaCanal
from bot.graph import ErrorRed, GraphError
from bot.ritmo import iso

log = logging.getLogger("bot.perfil.antiguos")

ANTERIOR = "anterior"  # lo pone el detector: lo comentado antes de vincular
# Marcas de los DMs antiguos de antes del Plan 2.0 (solo DM, sin pública). Ya no se ponen, pero las filas viejas
# siguen contando como «ya se le escribió» (`_ya_escrito`).
ENVIANDO = "antiguo_enviando"  # el DM estaba saliendo (o el proceso murió)
HECHO = "antiguo"  # `completado/antiguo`: DM entregado, sin respuesta pública
FALLIDO = "antiguo_fallido"  # no salió en 3 intentos
NO_ENVIADO = "antiguo_no_enviado"  # Facebook dice que no se le puede escribir
CLASE_MENSAJE = "antigua"  # `mensajes.clase` de la información antigua que sale

INFO_ENVIANDO = "info_antigua_enviando"
INFO_REINTENTAR = "info_antigua_reintentar"
# `contactos.resultado` con el que un chat antiguo puede entrar: nada de DM ni información todavía.
RESULTADOS_CHAT = ("desborde", "info_omitida", "info_fuera_de_plazo", INFO_REINTENTAR)
VENTANA = timedelta(hours=24)
EVENTO = "antiguo"  # un mensaje antiguo que salió o quizá salió: lo que cuenta para `perfil_antiguos_dia`
AVISO_FALTA_TEXTO = timedelta(hours=24)


# ---------------------------------------------------------------- cuándo


def hay_nuevo(conn: sqlite3.Connection, ahora: datetime) -> bool:
    """¿Queda algo nuevo del perfil que tenga que salir antes que lo antiguo?"""
    p = PERFIL.plataforma
    marcas = ",".join("?" * len(procesar.EN_COLA))
    consultas = (
        (f"SELECT 1 FROM comentarios WHERE plataforma = ? AND estado IN ({marcas}) "
         "AND (listo_desde IS NULL OR listo_desde <= ?) LIMIT 1", (p, *procesar.EN_COLA, iso(ahora))),
        ("SELECT 1 FROM mensajes WHERE plataforma = ? AND de = 'persona' AND procesado = 0 LIMIT 1", (p,)),
        ("SELECT 1 FROM contactos WHERE plataforma = ? AND resultado = 'info_pendiente' LIMIT 1", (p,)),
        # §43.5: una confirmación sin ningún texto `confirmar_numero` activo no puede salir (se queda «pendiente»
        # hasta 24 h): no frena lo antiguo.
        ("SELECT 1 FROM leads WHERE plataforma = ? AND confirmacion = 'pendiente' AND EXISTS (SELECT 1 FROM textos "
         "WHERE tipo = 'confirmar_numero' AND activo = 1) LIMIT 1", (p,)),
    )
    return any(conn.execute(sql, args).fetchone() for sql, args in consultas)


def enviados_24h(conn: sqlite3.Connection, ahora: datetime) -> int:
    """Mensajes antiguos que salieron o quizá salieron en las últimas 24 h (comentarios y chats): un evento `antiguo`
    por cada uno. Lo que seguro no salió no cuenta (auditoría del 15 dic: antes solo contaban los confirmados y, con
    todo «en el aire», el tope no frenaba nada)."""
    return conn.execute("SELECT COUNT(*) FROM eventos WHERE plataforma = ? AND tipo = ? AND creado_en > ?",
                        (PERFIL.plataforma, EVENTO, iso(ahora - VENTANA))).fetchone()[0]


def _contar(conn: sqlite3.Connection, que: str, ahora: datetime) -> None:
    procesar._evento(conn, EVENTO, que, ahora, PERFIL)


def _falta_texto(conn: sqlite3.Connection, detalle: str, ahora: datetime) -> None:
    """Aviso en el Registro de que lo antiguo no puede preparar su mensaje: como mucho uno cada 24 h (como §17)."""
    if not conn.execute("SELECT 1 FROM eventos WHERE tipo = 'falta_texto' AND plataforma = ? AND creado_en > ? "
                        "LIMIT 1", (PERFIL.plataforma, iso(ahora - AVISO_FALTA_TEXTO))).fetchone():
        procesar._evento(conn, "falta_texto", f"Lo antiguo: {detalle}", ahora, PERFIL)


def puede(conn: sqlite3.Connection, ahora: datetime) -> bool:
    """Encendido, perfil activo, cortacircuitos cerrado, cupo en el tope diario y en el de lo antiguo."""
    return (bool(config.leer(conn, "perfil_antiguos")) and procesar.puede_trabajar(conn, PERFIL)
            and procesar.circuito_abierto(conn, ahora, PERFIL) is None and ritmo.cupo_dm(conn, ahora, PERFIL).ok
            and enviados_24h(conn, ahora) < config.leer(conn, "perfil_antiguos_dia"))


def atender(conn: sqlite3.Connection, graph, ahora: datetime, rng: random.Random) -> bool:
    """Un mensaje antiguo, si toca. True si se intentó algo (comentario o chat). Una `ParadaCanal` sale."""
    if not puede(conn, ahora) or hay_nuevo(conn, ahora):
        return False
    if conn.execute("SELECT 1 FROM comentarios WHERE plataforma = ? AND estado = ? LIMIT 1",
                    (PERFIL.plataforma, procesar.PUBLICA_ENVIADA)).fetchone():
        return False  # D2: una respuesta pública espera sus 5 s para el DM; nada antes de ese DM
    cfg = procesar._cfg(conn, PERFIL)
    c = siguiente_comentario(conn, cfg, graph.page_id)
    if c is not None:
        hecho = _publica(conn, graph, c, ahora, rng)
        if hecho is not None:
            return hecho
        # El mensaje privado no se podría preparar (falta texto, enlace o {landing}): vale para todos los comentarios.
        # Los chats no llevan la marca de una publicación y siguen.
    k = siguiente_chat(conn, cfg)
    if k is not None:
        return _info(conn, graph, k, ahora, rng)
    return False


# ---------------------------------------------------------------- quién


def _ya_escrito(conn: sqlite3.Connection, user_id: str) -> bool:
    """Un solo mensaje por persona en total (§38.3): ¿ya tiene un DM o un intento en cualquier publicación, un
    comentario en la cola, la información o la atiende una persona? Tampoco se insiste con quien Facebook no deja
    escribir o cuyo DM ya falló por otro comentario (auditoría del 15 dic; Plan 2.0: `fallido/dm_fallido`)."""
    en_cola = ",".join("?" * len(procesar.EN_COLA))
    if conn.execute(
            f"SELECT 1 FROM comentarios WHERE user_id = ? AND (dm_en IS NOT NULL OR dm_texto_id IS NOT NULL "
            f"OR estado IN ('dm_enviado', 'completado') OR motivo IN (?, ?, ?, ?, ?) OR estado IN ({en_cola})) LIMIT 1",
            (user_id, procesar.DM_INCIERTO, procesar.DM_FALLIDO, ENVIANDO, NO_ENVIADO, FALLIDO,
             *procesar.EN_COLA)).fetchone():
        return True
    k = conn.execute("SELECT humano, resultado FROM contactos WHERE user_id = ?", (user_id,)).fetchone()
    return k is not None and (bool(k["humano"]) or k["resultado"] in procesar.SIN_INFO_OTRA_VEZ
                              or k["resultado"] == INFO_ENVIANDO)


def siguiente_comentario(conn: sqlite3.Connection, cfg: dict, page_id: str) -> sqlite3.Row | None:
    """El comentario antiguo más reciente que entra (§38.3), o None."""
    palabras = config.leer(conn, "perfil_palabras_antiguos")
    for c in conn.execute(
            "SELECT c.* FROM comentarios c LEFT JOIN publicaciones p ON p.id = c.post_id "
            "WHERE c.plataforma = ? AND c.estado = 'saltado' AND c.motivo = ? AND c.es_respuesta = 0 "
            "AND c.user_id IS NOT NULL AND COALESCE(p.activa, 1) = 1 "
            "ORDER BY c.comentado_en IS NULL, c.comentado_en DESC, c.recibido_en DESC, c.id DESC",
            (PERFIL.plataforma, ANTERIOR)):
        if not procesar.escribio_palabra(c["texto"], palabras):
            continue
        if cfg["modo_prueba"] and not procesar.es_usuario_prueba(c["user_id"], c["nombre"], cfg):
            continue
        if reglas.es_propio(c["user_id"], page_id) or _ya_escrito(conn, c["user_id"]):
            continue
        return c
    return None


def _firma(numero: str, textos_: list[str]) -> str:
    """La firma que el agente daría al último de estos mensajes de la persona, seguidos (`chat.firmas`)."""
    from bot.agente.pantallas.chat import Mensaje, firmas

    return firmas(numero, [Mensaje(False, t) for t in textos_])[-1]


def ultimos_seguidos(numero: str, mensajes: list[sqlite3.Row]) -> list[str]:
    """Textos de los últimos mensajes seguidos de la persona (el último siempre). Cada firma lleva los dos mensajes
    de antes: un anterior solo cuenta si la firma confirma que es suyo y va justo antes. Si no se puede comprobar
    (un mensaje nuestro en medio, texto recortado…), se para ahí."""
    textos_ = [m["texto"] for m in mensajes]
    firmas_ = [m["mid"].removeprefix("perfil:") for m in mensajes]
    k = len(mensajes) - 1
    seguidos = {k}
    while k >= 1:
        if k >= 2 and _firma(numero, textos_[k - 2:k + 1]) == firmas_[k]:
            seguidos |= {k - 1, k - 2}  # la firma de k confirma los dos de antes, suyos y seguidos
            k -= 1
            continue
        if _firma(numero, textos_[k - 1:k + 1]) == firmas_[k]:
            seguidos.add(k - 1)  # el chat empieza con esos dos
        break
    return [textos_[i] for i in sorted(seguidos, reverse=True)]


def siguiente_chat(conn: sqlite3.Connection, cfg: dict) -> sqlite3.Row | None:
    """El chat antiguo sin contestar más reciente que entra (§38.5), o None."""
    palabras = config.leer(conn, "perfil_palabras_antiguos")
    marcas = ",".join("?" * len(RESULTADOS_CHAT))
    candidatos = conn.execute(
        "SELECT k.*, (SELECT MAX(id) FROM mensajes m WHERE m.user_id = k.user_id AND m.de = 'persona') AS ultimo "
        "FROM contactos k WHERE k.plataforma = ? AND k.user_id GLOB 'perfil:[0-9]*' AND k.humano = 0 "
        "AND k.telefono IS NULL AND k.ultimo_visto IS NOT NULL "
        f"AND (k.resultado IS NULL OR k.resultado IN ({marcas})) ORDER BY ultimo DESC",
        (PERFIL.plataforma, *RESULTADOS_CHAT)).fetchall()
    for k in candidatos:
        uid = k["user_id"]
        if k["ultimo"] is None or not uid.removeprefix("perfil:").isdigit():
            continue
        if cfg["modo_prueba"] and not procesar.es_usuario_prueba(uid, k["usuario"], cfg):
            continue
        if _ya_escrito(conn, uid):
            continue
        mensajes = conn.execute("SELECT * FROM mensajes WHERE user_id = ? AND de = 'persona' ORDER BY id",
                                (uid,)).fetchall()
        ultimo = mensajes[-1]
        if (any(not m["procesado"] for m in mensajes) or ultimo["mid"] != f"perfil:{k['ultimo_visto']}"
                or conn.execute("SELECT 1 FROM mensajes WHERE user_id = ? AND de = 'bot' AND id > ? LIMIT 1",
                                (uid, ultimo["id"])).fetchone()):
            continue  # sin revisar, el último del chat no es suyo o el bot ya le escribió después
        ultimos = ultimos_seguidos(uid.removeprefix("perfil:"), mensajes)
        if not any(procesar.escribio_palabra(t, palabras) for t in ultimos):
            continue
        return k
    return None


# ---------------------------------------------------------------- comentarios


def _publica(conn: sqlite3.Connection, graph, c: sqlite3.Row, ahora: datetime, rng: random.Random) -> bool | None:
    """Plan 2.0 (D4): el comentario antiguo sigue el flujo nuevo, como uno de la cola: respuesta pública ahora y, 5 s
    después, el DM por la cola de siempre (`procesar._dm_v2`: un reintento a los 5 min, nunca dos DMs a la misma
    persona por publicación). Sin la caducidad de 7 días de la cola: lo antiguo no tiene límite de antigüedad.
    True si se intentó; False si otro lo tomó; None si el DM no se podría preparar (sin tocar el comentario)."""
    cid = c["id"]
    try:
        _texto_id, texto = textos.preparar(conn, "dm", c["nombre"], c["post_id"], rng)
    except (textos.SinTextos, textos.SinLanding) as e:
        log.warning("Antiguo %s: no se puede preparar el mensaje privado: %s", cid, e)
        _falta_texto(conn, f"no se puede preparar el mensaje privado ({e})", ahora)
        return None
    try:  # sin respuesta pública, _publica_v2 apuntaría un error en cada vuelta (el finally le quita la espera)
        textos.preparar(conn, "respuesta", c["nombre"], c["post_id"], rng)
    except (textos.SinTextos, textos.SinLanding) as e:
        _falta_texto(conn, f"no se puede preparar la respuesta pública ({e})", ahora)
        return None
    if procesar._marca_perfil(c["post_id"]) not in texto:
        # §15.8: sin la marca no se podría comprobar en el chat si llegó: no se envía (y la pública promete el DM).
        _falta_texto(conn, "el «Mensaje privado» no lleva {landing}: los comentarios antiguos no se atienden", ahora)
        return None
    with db.junto(conn, inmediata=True):
        tomado = conn.execute(
            "UPDATE comentarios SET estado = 'pendiente', motivo = NULL, listo_desde = NULL, "
            "dm_texto_id = NULL, codigo_error = NULL, ultimo_error = NULL, actualizado_en = ? "
            "WHERE id = ? AND estado = 'saltado' AND motivo = ? AND intentos = ?",
            (iso(ahora), cid, ANTERIOR, c["intentos"])).rowcount
    if not tomado:
        return False
    log.info("Antiguo: respuesta pública al comentario %s (el DM, 5 s después)", cid)
    try:
        procesar._publica_v2(conn, graph, procesar._fila(conn, cid), ahora, rng, PERFIL)
    finally:
        if conn.in_transaction:
            conn.rollback()
        with db.junto(conn, inmediata=True):
            # Nada salió (parada sin enviar, freno, falta el texto…): vuelve a lo antiguo, no a la cola de lo nuevo.
            conn.execute("UPDATE comentarios SET estado = 'saltado', motivo = ?, listo_desde = NULL, "
                         "actualizado_en = ? WHERE id = ? AND estado = 'pendiente' AND motivo IS NULL",
                         (ANTERIOR, iso(ahora), cid))
            if procesar._estado(conn, cid) == procesar.PUBLICA_ENVIADA:  # salió o quizá salió: cuenta para el tope
                _contar(conn, f"respuesta y mensaje privado a un comentario antiguo de {c['nombre'] or 'una persona'}",
                        ahora)
                if (c["user_id"] or "").startswith("perfil:u:"):
                    # El DM pasa a la persona a su número solo en lo que está en la cola (`_dm_completado`): sus otros
                    # comentarios antiguos, con el alias, ya no la reconocerían. Un solo mensaje por persona (§38.3).
                    conn.execute("UPDATE comentarios SET motivo = 'ya_atendido', actualizado_en = ? WHERE user_id = ? "
                                 "AND plataforma = ? AND estado = 'saltado' AND motivo = ? AND id != ?",
                                 (iso(ahora), c["user_id"], PERFIL.plataforma, ANTERIOR, cid))
    return True


# ---------------------------------------------------------------- chats


def _resultado(conn: sqlite3.Connection, uid: str, nuevo: str | None, antes: str | None, ahora: datetime) -> bool:
    with db.junto(conn, inmediata=True):
        return conn.execute("UPDATE contactos SET resultado = ?, contactado_en = ? WHERE user_id = ? "
                            "AND resultado IS ?", (nuevo, iso(ahora), uid, antes)).rowcount == 1


def _info(conn: sqlite3.Connection, graph, k: sqlite3.Row, ahora: datetime, rng: random.Random) -> bool:
    uid, antes = k["user_id"], k["resultado"]
    try:
        texto_id, texto = textos.preparar(conn, "dm", k["usuario"], k["post_origen"], rng)
    except (textos.SinTextos, textos.SinLanding) as e:
        log.warning("Antiguo: no se puede preparar la información por Messenger: %s", e)
        _falta_texto(conn, f"no se puede preparar la información por Messenger ({e})", ahora)
        return False
    if not _resultado(conn, uid, INFO_ENVIANDO, antes, ahora):
        return False
    log.info("Antiguo: información por Messenger a un chat sin contestar")
    inicio = procesar._ahora_mono()
    try:
        graph.enviar_mensaje(uid, texto)
    except Exception as e:  # cualquier fallo se clasifica y se anota
        procesar._accion(conn, "chat", None, texto_id, procesar._clase(e), ahora, procesar._ms(inicio), canal=PERFIL)
        _error_info(conn, uid, antes, e, ahora)
        if isinstance(e, ParadaCanal):
            raise
        return True
    with db.junto(conn, inmediata=True):
        conn.execute("UPDATE contactos SET resultado = 'info', contactado = 1, contactado_en = ?, "
                     "etapa = CASE WHEN etapa = 'A' THEN 'B' ELSE etapa END WHERE user_id = ?", (iso(ahora), uid))
        procesar._accion(conn, "chat", None, texto_id, "ok", ahora, procesar._ms(inicio), canal=PERFIL)
        conn.execute("INSERT INTO mensajes (user_id, de, texto, clase, creado_en, procesado, plataforma) "
                     "VALUES (?, 'bot', ?, ?, ?, 1, ?)", (uid, texto, CLASE_MENSAJE, iso(ahora), PERFIL.plataforma))
        procesar._usado(conn, texto_id)
        _contar(conn, f"información a un chat antiguo de {k['usuario'] or 'una persona'}", ahora)
    return True


def _error_info(conn: sqlite3.Connection, uid: str, antes: str | None, e: Exception, ahora: datetime) -> None:
    """La información antigua falló (§38.6). Lo incierto nunca se repite."""
    log.warning("Antiguo: la información por Messenger falló: %s", procesar._detalle(e))
    if isinstance(e, GraphError) and (e.limite or e.token_invalido or e.permisos):
        _resultado(conn, uid, antes, INFO_ENVIANDO, ahora)
        if e.limite:
            procesar._parar_por_limite(conn, e, ahora, "información antigua por Messenger", PERFIL)
        else:
            procesar._parar_por_meta(conn, e, ahora, "información antigua por Messenger", PERFIL)
        return
    if isinstance(e, GraphError) and (e.no_respondible or e.destinatario_restringido
                                      or (e.clase == "otro" and 400 <= e.status < 500)):
        _resultado(conn, uid, "info_error", INFO_ENVIANDO, ahora)
        return
    if isinstance(e, ErrorRed) and not e.quiza_enviado:
        if procesar.no_empezado(e):
            nuevo = antes
        else:
            nuevo = "info_error" if antes == INFO_REINTENTAR else INFO_REINTENTAR
        _resultado(conn, uid, nuevo, INFO_ENVIANDO, ahora)
        return
    _resultado(conn, uid, "info_incierta", INFO_ENVIANDO, ahora)
    _contar(conn, "información a un chat antiguo (sin confirmar)", ahora)
    procesar._evento(conn, "error", f"información antigua por Messenger quizá no enviada: {procesar._detalle(e)}",
                     ahora, PERFIL)
