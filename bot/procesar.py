"""Flujo de un comentario y de los mensajes entrantes (CONTRATOS.md §2 y §5).

Lógica de referencia: `src/handle.ts` de lakpriya1s/hushreply (AGPL-3.0); el código es propio y, a diferencia de
hushreply, trabaja sobre una cola en SQLite: nada se pierde si el proceso se reinicia.

Máquina de estados de `comentarios.estado`:

    pendiente ──reglas──> saltado (propio, equipo, ofensivo, ya_atendido, respuesta_a_comentario,
        │                          publicacion_inactiva, caducado)
        ├──modo de prueba──> simulado (en `motivo`, lo que habría enviado)
        ├──DM ok──> dm_enviado ──pública ok──> completado
        │                └──pública falla sin remedio (5 intentos, comentario borrado…)──> completado (+ motivo)
        ├──DM no_respondible / destinatario_restringido──> respuesta_alt ──> completado_alt
        ├──DM permisos / token──> fallido (y el bot entero se para: parado_revision / token_invalido)
        │       (Página, §12: vuelve a `reintentar` y el bot prueba otra vez solo cada 15 min)
        ├──DM límite de Meta──> reintentar (listo_desde = fin de la escalera 1 h → 4 h → 24 h; el bot en limite_meta)
        └──DM temporal (red, 5xx) u otro──> reintentar (1, 2, 5, 15, 30 min) ──5 intentos──> fallido
           (Página, §12: cada 1 min, 3 intentos; después respuesta_error → completado_error, o, si el DM quedó en el
            aire, fallido sin nada público y aviso de atención. Un 4xx raro → respuesta_error al momento.)

Reglas de seguridad:
- **Antes de cada llamada a Graph** se apunta el intento (`intentos + 1`) y se hace commit. Justo después de que el
  DM salga bien, se guarda `dm_enviado` (con `dm_en`) y se hace commit: si el proceso muere entre el DM y la
  respuesta pública, al rearrancar solo se hace la pública. **Nunca se manda el DM dos veces.**
- `motivo = 'dm_incierto'` mientras un DM está «en el aire» (se pone antes de llamar y solo se quita cuando Meta
  contesta algo claro). Si un intento anterior quedó en el aire (timeout, el proceso murió…) y ahora Meta dice 10900
  («ya se respondió en privado»), lo más probable es que el DM sí llegara: no se publica nada y queda `fallido`.
- `motivo = 'pendiente_alt'` (con estado `reintentar`): el DM ya no se puede mandar y falta publicar `respuesta_alt`;
  al reintentar no se vuelve a llamar al DM.
- Un texto público nunca lleva un teléfono (`textos.numero_en_publico`, lo comprueba `textos.preparar`).
- Cada llamada se apunta en `acciones` (tipo `dm`, `respuesta`, `respuesta_alt`, `me_gusta`, `chat`; resultado `ok`,
  `simulado` o la clase del error) con su duración.

Canales (CONTRATOS §8; DISENO-PERFIL.md §2.2–2.3): las funciones públicas reciben `canal` (por defecto `PAGINA`, que
hace lo mismo que antes). Cada canal solo ve sus filas (`plataforma`), su fila de `estado_bot`, sus ajustes y sus
eventos. En el perfil (`reintento_dm_seguro = False`) un DM «en el aire» nunca se reenvía: se mira en el chat con
`dm_ya_enviado`. Una `ParadaCanal` se apunta como un error de red y se vuelve a lanzar: corta el lote al momento.
CONTRATOS §41 (decisión del usuario, 15 dic: «tiene que enviarse el mensaje sí o sí para darse por enviado; si no se
manda, coméntale en la publicación»): en el perfil, un DM que no se pudo confirmar en el chat tampoco se repite, pero
ya no se queda sin nada público: va por `respuesta_error` → `completado_error` (con `dm_texto_id` puesto, así la
persona cuenta como atendida en esa publicación y nunca recibe un segundo DM) y aviso de atención.
"""

from __future__ import annotations

import logging
import random
import re
import sqlite3
import unicodedata
from datetime import datetime, timedelta

from bot import (
    alertas,
    config,
    conversacion,
    db,
    leads,
    redaccion,
    reglas,
    ritmo,
    textos,
)
from bot.canal import (
    CODIGO_CERRADO_TRAS_PULSAR,
    PAGINA,
    PERFIL,
    Canal,
    ParadaCanal,
    ajustes,
    de_plataforma,
)
from bot.canal import clave as clave_canal
from bot.freno import Alerta, Freno
from bot.graph import ErrorRed, Graph, GraphError
from bot.ritmo import _fecha, iso

log = logging.getLogger("bot.procesar")

REINTENTOS = (timedelta(minutes=1), timedelta(minutes=2), timedelta(minutes=5), timedelta(minutes=15),
              timedelta(minutes=30))
MAX_INTENTOS = len(REINTENTOS) + 1  # 1 intento + 5 reintentos
CADUCIDAD = timedelta(days=7)  # Meta solo deja responder en privado a un comentario de hace menos de 7 días
VENTANA_MENSAJES = timedelta(hours=24)  # Messenger: se puede contestar dentro de las 24 h del mensaje
ESPERA_SIN_TEXTOS = timedelta(minutes=15)
AVISO_FALTA_TEXTO = timedelta(hours=24)  # CONTRATOS §17, punto 3
EN_COLA = ("pendiente", "reintentar", "publica_enviada")  # Plan 2.0 (data-model.md §2)
FINALES = ("completado", "completado_alt", "completado_desborde", "completado_error", "saltado", "simulado",
           "fallido")
DM_INCIERTO = "dm_incierto"
CODIGO_DM_SIN_CONFIRMAR = "perfil/dm_sin_confirmar"  # §41: el DM pudo salir y no se confirmó en el chat
PENDIENTE_ALT = "pendiente_alt"
PUBLICA_INCIERTA = "publica_incierta"  # la respuesta pública quedó en el aire: antes de repetirla se comprueba
ALT_INCIERTA = "alt_incierta"  # lo mismo con respuesta_alt
PENDIENTE_DESBORDE = "pendiente_desborde"  # modo desborde: va por la respuesta pública, ya no por el DM
DESBORDE_INCIERTA = "desborde_incierta"  # la respuesta de desborde quedó en el aire
MARCAS_DESBORDE = (PENDIENTE_DESBORDE, DESBORDE_INCIERTA)
PENDIENTE_ERROR = "pendiente_error"  # §12: el DM no pudo salir; va por respuesta_error
ERROR_INCIERTA = "error_incierta"  # la respuesta de error quedó en el aire
MARCAS_ERROR = (PENDIENTE_ERROR, ERROR_INCIERTA)
# Plan 2.0 (data-model.md §2): pública → 5 s → DM en los dos canales.
PUBLICA_ENVIADA = "publica_enviada"  # estado: la respuesta pública ya se hizo (o falló); falta el DM
PUBLICA_FALLIDA = "publica_fallida"
DM_FALLIDO = "dm_fallido"
NO_EXISTE = "no_existe"
NO_ACEPTA_DM = "no_acepta_dm"
ESPERA_ANTES_DEL_DM = timedelta(seconds=5)  # D2
INTENTOS_PUBLICA = 2  # la pública falla dos veces → el DM sale igual
INTENTOS_DM_V2 = 2  # el DM: 1 intento + 1 reintento a los 5 min
REINTENTO_DM_V2 = timedelta(minutes=5)
MARCAS = (DM_INCIERTO, PENDIENTE_ALT, PUBLICA_INCIERTA, ALT_INCIERTA, *MARCAS_DESBORDE, *MARCAS_ERROR)
# Cortacircuitos (CONTRATOS, decisiones tras la fase 1): 5 errores temporales seguidos en comentarios distintos.
CORTE_ERRORES = 5
CORTE_PAUSA = timedelta(minutes=30)
TIPOS_LLAMADA = ("dm", "respuesta", "respuesta_alt", "respuesta_desborde", "respuesta_error", "chat")
# «Que el bot no se frene» (CONTRATOS §12; solo los canales con `sigue_solo`, la Página).
INTENTOS_DM_SEGUIDOS = 3  # DM con error temporal: como mucho 3 intentos, uno por minuto
REINTENTO_DM = timedelta(minutes=1)
REPROBAR_PARADA = timedelta(minutes=15)  # token o permisos: se prueba otra vez solo
RECORDAR_PARADA = timedelta(hours=24)  # correo de la parada: uno al pararse y un recordatorio al día
ATENCION_CADA = timedelta(minutes=15)  # correo de «personas que necesitan atención»: agrupado
# Modo desborde (CONTRATOS §5, decisión del usuario 1 dic): sin hueco para el DM, respuesta pública que pide escribir
# por Messenger. Ritmo propio: `tope_diario_desborde` en 24 h y al menos SEPARACION_DESBORDE entre una y otra.
SEPARACION_DESBORDE = timedelta(seconds=20)
QUE_DESBORDE = "respuesta de desborde"  # así empieza el detalle de `meta_limite` cuando lo provocó el desborde
POR_QUE_DESBORDE = {"tope": "tope diario de mensajes privados", "limite": "límite de Meta", "caida": "Meta no responde"}


# ---------------------------------------------------------------- utilidades


def _ms(desde: float) -> int:
    import time

    return int((time.monotonic() - desde) * 1000)


def _ahora_mono() -> float:
    import time

    return time.monotonic()


def _fila(conn: sqlite3.Connection, comment_id: str) -> sqlite3.Row | None:
    return conn.execute("SELECT * FROM comentarios WHERE id = ?", (comment_id,)).fetchone()


def _cambiar(conn: sqlite3.Connection, comment_id: str, ahora: datetime, **campos) -> None:
    """UPDATE del comentario (dentro de la transacción abierta, si la hay; si no, con commit)."""
    columnas = ", ".join(f"{k} = ?" for k in campos)
    with db.junto(conn):
        conn.execute(f"UPDATE comentarios SET {columnas}, actualizado_en = ? WHERE id = ?",
                     (*campos.values(), iso(ahora), comment_id))


def _accion(conn: sqlite3.Connection, tipo: str, c: sqlite3.Row | None, texto_id: int | None, resultado: str,
            ahora: datetime, duracion_ms: int | None = None, canal: Canal | None = None) -> None:
    """Apunta una llamada. La plataforma sale del comentario; sin comentario (chat), del canal."""
    plataforma = c["plataforma"] if c is not None else canal.plataforma
    with db.junto(conn):
        conn.execute("INSERT INTO acciones (tipo, comentario_id, post_id, texto_id, resultado, hecho_en, duracion_ms, "
                     "plataforma) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                     (tipo, c["id"] if c else None, c["post_id"] if c else None, texto_id, resultado, iso(ahora),
                      duracion_ms, plataforma))


def _evento(conn: sqlite3.Connection, tipo: str, detalle: str, ahora: datetime, canal: Canal) -> None:
    with db.junto(conn):
        conn.execute("INSERT INTO eventos (tipo, detalle, creado_en, plataforma) VALUES (?, ?, ?, ?)",
                     (tipo, alertas.sin_telefonos(detalle)[:500], iso(ahora), canal.plataforma))


def _atencion(conn: sqlite3.Connection, cid: str, nombre: str | None, por: str, ahora: datetime,
              canal: Canal) -> None:
    """§12.4: este comentario se quedó sin respuesta del bot y una persona tiene que atenderlo. Solo se apunta (evento
    `atencion`); el correo lo agrupa `avisar_atencion`. Solo en los canales con `sigue_solo` (la Página)."""
    if canal.sigue_solo:
        # El id del comentario va tal cual (es lo que necesita quien lo atiende; `_evento` lo borraría por parecer un
        # teléfono); al nombre sí se le quitan los números.
        nombre = alertas.sin_telefonos(nombre or "sin nombre").replace(" · ", " ")[:100]
        _evento_crudo(conn, "atencion", f"{cid} · {nombre} · {por}", ahora, canal)


def _evento_crudo(conn: sqlite3.Connection, tipo: str, detalle: str, ahora: datetime, canal: Canal) -> None:
    with db.junto(conn):
        conn.execute("INSERT INTO eventos (tipo, detalle, creado_en, plataforma) VALUES (?, ?, ?, ?)",
                     (tipo, detalle[:500], iso(ahora), canal.plataforma))


def avisar_atencion(conn: sqlite3.Connection, ahora: datetime, canal: Canal = PAGINA) -> bool:
    """Un correo con las personas que necesitan atención desde el último aviso, como mucho uno cada 15 min (cada
    minuto en «trabajar», fuera de transacciones). True si salió."""
    ultimo = conn.execute("SELECT detalle, creado_en FROM eventos WHERE tipo = 'atencion_correo' AND plataforma = ? "
                          "ORDER BY id DESC LIMIT 1", (canal.plataforma,)).fetchone()
    if ultimo and ahora - _fecha(ultimo["creado_en"]) < ATENCION_CADA:
        return False
    desde = int(ultimo["detalle"]) if ultimo and str(ultimo["detalle"]).isdigit() else 0
    filas = conn.execute("SELECT id, detalle, creado_en FROM eventos WHERE tipo = 'atencion' AND plataforma = ? "
                         "AND id > ? ORDER BY id LIMIT 200", (canal.plataforma, desde)).fetchall()
    if not filas:
        return False
    lineas = []
    for f in filas:
        cid, _, resto = (f["detalle"] or "").partition(" · ")
        nombre, _, por = resto.partition(" · ")
        enlace = f": https://www.facebook.com/{cid}" if canal is PAGINA else ""
        lineas.append(f"- {nombre} ({por}). Comentario {cid}{enlace}")
    donde = "la Página" if canal is PAGINA else "el perfil personal"
    cuerpo = (f"Estas personas comentaron en {donde} y el bot no pudo contestarles, o no sabe si les llegó el mensaje "
              "privado. Para no escribirles dos veces, el bot no hace nada más con ellas: atiéndelas a mano desde "
              "Meta Business Suite (o «Panel del bot» → Registro → «Necesitan atención»).\n\n" + "\n".join(lineas))
    asunto = redaccion.asunto(redaccion.TE_NECESITA, f"{len(filas)} persona(s) necesitan que alguien las atienda")
    if conn.in_transaction:
        return False
    try:
        with alertas.tiempo_smtp(TIEMPO_SMTP_TRABAJADOR):
            ok = alertas.enviar_aviso(conn, f"atencion|{filas[-1]['id']}", asunto, cuerpo, ahora)
    except Exception:  # el correo nunca tumba al bot
        log.exception("No se pudo avisar de las personas que necesitan atención")
        return False
    if ok:
        _evento_crudo(conn, "atencion_correo", str(filas[-1]["id"]), ahora, canal)
    return ok


def _cfg(conn: sqlite3.Connection, canal: Canal) -> dict:
    """Los ajustes como los ve el canal (los suyos con prefijo; los compartidos, tal cual)."""
    return ajustes(config.leer_todo(conn), canal)


def _leer(conn: sqlite3.Connection, nombre: str, canal: Canal):
    return config.leer(conn, clave_canal(canal, nombre))


def _usado(conn: sqlite3.Connection, texto_id: int | None) -> None:
    if texto_id:
        with db.junto(conn):
            conn.execute("UPDATE textos SET veces_usado = veces_usado + 1 WHERE id = ?", (texto_id,))


def _clase(e: BaseException) -> str:
    """Resultado que se apunta en `acciones`."""
    if isinstance(e, (GraphError, ErrorRed)):
        return "error" if e.clase == "otro" else e.clase
    return "error"


def _codigo(e: BaseException) -> str:
    return e.codigo if isinstance(e, (GraphError, ErrorRed)) else type(e).__name__


def _detalle(e: BaseException) -> str:
    return (e.detalle if isinstance(e, (GraphError, ErrorRed)) else f"{type(e).__name__}: {e}")[:500]


def _con_motivo(c: sqlite3.Row, motivo: str | None) -> dict:
    """La fila como dict con otro `motivo` (el que va a quedar)."""
    return {**dict(c), "motivo": motivo}


def _caduca(c: sqlite3.Row) -> datetime:
    return _fecha(c["comentado_en"] or c["recibido_en"]) + CADUCIDAD


def puede_trabajar(conn: sqlite3.Connection, canal: Canal = PAGINA) -> bool:
    """¿El canal puede escribir a alguien ahora? Solo en modo `activo`, sin pausa ni apagado desde el panel."""
    fila = conn.execute("SELECT modo FROM estado_bot WHERE id = ?", (canal.fila_estado,)).fetchone()
    return (fila is not None and fila["modo"] == "activo" and not _leer(conn, "apagado", canal)
            and not _leer(conn, "orden_pausa", canal))


# ---------------------------------------------------------------- paradas del bot entero

TIEMPO_SMTP_TRABAJADOR = 10.0  # segundos: un correo lento no puede parar la cola


def _alertar(conn: sqlite3.Connection, alerta: Alerta, ahora: datetime, canal: Canal = PAGINA) -> None:
    """Las únicas alertas que manda el proceso «trabajar» son las críticas (meta_permisos, meta_token, meta_caida):
    con SMTP de 10 s como mucho y nunca dentro de una transacción (no puede tener la base bloqueada mientras espera
    al correo)."""
    if conn.in_transaction:
        log.error("Alerta «%s» no enviada: había una transacción abierta", alerta.asunto)
        return
    try:
        with alertas.tiempo_smtp(TIEMPO_SMTP_TRABAJADOR):
            alertas.enviar_alerta(conn, alerta, ahora, canal)
    except Exception:  # el correo nunca tumba al bot
        log.exception("No se pudo enviar la alerta «%s»", alerta.asunto)



def _parar_por_meta(conn: sqlite3.Connection, e: GraphError, ahora: datetime, que: str,
                    canal: Canal = PAGINA) -> None:
    """Permisos o token: el bot entero se para hasta que una persona lo resuelva (CONTRATOS §5) y se avisa. En el
    perfil no debería pasar (solo lanza ErrorPerfil, ErrorRed o ParadaCanal); si pasa, se para solo el perfil."""
    if canal is not PAGINA:
        modo, evento = "parado_revision", f"{canal.nombre}_revision"
        mensaje = "Parado: error inesperado del perfil"
        asunto = redaccion.asunto(redaccion.TE_NECESITA, "El perfil del bot se paró")
        cuerpo = ("El perfil dio un error que el bot no esperaba y se paró. La Página sigue funcionando.\n\n"
                  "Qué hay que hacer: reenvía este correo a soporte. Los comentarios esperan en la cola.")
    elif e.token_invalido:
        modo, evento = "token_invalido", "meta_token"
        mensaje = "Reconectar la Página: Meta no acepta el token"
        asunto = redaccion.asunto(redaccion.TE_NECESITA, "Hay que reconectar la Página de Facebook")
        cuerpo = ("Meta dice " + redaccion.aviso("token") + ". El bot se paró y no escribe a nadie.\n\n"
                  "Qué hay que hacer: avisa a soporte para que pegue un token nuevo en «Panel del bot» → Conexión "
                  "(«Guardar token» comprueba el token y reanuda el bot). Los comentarios esperan en la cola.")
    else:
        modo, evento = "parado_revision", "meta_permisos"
        mensaje = "Parado: Meta no deja mandar mensajes desde la Página"
        asunto = redaccion.asunto(redaccion.TE_NECESITA, "Meta no deja al bot mandar mensajes")
        if e.code == 100 and e.subcode == 33:
            explicacion = ("Meta no deja acceder (100/33): falta permiso o Advanced Access, o el comentario ya no "
                           "existe.")
        else:
            explicacion = "Meta dice " + redaccion.aviso("permisos") + "."
        cuerpo = (explicacion + " El bot se paró y no escribe a nadie.\n\n"
                  "Qué hay que hacer: reenvía este correo a soporte. Cuando esté resuelto, pulsa «Reanudar» en "
                  "«Panel del bot» → Inicio. Los comentarios esperan en la cola.")
    detalle = f"{que}: {e.detalle}"
    hasta = None
    if canal.sigue_solo:  # §12: no espera a «Reanudar»: prueba otra vez sola a los 15 min
        hasta = ahora + REPROBAR_PARADA
        mensaje += " (lo vuelve a intentar solo cada 15 min)"
        cuerpo = cuerpo.replace("El bot se paró y no escribe a nadie.",
                                "El bot no puede escribir a nadie, pero lo vuelve a intentar solo cada 15 minutos y "
                                "sigue en cuanto Meta lo acepte (te avisamos por correo).")
    Freno(conn, canal).poner(modo, ahora, mensaje, evento, detalle[:500], hasta)
    log.error("Bot parado (%s) por Meta: %s", modo, e.detalle)
    if canal.sigue_solo and not _toca_correo_parada(conn, ahora, canal):
        return  # ya se avisó de esta parada hace menos de un día
    _alertar(conn, Alerta("necesita_persona", asunto, cuerpo + redaccion.tecnico(e.detalle)), ahora, canal)
    if canal.sigue_solo:
        _evento(conn, "correo_parada", f"{modo}: {e.codigo}", ahora, canal)


def _max_evento(conn: sqlite3.Connection, canal: Canal, donde: str, *args) -> str | None:
    return conn.execute(f"SELECT MAX(creado_en) FROM eventos WHERE plataforma = ? AND ({donde})",
                        (canal.plataforma, *args)).fetchone()[0]


def _toca_correo_parada(conn: sqlite3.Connection, ahora: datetime, canal: Canal) -> bool:
    """§12: correo al pararse; si la parada sigue (reintentos cada 15 min), un recordatorio al día como mucho. Tras
    volver a la normalidad (`meta_recuperado` o «Reanudar» a mano), la siguiente parada avisa otra vez."""
    correo = _max_evento(conn, canal, "tipo = 'correo_parada'")
    if not correo:
        return True
    vuelta = _max_evento(conn, canal, "tipo = 'meta_recuperado' OR (tipo = 'reanudar' AND detalle LIKE ?)",
                         "reanudado a mano%")
    return bool(vuelta and vuelta >= correo) or ahora - _fecha(correo) >= RECORDAR_PARADA


def revisar_recuperacion(conn: sqlite3.Connection, ahora: datetime, canal: Canal = PAGINA) -> bool:
    """§12: tras un reintento solo (`reintento_meta`), la primera acción `ok` del canal con el bot activo apunta
    `meta_recuperado` y avisa por correo «El bot volvió a funcionar solo». True si avisó. Fuera de transacciones."""
    reintento = _max_evento(conn, canal, "tipo = 'reintento_meta'")
    if not reintento:
        return False
    recuperado = _max_evento(conn, canal, "tipo = 'meta_recuperado'")
    if recuperado and recuperado >= reintento:
        return False
    fila = conn.execute("SELECT modo FROM estado_bot WHERE id = ?", (canal.fila_estado,)).fetchone()
    if fila is None or fila["modo"] != "activo":
        return False
    if not conn.execute("SELECT 1 FROM acciones WHERE plataforma = ? AND resultado = 'ok' AND hecho_en >= ? LIMIT 1",
                        (canal.plataforma, reintento)).fetchone():
        return False
    _evento(conn, "meta_recuperado", "Meta volvió a aceptar los envíos: el bot sigue solo", ahora, canal)
    donde = "la Página" if canal is PAGINA else "el perfil"
    _alertar(conn, Alerta("frenado", redaccion.asunto(redaccion.SOLO_AVISO,
                                                      f"El bot volvió a funcionar solo ({donde})"),
                          f"Facebook vuelve a aceptar los mensajes de {donde} y el bot ya sigue trabajando. No tienes "
                          "que hacer nada. Los comentarios que esperaban se están atendiendo."), ahora, canal)
    return True


def _parar_por_limite(conn: sqlite3.Connection, e: GraphError, ahora: datetime, que: str,
                      canal: Canal = PAGINA) -> datetime:
    """Límite de envíos de Meta: `limite_meta` hasta el fin del escalón (1 h → 4 h → 24 h). Si el último límite fue
    hace poco (menos de su pausa + 24 h), se sube un escalón; si no, se vuelve a 1 h. Devuelve hasta cuándo. (En el
    perfil, con su modo y su evento de freno, en su fila: nunca para la Página.)"""
    e_bot = conn.execute("SELECT nivel_ritmo FROM estado_bot WHERE id = ?", (canal.fila_estado,)).fetchone()
    ultimo = conn.execute("SELECT MAX(creado_en) FROM eventos WHERE tipo = ? AND plataforma = ?",
                          (canal.ev_limite, canal.plataforma)).fetchone()[0]
    nivel_previo = (e_bot["nivel_ritmo"] if e_bot else 1) or 1
    if ultimo and ahora - _fecha(ultimo) < reglas.duracion_pausa(nivel_previo) + timedelta(hours=24):
        nivel = min(nivel_previo + 1, len(reglas.PAUSAS_LIMITE))
    else:
        nivel = 1
    pausa = reglas.duracion_pausa(nivel)
    hasta = ahora + pausa
    quien = "Meta" if canal is PAGINA else "Facebook"
    with db.junto(conn):
        Freno(conn, canal).poner(canal.modo_freno, ahora,
                                 f"{quien} pidió esperar: pausa de {reglas.texto_duracion(pausa)}", canal.ev_limite,
                                 f"{que}: pausa {reglas.texto_duracion(pausa)} · {e.detalle}"[:500], hasta)
        conn.execute("UPDATE estado_bot SET nivel_ritmo = ? WHERE id = ?", (nivel, canal.fila_estado))
    log.warning("Límite de Meta: pausa de %s (%s)", reglas.texto_duracion(pausa), e.detalle)
    return hasta


def _ultima_caida(conn: sqlite3.Connection, canal: Canal) -> str | None:
    return conn.execute("SELECT MAX(creado_en) FROM eventos WHERE tipo = ? AND plataforma = ?",
                        (canal.ev_caida, canal.plataforma)).fetchone()[0]


def circuito_abierto(conn: sqlite3.Connection, ahora: datetime, canal: Canal = PAGINA) -> datetime | None:
    """Si el cortacircuitos del canal saltó hace menos de 30 min, hasta cuándo esperar. En la Página (§12) ya no hay
    pausa: siempre None."""
    if canal.sigue_solo:
        return None
    ultimo = _ultima_caida(conn, canal)
    if ultimo and ahora < _fecha(ultimo) + CORTE_PAUSA:
        return _fecha(ultimo) + CORTE_PAUSA
    return None


def revisar_cortacircuitos(conn: sqlite3.Connection, ahora: datetime, canal: Canal = PAGINA) -> bool:
    """5 errores temporales seguidos (red o 5xx de Meta) en comentarios distintos → 30 min sin procesar, evento
    `meta_caida` y alerta. El modo sigue `activo`. Un éxito (o cualquier otro resultado) corta la racha. Se cuenta
    desde la última vez que saltó."""
    if circuito_abierto(conn, ahora, canal):
        return False
    desde = _ultima_caida(conn, canal) or ""
    marcas = ",".join("?" * len(TIPOS_LLAMADA))
    if canal.sigue_solo and desde and not conn.execute(
            f"SELECT 1 FROM acciones WHERE plataforma = ? AND tipo IN ({marcas}) AND hecho_en > ? "
            "AND resultado NOT IN ('temporal', 'simulado') LIMIT 1", (canal.plataforma, *TIPOS_LLAMADA, desde)).fetchone():
        return False  # un aviso por caída (usuario, 11 dic): desde el último, nada ha vuelto a salir bien
    filas = conn.execute(f"SELECT comentario_id, resultado FROM acciones WHERE plataforma = ? AND tipo IN ({marcas}) "
                         "AND hecho_en > ? AND resultado != 'simulado' ORDER BY id DESC LIMIT 100",
                         (canal.plataforma, *TIPOS_LLAMADA, desde)).fetchall()
    distintos = set()
    for f in filas:
        if f["resultado"] != "temporal":
            break
        distintos.add(f["comentario_id"])
    if len(distintos) < CORTE_ERRORES:
        return False
    minutos = int(CORTE_PAUSA.total_seconds() // 60)
    if canal.sigue_solo:  # §12: sin pausa; solo el aviso. Cada comentario sigue con sus 3 intentos.
        quien = "Meta" if canal is PAGINA else "El perfil"
        que = ("Las últimas llamadas a Meta fallaron (sin conexión o Meta caído)" if canal is PAGINA else
               "Las últimas acciones del perfil fallaron (la computadora del perfil o Facebook no responden)")
        _evento(conn, canal.ev_caida, f"{CORTE_ERRORES} errores temporales seguidos ({canal.nombre}): el bot sigue "
                                      "intentándolo cada minuto", ahora, canal)
        log.error("%s no responde: el bot sigue intentándolo", quien)
        _alertar(conn, Alerta(
            "frenado", redaccion.asunto(redaccion.SOLO_AVISO,
                                        f"{quien} no responde: el bot sigue intentándolo cada minuto"),
            f"{que}. El bot no se para: reintenta cada minuto y, si un mensaje privado no puede salir, contesta en "
            "el comentario que escriban la palabra clave por Messenger.\n\nSi este aviso se repite durante horas, "
            "revisa el internet de la computadora o reenvía este correo a soporte."), ahora, canal)
        return False
    if canal is not PAGINA:
        _evento(conn, canal.ev_caida, f"{CORTE_ERRORES} errores temporales seguidos del perfil: el perfil espera "
                                      f"{minutos} min", ahora, canal)
        log.error("Cortacircuitos del perfil: 30 min sin procesar")
        _alertar(conn, Alerta(
            "frenado", redaccion.asunto(redaccion.SOLO_AVISO, "El perfil no responde: el bot espera 30 min"),
            "Las últimas acciones del perfil fallaron (la computadora del perfil o Facebook no responden). El perfil "
            "espera 30 minutos y lo vuelve a intentar solo. La Página sigue. Los comentarios esperan en la cola.\n\n"
            "Si este aviso se repite varias veces, reenvía este correo a soporte."), ahora, canal)
        return True
    return False


# ---------------------------------------------------------------- modo desborde


def desborde_por_modo(conn: sqlite3.Connection, ahora: datetime, canal: Canal = PAGINA) -> str | None:
    """Con el bot en `limite_meta` o el cortacircuitos abierto, ¿se sigue con el desborde? Devuelve el motivo
    (`limite` | `caida`) o None. Nunca con el panel en pausa o apagado, ni con una parada que resuelve una persona.
    Si el propio desborde provocó el límite, no se insiste hasta que acabe la pausa; con Meta caído, al primer fallo
    del desborde tampoco."""
    cfg = _cfg(conn, canal)
    if not cfg["desborde"] or cfg["apagado"] or cfg["orden_pausa"]:
        return None
    fila = conn.execute("SELECT modo FROM estado_bot WHERE id = ?", (canal.fila_estado,)).fetchone()
    modo = fila["modo"] if fila else None
    # Con el cortacircuitos abierto, al primer fallo del desborde no se insiste (también en `limite_meta`).
    caida = None
    if canal.sigue_solo and conn.execute(
            "SELECT 1 FROM acciones WHERE plataforma = ? AND tipo = 'respuesta_desborde' AND hecho_en > ? "
            "AND resultado NOT IN ('ok', 'simulado') LIMIT 1", (canal.plataforma, iso(ahora - REINTENTO_DM))).fetchone():
        return None  # §12: sin pausa de 30 min, pero tras un fallo del desborde se espera 1 min (no se martillea)
    inicio = None if canal.sigue_solo else _ultima_caida(conn, canal)
    if inicio and ahora < _fecha(inicio) + CORTE_PAUSA:
        if conn.execute("SELECT 1 FROM acciones WHERE plataforma = ? AND tipo = 'respuesta_desborde' AND hecho_en >= ? "
                        "AND resultado NOT IN ('ok', 'simulado') LIMIT 1", (canal.plataforma, inicio)).fetchone():
            return None
        caida = "caida"
    if modo == canal.modo_freno:  # la plataforma pidió esperar (Página: `limite_meta`; perfil: `frenado`)
        if not canal.desborde_por_freno:
            return None
        ultimo = conn.execute("SELECT detalle FROM eventos WHERE tipo = ? AND plataforma = ? ORDER BY id DESC LIMIT 1",
                              (canal.ev_limite, canal.plataforma)).fetchone()
        return None if ultimo and (ultimo[0] or "").startswith(QUE_DESBORDE) else "limite"
    return caida if modo == "activo" else None


def _puede_desborde(conn: sqlite3.Connection, c: sqlite3.Row, cfg: dict) -> bool:
    """¿Este comentario puede ir por el desborde? Solo uno nuevo y sin marca (nunca con el DM en el aire), si la
    persona no tiene ya un desborde en esa publicación y hay textos de desborde activos."""
    if not cfg["desborde"] or c["motivo"] is not None or c["estado"] not in ("pendiente", "reintentar"):
        return False
    if c["user_id"]:
        marcas = ",".join("?" * len(MARCAS_DESBORDE))
        if conn.execute(f"SELECT 1 FROM comentarios WHERE user_id = ? AND post_id = ? AND id != ? AND "
                        f"(estado = 'completado_desborde' OR motivo IN ({marcas})) LIMIT 1",
                        (c["user_id"], c["post_id"], c["id"], *MARCAS_DESBORDE)).fetchone():
            return False
    return conn.execute("SELECT 1 FROM textos WHERE tipo = 'respuesta_desborde' AND activo = 1 LIMIT 1"
                        ).fetchone() is not None


def _hueco_desborde(conn: sqlite3.Connection, ahora: datetime, cfg: dict, canal: Canal) -> bool:
    """Ritmo propio del desborde: menos de `tope_diario_desborde` publicadas en 24 h y al menos SEPARACION_DESBORDE
    desde el último intento (también los fallidos: tampoco se martillea a Meta)."""
    hechas, ultimo = conn.execute(
        "SELECT COALESCE(SUM(resultado = 'ok'), 0), MAX(hecho_en) FROM acciones WHERE plataforma = ? "
        "AND tipo = 'respuesta_desborde' AND resultado != 'simulado' AND hecho_en > ?",
        (canal.plataforma, iso(ahora - timedelta(hours=24)))).fetchone()
    if hechas >= cfg["tope_diario_desborde"]:
        return False
    return ultimo is None or ahora - _fecha(ultimo) >= SEPARACION_DESBORDE


# Comentarios que pueden ir por el desborde (para la cola): nuevos o ya marcados, y sin otro desborde de la misma
# persona en esa publicación. Parámetros: MARCAS_DESBORDE dos veces.
_SQL_APTO_DESBORDE = (
    "(estado IN ('pendiente', 'reintentar') AND (motivo IS NULL OR motivo IN (?, ?)) AND NOT EXISTS ("
    "SELECT 1 FROM comentarios o WHERE comentarios.user_id IS NOT NULL AND o.user_id = comentarios.user_id "
    "AND o.post_id = comentarios.post_id AND o.id != comentarios.id "
    "AND (o.estado = 'completado_desborde' OR o.motivo IN (?, ?))))")


def _desborde(conn: sqlite3.Connection, graph: Graph, c: sqlite3.Row, ahora: datetime, rng: random.Random,
              cfg: dict, por: str, canal: Canal) -> tuple[str, str | None]:
    """Empieza el desborde de un comentario: lo marca `pendiente_desborde` (commit, condicional) y publica."""
    if not _hueco_desborde(conn, ahora, cfg, canal):
        return c["estado"], "sin_cupo"  # espera en la cola, en su sitio
    with db.junto(conn, inmediata=True):
        n = conn.execute(
            "UPDATE comentarios SET motivo = ?, intentos = 0, listo_desde = NULL, actualizado_en = ? "
            "WHERE id = ? AND estado = ? AND intentos = ? AND motivo IS ?",
            (PENDIENTE_DESBORDE, iso(ahora), c["id"], c["estado"], c["intentos"], c["motivo"])).rowcount
    if n != 1:
        log.warning("Comentario %s: otro proceso lo cambió; no se toca", c["id"])
        return _estado(conn, c["id"]), "espera"
    log.info("Comentario %s: desborde (%s)", c["id"], POR_QUE_DESBORDE.get(por, por))
    return _responder(conn, graph, c["id"], ahora, rng, cfg, clase="desborde", por=por, canal=canal), None


def _contacto_desborde(conn: sqlite3.Connection, c: sqlite3.Row) -> None:
    """Quien recibió el desborde: si escribe por Messenger (con ese id), se le manda la información."""
    if not c["user_id"]:
        return
    conn.execute(
        "INSERT INTO contactos (user_id, usuario, nombre, resultado, origen, post_origen, plataforma) "
        "VALUES (?, ?, ?, 'desborde', 'comentario', ?, ?) "
        "ON CONFLICT(user_id) DO UPDATE SET "
        "resultado = CASE WHEN contactos.resultado IS NULL OR contactos.resultado IN ('info_error', "
        "'info_fuera_de_plazo') THEN 'desborde' ELSE contactos.resultado END, "
        "usuario = CASE WHEN contactos.usuario = '' THEN excluded.usuario ELSE contactos.usuario END, "
        "post_origen = COALESCE(contactos.post_origen, excluded.post_origen)",
        (c["user_id"], c["nombre"] or "", textos.nombre_de_pila(c["nombre"]) or None, c["post_id"], c["plataforma"]))


# ---------------------------------------------------------------- reglas


def _motivo_salto(conn: sqlite3.Connection, c: sqlite3.Row, page_id: str, cfg: dict, ahora: datetime) -> str | None:
    pub = conn.execute("SELECT activa FROM publicaciones WHERE id = ?", (c["post_id"],)).fetchone()
    if pub is not None and not pub["activa"]:
        return "publicacion_inactiva"
    if reglas.es_propio(c["user_id"], page_id):
        return "propio"
    if reglas.es_equipo(c["user_id"], c["nombre"], cfg["cuentas_equipo"]):
        return "equipo"
    if reglas.es_ofensivo(c["texto"], cfg["palabras_ofensivas"]):
        return "ofensivo"
    if c["es_respuesta"] and not cfg["responder_respuestas"]:
        return "respuesta_a_comentario"
    if reglas.ya_atendido(conn, c["user_id"], c["post_id"], sin=c["id"]):
        return "ya_atendido"
    if ahora >= _caduca(c):
        return "caducado"
    return None


PREFIJO_PERFIL = "perfil:"


def es_usuario_prueba(user_id: str | None, nombre: str | None, cfg: dict) -> bool:
    """¿Es un usuario de prueba? Solo por id (from.id o PSID): un desconocido con el mismo nombre NO lo es. El nombre
    solo cuenta si el comentario no trae id."""
    lista = [str(x).strip() for x in cfg["usuarios_prueba"] if str(x).strip()]
    if user_id:
        uid = str(user_id).strip()
        candidatos = {uid}
        if uid.startswith(PREFIJO_PERFIL):  # perfil: vale el número o el alias sin el prefijo
            resto = uid.removeprefix(PREFIJO_PERFIL)
            candidatos |= {resto, resto.removeprefix("u:")}
        return bool(candidatos & set(lista))
    return bool(nombre) and reglas.es_equipo(None, nombre, lista)


# ---------------------------------------------------------------- reclamar un paso (antes de llamar a Graph)


def _reclamar(conn: sqlite3.Connection, c: sqlite3.Row | dict, ahora: datetime, sumar: bool = True, **cambios) -> bool:
    """Toma el paso para este proceso: UPDATE condicional (mismo estado, intentos y motivo que cuando se leyó) con
    commit. Si otro proceso (o un aviso de Meta, p. ej. «comentario borrado») lo cambió entretanto, rowcount = 0 y
    no se llama a Graph."""
    columnas = "".join(f"{k} = ?, " for k in cambios)
    with db.junto(conn, inmediata=True):
        n = conn.execute(
            f"UPDATE comentarios SET {columnas}intentos = intentos + ?, actualizado_en = ? "
            "WHERE id = ? AND estado = ? AND intentos = ? AND motivo IS ?",
            (*cambios.values(), 1 if sumar else 0, iso(ahora), c["id"], c["estado"], c["intentos"],
             c["motivo"])).rowcount
    if n != 1:
        log.warning("Comentario %s: otro proceso lo cambió; no se toca", c["id"])
    return n == 1


def _estado(conn: sqlite3.Connection, cid: str) -> str:
    c = _fila(conn, cid)
    return c["estado"] if c else "desconocido"


# ---------------------------------------------------------------- reintentos de un comentario


def _caducar(conn: sqlite3.Connection, c: sqlite3.Row | dict, ahora: datetime, motivo: str = "caducado",
             **campos) -> str:
    """Saltar un comentario. Si su DM quedó «en el aire», se queda `fallido/dm_incierto`: así sigue contando como
    ya atendido y esa persona nunca recibe un segundo DM en esa publicación."""
    if c["motivo"] == DM_INCIERTO:
        _cambiar(conn, c["id"], ahora, estado="fallido", motivo=DM_INCIERTO, listo_desde=None,
                 **{"ultimo_error": f"saltado ({motivo}) con el DM en el aire", **campos})
        _atencion(conn, c["id"], c["nombre"], "no se sabe si le llegó el mensaje privado", ahora,
                  de_plataforma(c["plataforma"]))
        return "fallido"
    _cambiar(conn, c["id"], ahora, estado="saltado", motivo=motivo, listo_desde=None, **campos)
    return "saltado"


RE_NO_EMPEZADO = re.compile(r"^\w+: no_empezado\b")


def no_empezado(e: BaseException) -> bool:
    """¿El agente del perfil devolvió `no_empezado` (no tocó Facebook)? `remoto.interpretar` lo lanza como
    `ErrorRed("<tipo>: no_empezado …", quiza_enviado=False)`."""
    if not isinstance(e, ErrorRed) or e.quiza_enviado:
        return False
    marca = getattr(e, "no_empezado", None)  # §15.2: la pone remoto (también «sin entregar a la computadora»)
    if isinstance(marca, bool):
        return marca
    return bool(RE_NO_EMPEZADO.match(str(e.mensaje)))


def _reintento(conn: sqlite3.Connection, cid: str, e: BaseException, ahora: datetime, fase: str,
               motivo: str | None) -> str:
    """Error temporal (o desconocido) en una fase: espera 1, 2, 5, 15 y 30 min (5 reintentos, 6 intentos en total);
    tras el 6.º intento fallido, final. `fase`: dm | publica | alt | desborde | error.

    Página (§12, `canal.sigue_solo`): el DM se reintenta cada minuto, como mucho 3 intentos. Después, si ningún
    intento pudo salir, va por `respuesta_error`; si alguno quedó en el aire, `fallido/dm_incierto` sin nada público y
    aviso de atención. Una respuesta pública sin DM que agota sus intentos también pide atención."""
    c = _fila(conn, cid)
    canal = de_plataforma(c["plataforma"])
    if no_empezado(e) and c["intentos"]:
        # CONTRATOS §15, punto 2: la computadora no llegó a tocar Facebook (p. ej. sin internet): no gasta intento.
        _cambiar(conn, cid, ahora, intentos=c["intentos"] - 1)
        c = _fila(conn, cid)
    intentos = c["intentos"]
    comun = {"codigo_error": _codigo(e), "ultimo_error": _detalle(e)}
    if canal.sigue_solo and fase == "dm":
        if intentos >= INTENTOS_DM_SEGUIDOS:
            if motivo == DM_INCIERTO and not canal.reintento_dm_seguro:
                # §41 (perfil): no se pudo comprobar en el chat si el DM llegó. Nunca se repite; respuesta de error
                # en su comentario. `dm_texto_id` deja a la persona como atendida en esta publicación.
                _cambiar(conn, cid, ahora, estado="reintentar", listo_desde=None, motivo=PENDIENTE_ERROR, intentos=0,
                         dm_texto_id=c["dm_texto_id"] or _texto_dm_cualquiera(conn), **comun)
                _evento(conn, "error", f"{cid}: no se pudo comprobar si el DM llegó tras {intentos} intentos: no se "
                                       "repite; respuesta de error en su comentario", ahora, canal)
                _atencion(conn, cid, c["nombre"], "no se sabe si le llegó el mensaje privado (no se pudo mirar en el "
                          "chat); se le responde en su comentario", ahora, canal)
                return "reintentar"
            if motivo == DM_INCIERTO:
                _cambiar(conn, cid, ahora, estado="fallido", listo_desde=None, motivo=DM_INCIERTO, **comun)
                _evento(conn, "error", f"{cid}: no se sabe si el DM llegó tras {intentos} intentos: no se publica "
                                       "nada", ahora, canal)
                _atencion(conn, cid, c["nombre"], "no se sabe si le llegó el mensaje privado (Meta no contestó)",
                          ahora, canal)
                return "fallido"
            log.warning("Comentario %s: el DM no salió en %s intentos; respuesta pública de error", cid, intentos)
            _cambiar(conn, cid, ahora, estado="reintentar", listo_desde=None, motivo=PENDIENTE_ERROR, intentos=0,
                     **comun)
            return "reintentar"
        listo = ahora + REINTENTO_DM
        if listo >= _caduca(c):
            return _caducar(conn, _con_motivo(c, motivo), ahora, **comun)
        _cambiar(conn, cid, ahora, estado="reintentar", listo_desde=iso(listo), motivo=motivo, **comun)
        return "reintentar"
    if intentos > len(REINTENTOS):
        if fase == "publica":
            _cambiar(conn, cid, ahora, estado="completado", listo_desde=None, **comun,
                     motivo=f"respuesta pública no publicada tras {intentos} intentos"[:300])
            return "completado"
        _cambiar(conn, cid, ahora, estado="fallido", listo_desde=None, motivo=motivo, **comun)
        log.warning("Comentario %s fallido tras %s intentos: %s", cid, intentos, _detalle(e))
        if fase in ("alt", "desborde", "error"):
            _atencion(conn, cid, c["nombre"], "no se pudo publicar la respuesta en su comentario", ahora, canal)
        return "fallido"
    listo = ahora + REINTENTOS[max(intentos, 1) - 1]
    if fase == "dm" and listo >= _caduca(c):
        return _caducar(conn, _con_motivo(c, motivo), ahora, **comun)
    estado = "dm_enviado" if fase == "publica" else "reintentar"
    _cambiar(conn, cid, ahora, estado=estado, listo_desde=iso(listo), motivo=motivo, **comun)
    return estado


def _esperar_limite(conn: sqlite3.Connection, cid: str, e: GraphError, ahora: datetime, fase: str,
                    motivo: str | None, canal: Canal) -> str:
    """Límite de Meta: el intento no cuenta; el comentario espera al fin de la pausa (o caduca si no llega). Si lo
    provocó el desborde, el detalle empieza por QUE_DESBORDE: así no se insiste con más desborde en esa pausa."""
    que = f"{QUE_DESBORDE}, comentario {cid}" if fase == "desborde" else f"comentario {cid}"
    hasta = _parar_por_limite(conn, e, ahora, que, canal)
    c = _fila(conn, cid)
    comun = {"codigo_error": e.codigo, "ultimo_error": e.detalle[:500], "intentos": max(c["intentos"] - 1, 0)}
    if fase == "dm" and canal.sigue_solo and motivo is None and _leer(conn, "desborde", canal):
        # §12, punto 1: no espera al fin de la pausa; durante la espera va por el desborde como los demás.
        _cambiar(conn, cid, ahora, estado="reintentar", listo_desde=None, motivo=None, **comun)
        return "reintentar"
    if fase == "dm" and hasta >= _caduca(c):
        return _caducar(conn, _con_motivo(c, motivo), ahora, **comun)
    estado = "dm_enviado" if fase == "publica" else "reintentar"
    _cambiar(conn, cid, ahora, estado=estado, listo_desde=iso(hasta), motivo=motivo, **comun)
    return estado


def _por_permisos(conn: sqlite3.Connection, cid: str, e: GraphError, ahora: datetime, fase: str,
                  motivo: str | None, que: str, canal: Canal) -> str:
    """Token o permisos de verdad: el bot entero se para. En el DM el comentario queda `fallido` (CONTRATOS §2); en
    la respuesta pública se queda donde estaba (el DM ya salió o falta la alternativa) y sigue solo al reanudar."""
    c = _fila(conn, cid)
    comun = {"codigo_error": e.codigo, "ultimo_error": e.detalle[:500], "listo_desde": None}
    if fase == "dm" and canal.sigue_solo:
        # §12, punto 2: el DM no salió; vuelve a la cola (sin gastar el intento) y sale cuando Meta lo acepte.
        _cambiar(conn, cid, ahora, estado="reintentar", motivo=motivo, intentos=max(c["intentos"] - 1, 0), **comun)
    elif fase == "dm":
        _cambiar(conn, cid, ahora, estado="fallido", motivo=motivo, **comun)
    else:
        _cambiar(conn, cid, ahora, motivo=motivo, intentos=max(c["intentos"] - 1, 0), **comun)
    _parar_por_meta(conn, e, ahora, f"{que} al comentario {cid}", canal)
    return _estado(conn, cid)


BORRADOS_ANTES_DE_PARAR = 3  # tantos «comentario borrado» en 1 h huelen a permisos, no a borrados


def _cien_treinta_y_tres(conn: sqlite3.Connection, graph: Graph, cid: str, e: GraphError, ahora: datetime,
                         fase: str, motivo: str | None, que: str, canal: Canal) -> str:
    """100/33 = «el objeto no existe o falta permiso». Antes de parar el bot entero se mira qué es: si el token va
    bien y el comentario ya no existe, solo se salta ese comentario (`comentario_borrado`). Si se repite mucho, es
    permisos de verdad y el bot se para."""
    try:
        graph.comprobar_token()
        existe = graph.comentario_existe(cid)
    except GraphError as e2:
        if e2.token_invalido or e2.permisos:
            return _por_permisos(conn, cid, e2, ahora, fase, motivo, que, canal)
        if e2.limite:  # límite de Meta al comprobar: la misma espera escalonada que en el envío
            return _esperar_limite(conn, cid, e2, ahora, fase, motivo, canal)
        if e2.temporal or e2.status >= 500:  # Meta pasajera: no se para el bot por esto
            return _reintento(conn, cid, e2, ahora, fase, motivo)
        return _por_permisos(conn, cid, e, ahora, fase, motivo, que, canal)
    except Exception as e2:  # sin saberlo, se reintenta más tarde
        estado = _reintento(conn, cid, e2, ahora, fase, motivo)
        if isinstance(e2, ParadaCanal):
            raise
        return estado
    if existe:
        return _por_permisos(conn, cid, e, ahora, fase, motivo, que, canal)
    recientes = conn.execute("SELECT COUNT(*) FROM eventos WHERE tipo = 'comentario_borrado' AND plataforma = ? "
                             "AND creado_en > ?", (canal.plataforma, iso(ahora - timedelta(hours=1)))).fetchone()[0]
    if recientes + 1 >= BORRADOS_ANTES_DE_PARAR:
        return _por_permisos(conn, cid, e, ahora, fase, motivo, que, canal)
    _evento(conn, "comentario_borrado", f"{cid}: Meta dice 100/33 y el comentario ya no existe", ahora, canal)
    comun = {"codigo_error": e.codigo, "ultimo_error": e.detalle[:500]}
    if fase == "publica":  # el DM ya llegó: no hay dónde publicar
        _cambiar(conn, cid, ahora, estado="completado", listo_desde=None,
                 motivo="respuesta pública no publicada: comentario borrado", **comun)
        return "completado"
    return _caducar(conn, _con_motivo(_fila(conn, cid), motivo), ahora, "comentario_borrado", **comun)


# ---------------------------------------------------------------- un comentario


def procesar_comentario(conn: sqlite3.Connection, graph: Graph, comment_id: str, ahora: datetime,
                        rng: random.Random, canal: Canal = PAGINA) -> str:
    """Atiende un comentario de la cola de ese canal. Devuelve el estado final o el nuevo."""
    return _procesar(conn, graph, comment_id, ahora, rng, canal)[0]


def _procesar(conn: sqlite3.Connection, graph: Graph, cid: str, ahora: datetime,
              rng: random.Random, canal: Canal = PAGINA) -> tuple[str, str | None]:
    """Plan 2.0 (D2, P1): reglas de salto → modo prueba → cupo del día → turno de ritmo → respuesta pública → a los
    5 s el DM. (estado, por qué parar el lote o None). Motivos para parar: `modo`, `sin_cupo`, `textos`, `ritmo`,
    `espera`."""
    c = _fila(conn, cid)
    if c is None:
        return "desconocido", "espera"
    if c["plataforma"] != canal.plataforma:
        # Nunca: la Página no llama a Graph con un comentario del perfil, ni el perfil con uno de la Página.
        log.error("Comentario %s es de %s, no de %s: no se toca", cid, c["plataforma"], canal.plataforma)
        return c["estado"], "espera"
    if c["estado"] in FINALES or c["estado"] not in EN_COLA:
        return c["estado"], "espera"
    if c["listo_desde"] and _fecha(c["listo_desde"]) > ahora:
        return c["estado"], "ritmo" if c["estado"] == PUBLICA_ENVIADA else "espera"
    if not puede_trabajar(conn, canal) or circuito_abierto(conn, ahora, canal):
        return c["estado"], "modo"
    cfg = _cfg(conn, canal)
    prueba = cfg["modo_prueba"] and not es_usuario_prueba(c["user_id"], c["nombre"], cfg)
    if c["estado"] != "pendiente":  # publica_enviada o reintentar: solo falta el DM
        if prueba:
            # El modo de prueba se activó después de la pública: no se manda el DM a quien no es de prueba.
            _cambiar(conn, cid, ahora, estado="simulado", listo_desde=None,
                     motivo="modo de prueba: no se mandó el mensaje privado (la respuesta pública sí salió)")
            return "simulado", None
        return _dm_v2(conn, graph, c, ahora, rng, cfg, canal)

    if c["motivo"] == PUBLICA_INCIERTA:
        # La pública se encargó y no se supo el resultado (p. ej. el proceso se cayó): nunca se repite (I2).
        _cambiar(conn, cid, ahora, estado=PUBLICA_ENVIADA, intentos=0, listo_desde=iso(ahora + ESPERA_ANTES_DEL_DM))
        return PUBLICA_ENVIADA, "ritmo"

    motivo = _motivo_salto(conn, c, graph.page_id, cfg, ahora)
    if motivo:
        log.info("Comentario %s saltado: %s", cid, motivo)
        return _caducar(conn, c, ahora, motivo), None
    if prueba:
        return _simular(conn, c, ahora, rng), None

    cupo = ritmo.cupo_dm(conn, ahora, canal)
    if not cupo.ok:
        if cupo.hasta and cupo.hasta >= _caduca(c):
            return _caducar(conn, c, ahora), None
        return c["estado"], "sin_cupo"  # P6: espera en la cola, en su sitio, al día siguiente
    if _antes_de_su_turno(conn, ahora, canal):
        return c["estado"], "ritmo"  # «Cada cuánto escribe» (CONTRATOS §14.1)
    if not _dm_preparable(conn, c, ahora, rng, canal):
        return c["estado"], "textos"  # sin DM posible no se publica nada: la pública promete el mensaje
    return _publica_v2(conn, graph, c, ahora, rng, canal)


def _dm_preparable(conn: sqlite3.Connection, c: sqlite3.Row, ahora: datetime, rng: random.Random,
                   canal: Canal) -> bool:
    """¿Hay texto de DM listo (y, en el perfil, con la marca de la publicación)? Si no, se espera sin publicar."""
    try:
        _texto_id, texto = textos.preparar(conn, "dm", c["nombre"], c["post_id"], rng)
    except (textos.SinTextos, textos.SinLanding) as e:
        _evento(conn, "error", f"No se puede preparar el mensaje privado: {e}", ahora, canal)
        _cambiar(conn, c["id"], ahora, listo_desde=iso(ahora + ESPERA_SIN_TEXTOS))
        return False
    if not canal.reintento_dm_seguro and _marca_perfil(c["post_id"]) not in texto:
        # CONTRATOS §15, punto 8: el DM del perfil lleva la marca (`utm_content` que pone {landing}). El aviso, como
        # mucho uno cada 24 h (CONTRATOS §17).
        if not conn.execute("SELECT 1 FROM eventos WHERE tipo = 'falta_texto' AND plataforma = ? AND creado_en > ? "
                            "LIMIT 1", (canal.plataforma, iso(ahora - AVISO_FALTA_TEXTO))).fetchone():
            _evento(conn, "falta_texto", "El mensaje privado del perfil no lleva el enlace ({landing}) con la marca "
                                         "de la publicación: no se envía. Añade {landing} al texto «Mensaje privado».",
                    ahora, canal)
        _cambiar(conn, c["id"], ahora, listo_desde=iso(ahora + ESPERA_SIN_TEXTOS))
        return False
    return True


def _publica_v2(conn: sqlite3.Connection, graph: Graph, c: sqlite3.Row, ahora: datetime, rng: random.Random,
                canal: Canal) -> tuple[str, str | None]:
    """Plan 2.0 (§4.2): la respuesta pública, antes del DM. Se reclama con `publica_incierta` (commit) antes de
    encargarla. Ok → `publica_enviada`. Comentario que ya no existe → `saltado/no_existe` (sin DM, §4.3.0). Falla dos
    veces → `publica_enviada/publica_fallida` (el DM sale igual). En el aire → `publica_enviada/publica_incierta`
    (nunca se repite, I2). Después espera 5 s antes del DM (D2)."""
    cid = c["id"]
    try:
        texto_id, texto = textos.preparar(conn, "respuesta", c["nombre"], c["post_id"], rng)
    except (textos.SinTextos, textos.SinLanding, textos.NumeroEnPublico) as e:
        _evento(conn, "error", f"{cid}: no se puede preparar la respuesta pública: {e}", ahora, canal)
        _cambiar(conn, cid, ahora, listo_desde=iso(ahora + ESPERA_SIN_TEXTOS))
        return c["estado"], "textos"
    if not _reclamar(conn, c, ahora, motivo=PUBLICA_INCIERTA):  # en el aire (commit)
        return _estado(conn, cid), None
    luego = iso(ahora + ESPERA_ANTES_DEL_DM)
    ultimo: Exception | None = None
    for _intento in range(INTENTOS_PUBLICA):
        inicio = _ahora_mono()
        try:
            r = _responder_comentario(graph, cid, texto, c["nombre"])
        except ParadaCanal as e:
            _accion(conn, "respuesta", c, texto_id, _clase(e), ahora, _ms(inicio))
            if e.sin_enviar:  # seguro que no se escribió nada: vuelve a la cola tal cual
                _cambiar(conn, cid, ahora, motivo=None, intentos=max(c["intentos"], 0),
                         codigo_error=e.codigo, ultimo_error=_detalle(e))
            else:
                _cambiar(conn, cid, ahora, estado=PUBLICA_ENVIADA, intentos=0, listo_desde=luego,
                         codigo_error=e.codigo, ultimo_error=_detalle(e))
            raise
        except GraphError as e:
            _accion(conn, "respuesta", c, texto_id, _clase(e), ahora, _ms(inicio))
            if e.code == 100 and e.subcode == 33 and _no_existe(graph, cid):
                return _caducar(conn, c, ahora, NO_EXISTE, codigo_error=e.codigo, ultimo_error=e.detalle[:500]), None
            if e.token_invalido or e.permisos:  # el bot entero se para; el comentario vuelve a la cola
                _cambiar(conn, cid, ahora, motivo=None, intentos=max(c["intentos"], 0), codigo_error=e.codigo,
                         ultimo_error=e.detalle[:500])
                _parar_por_meta(conn, e, ahora, f"respuesta pública al comentario {cid}", canal)
                return _estado(conn, cid), "modo"
            if e.limite:
                hasta = _parar_por_limite(conn, e, ahora, f"comentario {cid}", canal)
                _cambiar(conn, cid, ahora, motivo=None, intentos=max(c["intentos"], 0), listo_desde=iso(hasta),
                         codigo_error=e.codigo, ultimo_error=e.detalle[:500])
                return _estado(conn, cid), "modo"
            log.warning("Respuesta pública al comentario %s falló: %s", cid, _detalle(e))
            ultimo = e
            continue
        except ErrorRed as e:
            _accion(conn, "respuesta", c, texto_id, _clase(e), ahora, _ms(inicio))
            log.warning("Respuesta pública al comentario %s falló: %s", cid, _detalle(e))
            if e.quiza_enviado:  # pudo publicarse: nunca se repite; se pasa al DM
                _cambiar(conn, cid, ahora, estado=PUBLICA_ENVIADA, intentos=0, listo_desde=luego,
                         codigo_error=_codigo(e), ultimo_error=_detalle(e))
                return PUBLICA_ENVIADA, "ritmo"
            ultimo = e
            if getattr(e, "sin_caja", False):
                break  # el agente ya hizo su reintento y la @mención (contracts/agente-vps.md): no se repite
            continue
        except Exception as e:  # cualquier otra cosa: no se sabe si salió → como en el aire
            _accion(conn, "respuesta", c, texto_id, _clase(e), ahora, _ms(inicio))
            log.exception("Respuesta pública al comentario %s: fallo inesperado", cid)
            _cambiar(conn, cid, ahora, estado=PUBLICA_ENVIADA, intentos=0, listo_desde=luego,
                     codigo_error=_codigo(e), ultimo_error=_detalle(e))
            return PUBLICA_ENVIADA, "ritmo"
        duracion = _ms(inicio)
        if r.get("existe") is False:
            _accion(conn, "respuesta", c, texto_id, NO_EXISTE, ahora, duracion)
            log.info("Comentario %s: ya no existe; sin respuesta pública ni DM", cid)
            return _caducar(conn, c, ahora, NO_EXISTE), None
        with db.junto(conn, inmediata=True):
            _cambiar(conn, cid, ahora, estado=PUBLICA_ENVIADA, motivo=None, intentos=0, listo_desde=luego,
                     publica_en=iso(ahora), publica_texto_id=texto_id, codigo_error=None, ultimo_error=None)
            _accion(conn, "respuesta", c, texto_id, "ok", ahora, duracion)
            _usado(conn, texto_id)
        log.info("Comentario %s: respuesta pública hecha (%s); el DM en 5 s", cid, r.get("via") or "respuesta")
        return PUBLICA_ENVIADA, "ritmo"
    _cambiar(conn, cid, ahora, estado=PUBLICA_ENVIADA, motivo=PUBLICA_FALLIDA, intentos=0, listo_desde=luego,
             codigo_error=_codigo(ultimo), ultimo_error=_detalle(ultimo))
    _evento(conn, "error", f"{cid}: la respuesta pública no salió ({_detalle(ultimo)}); el DM sale igual", ahora, canal)
    return PUBLICA_ENVIADA, "ritmo"


def _responder_comentario(graph: Graph, cid: str, texto: str, nombre: str | None) -> dict:
    """La Página (`Graph`) no sabe de @menciones; el perfil (`PerfilRemoto`) recibe el nombre (D7)."""
    r = graph.responder_comentario(cid, texto, nombre=nombre or "")
    return r if isinstance(r, dict) else {}


def _no_existe(graph: Graph, cid: str) -> bool:
    """Página, 100/33: ¿el comentario ya no existe? Sin saberlo, se trata como un fallo de la pública."""
    try:
        return graph.comentario_existe(cid) is False
    except Exception as e:  # noqa: BLE001
        log.warning("No se pudo comprobar si el comentario %s existe: %s", cid, _detalle(e))
        return False


def _dm_v2(conn: sqlite3.Connection, graph: Graph, c: sqlite3.Row, ahora: datetime, rng: random.Random, cfg: dict,
           canal: Canal) -> tuple[str, str | None]:
    """Plan 2.0 (§4.3, C1): el DM, 5 s después de la pública. Se reclama con `dm_incierto` (commit) antes de
    encargarlo. En el aire (`ya_empezado`, tiempo agotado, el proceso cayó) → `completado` con `dm_en`: nunca se
    repite. Falla claro → 1 reintento a los 5 min → `fallido/dm_fallido`. No acepta mensajes → `completado`."""
    cid = c["id"]
    if c["motivo"] == DM_INCIERTO:
        return _dm_completado(conn, c, c["dm_texto_id"], ahora, 0, DM_INCIERTO, canal), None
    if reglas.ya_atendido(conn, c["user_id"], c["post_id"], sin=cid):
        _cambiar(conn, cid, ahora, estado="completado", motivo="ya_atendido", listo_desde=None)
        return "completado", None
    if _antes_de_su_turno(conn, ahora, canal):
        return c["estado"], "ritmo"
    try:
        texto_id, texto = textos.preparar(conn, "dm", c["nombre"], c["post_id"], rng)
    except (textos.SinTextos, textos.SinLanding) as e:
        _evento(conn, "error", f"No se puede preparar el mensaje privado: {e}", ahora, canal)
        _cambiar(conn, cid, ahora, listo_desde=iso(ahora + ESPERA_SIN_TEXTOS))
        return c["estado"], "textos"
    # Antes de encargarlo: el paso reclamado, el intento contado y el DM «en el aire» (commit). Si el proceso muere
    # ahora, la próxima vez cuenta como enviado (nunca un segundo DM, I1).
    if not _reclamar(conn, c, ahora, motivo=DM_INCIERTO, dm_texto_id=texto_id):
        return _estado(conn, cid), None
    inicio = _ahora_mono()
    try:
        respuesta = graph.enviar_dm_comentario(cid, texto)
    except Exception as e:  # cualquier fallo se clasifica y se anota
        estado = _error_dm_v2(conn, graph, cid, e, texto_id, ahora, _ms(inicio), canal)
        if isinstance(e, ParadaCanal):
            raise
        return estado, None
    return _dm_completado(conn, _fila(conn, cid), texto_id, ahora, _ms(inicio), None, canal, respuesta), None


def _dm_completado(conn: sqlite3.Connection, c: sqlite3.Row, texto_id: int | None, ahora: datetime, duracion: int,
                   motivo: str | None, canal: Canal, respuesta: dict | None = None) -> str:
    """El DM salió (o pudo salir y nunca se repite): `completado` con `dm_en`, acción y contacto."""
    cid = c["id"]
    respuesta = respuesta or {}
    psid = respuesta.get("recipient_id")
    psid = psid if isinstance(psid, str) and psid.strip() else None
    extra = {"user_id": psid} if not c["user_id"] and psid else {}
    alias = c["user_id"] if canal is not PAGINA and (c["user_id"] or "").startswith("perfil:u:") else None
    if alias and psid and re.fullmatch(r"perfil:\d{1,20}", psid):
        extra = {"user_id": psid}
    try:
        with db.junto(conn, inmediata=True):
            if alias and extra:
                conn.execute("UPDATE comentarios SET user_id = ? WHERE user_id = ? AND plataforma = ? AND id != ? "
                             "AND estado IN ('pendiente', 'reintentar', 'publica_enviada')",
                             (psid, alias, canal.plataforma, cid))
            _cambiar(conn, cid, ahora, estado="completado", dm_en=c["dm_en"] or iso(ahora),
                     dm_texto_id=texto_id or c["dm_texto_id"], intentos=0, listo_desde=None, motivo=motivo,
                     codigo_error=None if motivo is None else c["codigo_error"],
                     ultimo_error=None if motivo is None else c["ultimo_error"], **extra)
            if duracion or motivo is None:
                _accion(conn, "dm", c, texto_id, "ok" if motivo is None else motivo, ahora, duracion)
            if motivo is None:
                _usado(conn, texto_id)
            _contacto(conn, psid or c["user_id"], c, ahora)
    except sqlite3.IntegrityError:
        # Otro comentario de la misma persona en la misma publicación ya tenía el DM (sin from.id no se pudo saber
        # antes). El DM salió: se apunta como atendido.
        with db.junto(conn):
            _cambiar(conn, cid, ahora, estado="completado", motivo="ya_atendido", dm_texto_id=texto_id,
                     listo_desde=None)
            _accion(conn, "dm", c, texto_id, "ok", ahora, duracion)
        log.error("Comentario %s: DM enviado pero la persona ya tenía otro en esa publicación", cid)
        return "completado"
    log.info("Comentario %s: DM %s", cid, "enviado" if motivo is None else f"dado por enviado ({motivo})")
    return "completado"


def _error_dm_v2(conn: sqlite3.Connection, graph: Graph, cid: str, e: Exception, texto_id: int, ahora: datetime,
                 duracion: int, canal: Canal) -> str:
    c = _fila(conn, cid)
    log.warning("DM al comentario %s falló: %s", cid, _detalle(e))
    comun = {"codigo_error": _codigo(e), "ultimo_error": _detalle(e)}
    if isinstance(e, ParadaCanal):
        _accion(conn, "dm", c, texto_id, _clase(e), ahora, duracion)
        if e.sin_enviar:  # seguro que no se escribió: vuelve a esperar su DM, sin gastar el intento
            _cambiar(conn, cid, ahora, motivo=None, intentos=max(c["intentos"] - 1, 0), dm_texto_id=None, **comun)
            return _estado(conn, cid)
        return _dm_completado(conn, _fila(conn, cid), texto_id, ahora, 0, DM_INCIERTO, canal)
    if isinstance(e, GraphError) and e.codigo == CODIGO_CERRADO_TRAS_PULSAR:
        _accion(conn, "dm", c, texto_id, _clase(e), ahora, duracion)
        return _dm_completado(conn, _fila(conn, cid), texto_id, ahora, 0, NO_ACEPTA_DM, canal)
    if isinstance(e, GraphError) and (e.no_respondible or e.destinatario_restringido) \
            and e.codigo != "perfil/chat_sin_confirmar":
        _accion(conn, "dm", c, texto_id, _clase(e), ahora, duracion)
        _cambiar(conn, cid, ahora, estado="completado", motivo=NO_ACEPTA_DM, listo_desde=None, dm_texto_id=None,
                 **comun)
        return "completado"
    if isinstance(e, GraphError) and e.code == 100 and e.subcode == 33:
        _accion(conn, "dm", c, texto_id, _clase(e), ahora, duracion)
        _cambiar(conn, cid, ahora, dm_texto_id=None)
        return _cien_treinta_y_tres(conn, graph, cid, e, ahora, "dm", None, "mensaje privado", canal)
    if isinstance(e, GraphError) and (e.token_invalido or e.permisos):
        _accion(conn, "dm", c, texto_id, _clase(e), ahora, duracion)
        _cambiar(conn, cid, ahora, dm_texto_id=None)
        return _por_permisos(conn, cid, e, ahora, "dm", None, "mensaje privado", canal)
    if isinstance(e, GraphError) and e.limite:
        _accion(conn, "dm", c, texto_id, _clase(e), ahora, duracion)
        hasta = _parar_por_limite(conn, e, ahora, f"comentario {cid}", canal)
        _cambiar(conn, cid, ahora, estado="reintentar", motivo=None, dm_texto_id=None, listo_desde=iso(hasta),
                 intentos=max(c["intentos"] - 1, 0), **comun)
        return "reintentar"
    no_salio = (isinstance(e, ErrorRed) and not e.quiza_enviado) or (
        isinstance(e, GraphError) and (e.clase == "otro" and 400 <= e.status < 500
                                       or e.codigo == "perfil/chat_sin_confirmar"))
    if not no_salio:
        # Tiempo agotado, `ya_empezado`, 5xx o algo raro: pudo salir. Nunca se repite: cuenta como enviado (C1).
        _accion(conn, "dm", c, texto_id, _clase(e), ahora, duracion)
        if not isinstance(e, (GraphError, ErrorRed)):
            _evento(conn, "error", f"{cid}: {_detalle(e)}", ahora, canal)
        return _dm_completado(conn, _fila(conn, cid), texto_id, ahora, 0, DM_INCIERTO, canal)
    _accion(conn, "dm", c, texto_id, _clase(e), ahora, duracion)
    intentos = c["intentos"] - (1 if no_empezado(e) else 0)
    if intentos >= INTENTOS_DM_V2:
        _cambiar(conn, cid, ahora, estado="fallido", motivo=DM_FALLIDO, listo_desde=None, dm_texto_id=None,
                 intentos=intentos, **comun)
        _atencion(conn, cid, c["nombre"], "no se le pudo mandar el mensaje privado", ahora, canal)
        return "fallido"
    _cambiar(conn, cid, ahora, estado="reintentar", motivo=None, dm_texto_id=None, intentos=intentos,
             listo_desde=iso(ahora + REINTENTO_DM_V2), **comun)
    return "reintentar"


NO_ESTA = "no_esta"  # CONTRATOS §44.5 b: el comentario no está en su publicación (p. ej. de otro reel)


def _comprobar_comentario(conn: sqlite3.Connection, graph: Graph, c: sqlite3.Row, ahora: datetime,
                          canal: Canal) -> str | None:
    """Perfil, antes del DM de un comentario (CONTRATOS §44.5 b): ¿está en su publicación? None = sí, sigue el DM.
    Si no está → `saltado/no_esta` (sin DM ni respuesta pública) y evento `comentario_no_esta`. Si no se pudo saber
    → fallo temporal del DM, con su intento (nunca vale como permiso para mandarlo). Un DM «en el aire» no pasa por
    aquí: ese ya se mira en el chat (`_comprobar_dm`)."""
    cid = c["id"]
    try:
        if graph.comentario_en_publicacion(cid):
            return None
    except Exception as e:  # sin saberlo, se vuelve a mirar más tarde
        log.warning("No se pudo comprobar que el comentario %s está en su publicación: %s", cid, _detalle(e))
        if not _reclamar(conn, c, ahora):
            return _estado(conn, cid)
        estado = _reintento(conn, cid, e, ahora, "dm", c["motivo"])
        if isinstance(e, ParadaCanal):
            raise
        return estado
    log.warning("Comentario %s: no está en su publicación; sin mensaje privado", cid)
    _evento(conn, "comentario_no_esta", f"{cid} ({c['nombre'] or 'sin nombre'}): no está en su publicación al "
                                        "abrirlo; no se le manda el mensaje privado ni se le responde", ahora, canal)
    return _caducar(conn, c, ahora, NO_ESTA)


def _antes_de_su_turno(conn: sqlite3.Connection, ahora: datetime, canal: Canal) -> bool:
    """¿Es pronto para otro DM de la Página? (`cada_dm` > 0 y el último DM intentado, sin los simulados, fue hace
    menos). El perfil lleva su propia pausa en el cerebro (`bot.perfil.ritmo`)."""
    if canal.nombre == "perfil":
        return False
    cada = _leer(conn, "cada_dm", canal)
    if not cada:
        return False
    ultimo = conn.execute("SELECT MAX(hecho_en) FROM acciones WHERE plataforma = ? AND tipo = 'dm' "
                          "AND resultado != 'simulado'", (canal.plataforma,)).fetchone()[0]
    return ultimo is not None and ahora - _fecha(ultimo) < timedelta(seconds=cada)


def _marca_perfil(post_id: str) -> str:
    """La marca del DM del perfil en el chat, la misma que pone `bot.perfil.remoto.marca`."""
    from bot.perfil.remoto import marca

    return marca(post_id.removeprefix(PREFIJO_PERFIL))


def _dm(conn: sqlite3.Connection, graph: Graph, c: sqlite3.Row, texto_id: int, texto: str, ahora: datetime,
        rng: random.Random, cfg: dict, canal: Canal = PAGINA) -> str:
    cid = c["id"]
    previo_incierto = c["motivo"] == DM_INCIERTO
    # Antes de llamar: se reclama el paso (UPDATE condicional), el intento queda apuntado y el DM «en el aire».
    if not _reclamar(conn, c, ahora, motivo=DM_INCIERTO):
        return _estado(conn, cid)
    if previo_incierto and not canal.reintento_dm_seguro:
        # Perfil: nadie impide un segundo DM al mismo comentario. Nunca se reenvía: se mira en el chat.
        return _comprobar_dm(conn, graph, c, ahora, rng, cfg, canal, texto_id)
    inicio = _ahora_mono()
    try:
        respuesta = graph.enviar_dm_comentario(cid, texto)
    except Exception as e:  # cualquier fallo se clasifica y se anota
        estado = _error_dm(conn, graph, cid, e, texto_id, ahora, rng, cfg, previo_incierto, _ms(inicio), canal)
        if isinstance(e, ParadaCanal):
            raise  # la marca ya quedó como toca; el lote se corta aquí
        return estado
    return _dm_hecho(conn, graph, c, texto_id, respuesta, ahora, _ms(inicio), rng, cfg, canal)


def _comprobar_dm(conn: sqlite3.Connection, graph: Graph, c: sqlite3.Row, ahora: datetime, rng: random.Random,
                  cfg: dict, canal: Canal, texto_id: int | None = None) -> str:
    """Perfil, DM «en el aire» (DISENO-PERFIL.md §3.3): `dm_ya_enviado` mira en el chat si el mensaje está.
    - True → `dm_enviado` y la respuesta pública (I2: el DM está confirmado).
    - False o None (no se sabe) → §41: nunca se repite el DM; respuesta pública `respuesta_error` («escríbeme por
      mensaje directo») → `completado_error`, con `dm_texto_id` puesto (la persona cuenta como atendida, I1) y aviso
      de atención. Antes quedaba `fallido/dm_incierto` sin nada público.
    - Si la comprobación falla, se reintenta la comprobación (la marca se queda); nunca el envío."""
    cid = c["id"]
    inicio = _ahora_mono()
    try:
        ya = graph.dm_ya_enviado(cid)
    except Exception as e:  # sin saberlo, se vuelve a mirar más tarde
        log.warning("No se pudo comprobar si el DM al comentario %s llegó: %s", cid, _detalle(e))
        estado = _reintento(conn, cid, e, ahora, "dm", DM_INCIERTO)
        if isinstance(e, ParadaCanal):
            raise
        return estado
    if ya is True:
        log.info("Comentario %s: el DM en el aire sí está en el chat", cid)
        return _dm_hecho(conn, graph, c, None, {}, ahora, _ms(inicio), rng, cfg, canal)
    que = "no está en el chat" if ya is False else "no se pudo saber si está en el chat"
    # Una sola escritura: la marca de «se le escribió» (`dm_texto_id`) entra a la vez que sale `dm_incierto`.
    _cambiar(conn, cid, ahora, estado="reintentar", motivo=PENDIENTE_ERROR, intentos=0, listo_desde=None,
             dm_texto_id=c["dm_texto_id"] or texto_id or _texto_dm_cualquiera(conn),
             codigo_error=CODIGO_DM_SIN_CONFIRMAR, ultimo_error=f"DM sin confirmar: {que}")
    _evento(conn, "error", f"{cid}: no se pudo confirmar el DM ({que}): no se repite; respuesta de error en su "
                           "comentario", ahora, canal)
    _atencion(conn, cid, c["nombre"], f"no se sabe si le llegó el mensaje privado ({que}); se le responde en su "
              "comentario", ahora, canal)
    return _responder(conn, graph, cid, ahora, rng, cfg, clase="error", canal=canal)


def _texto_dm_cualquiera(conn: sqlite3.Connection) -> int:
    """Un id de texto de DM para `dm_texto_id` cuando no se sabe cuál salió (§41: solo marca «se le escribió»).
    Si no hay ninguno, 0 (vale igual para `reglas.ya_atendido`: lo que cuenta es que no sea NULL)."""
    fila = conn.execute("SELECT id FROM textos WHERE tipo = 'dm' ORDER BY id LIMIT 1").fetchone()
    return fila[0] if fila else 0


def _dm_hecho(conn: sqlite3.Connection, graph: Graph, c: sqlite3.Row, texto_id: int | None, respuesta: dict,
              ahora: datetime, duracion: int, rng: random.Random, cfg: dict, canal: Canal) -> str:
    """El DM está confirmado: `dm_enviado` (commit) y después la respuesta pública."""
    cid = c["id"]
    # Justo después del DM: dm_enviado y commit (si el proceso muere ahora, solo falta la pública). Si esta
    # escritura falla, la marca dm_incierto sigue en la base: nunca se manda otro DM a ciegas.
    psid = respuesta.get("recipient_id")
    psid = psid if isinstance(psid, str) and psid.strip() else None
    # Sin from.id (puede pasar: Meta no siempre lo manda), la regla «un DM por persona y publicación» no puede saber
    # quién es antes del DM. Tras el DM se guarda el PSID que devuelve Meta como user_id del comentario: así cuenta
    # para `ya_atendido` cuando exista. Lo demás se decide con los resultados de la fase 0.
    extra = {"user_id": psid} if not c["user_id"] and psid else {}
    # Perfil: si el comentario solo traía el alias y el agente devuelve el número, la persona pasa a su número (y sus
    # otros comentarios en cola también): así «un DM por persona y publicación» la reconoce (revisión final, D1).
    alias = c["user_id"] if canal is not PAGINA and (c["user_id"] or "").startswith("perfil:u:") else None
    if alias and psid and re.fullmatch(r"perfil:\d{1,20}", psid):
        extra = {"user_id": psid}
    try:
        with db.junto(conn, inmediata=True):
            if alias and extra:
                conn.execute("UPDATE comentarios SET user_id = ? WHERE user_id = ? AND plataforma = ? AND id != ? "
                             "AND estado IN ('pendiente', 'reintentar')", (psid, alias, canal.plataforma, cid))
            _cambiar(conn, cid, ahora, estado="dm_enviado", dm_en=iso(ahora), dm_texto_id=texto_id, intentos=0,
                     listo_desde=None, motivo=None, codigo_error=None, ultimo_error=None, **extra)
            _accion(conn, "dm", c, texto_id, "ok", ahora, duracion)
            _usado(conn, texto_id)
            _contacto(conn, psid or c["user_id"], c, ahora)
    except sqlite3.IntegrityError:
        # Otro comentario de la misma persona en la misma publicación ya tenía el DM (sin from.id no se pudo saber
        # antes). El DM salió: se apunta y no se publica nada más.
        with db.junto(conn):
            _cambiar(conn, cid, ahora, estado="saltado", motivo="ya_atendido", dm_en=iso(ahora), dm_texto_id=texto_id,
                     listo_desde=None)
            _accion(conn, "dm", c, texto_id, "ok", ahora, duracion)
        log.error("Comentario %s: DM enviado pero la persona ya tenía otro en esa publicación", cid)
        return "saltado"
    log.info("DM enviado al comentario %s", cid)
    return _publica(conn, graph, cid, ahora, rng, cfg, canal)


def _contacto(conn: sqlite3.Connection, user_id: str | None, c: sqlite3.Row, ahora: datetime) -> None:
    """La persona que recibió el DM (con su PSID si Meta lo devolvió: así un lead por Messenger sabe de qué
    publicación vino)."""
    if not user_id:
        return
    conn.execute(
        "INSERT INTO contactos (user_id, usuario, nombre, contactado, resultado, contactado_en, origen, post_origen, "
        "etapa, plataforma) VALUES (?, ?, ?, 1, 'dm', ?, 'comentario', ?, 'B', ?) "
        "ON CONFLICT(user_id) DO UPDATE SET contactado = 1, resultado = 'dm', contactado_en = excluded.contactado_en, "
        "usuario = CASE WHEN contactos.usuario = '' THEN excluded.usuario ELSE contactos.usuario END, "
        "nombre = COALESCE(contactos.nombre, excluded.nombre), "
        "post_origen = COALESCE(contactos.post_origen, excluded.post_origen), "
        "etapa = CASE WHEN contactos.etapa = 'A' THEN 'B' ELSE contactos.etapa END",
        (user_id, c["nombre"] or "", textos.nombre_de_pila(c["nombre"]) or None, iso(ahora), c["post_id"],
         c["plataforma"]))


def _error_dm(conn: sqlite3.Connection, graph: Graph, cid: str, e: Exception, texto_id: int, ahora: datetime,
              rng: random.Random, cfg: dict, previo_incierto: bool, duracion: int, canal: Canal) -> str:
    c = _fila(conn, cid)
    _accion(conn, "dm", c, texto_id, _clase(e), ahora, duracion)
    log.warning("DM al comentario %s falló: %s", cid, _detalle(e))
    claro = None if not previo_incierto else DM_INCIERTO  # Meta contestó algo claro: este intento no salió
    if isinstance(e, GraphError) and (e.no_respondible or e.destinatario_restringido):
        if previo_incierto:
            # Un intento anterior quedó en el aire y quizá llegó (10900 = «ya se respondió»; 551/10903… = la persona
            # ya no acepta mensajes, quizá porque bloqueó DESPUÉS). No se publica nada (ni «revisa tus mensajes» ni
            # «no pudimos escribirte») y la marca dm_incierto se queda: esa persona cuenta como ya atendida en esta
            # publicación y nunca recibe un segundo DM.
            _cambiar(conn, cid, ahora, estado="fallido", motivo=DM_INCIERTO, codigo_error=e.codigo,
                     ultimo_error=e.detalle[:500], listo_desde=None)
            _evento(conn, "error", f"{cid}: no se sabe si el DM llegó (un intento anterior quedó sin respuesta y "
                                   f"ahora Meta dice {e.codigo}): no se publica nada", ahora, canal)
            _atencion(conn, cid, c["nombre"], "no se sabe si le llegó el mensaje privado", ahora, canal)
            return "fallido"
        # §29: si el aviso salió después de pulsar Intro, ya se le escribió: `dm_texto_id` lo deja apuntado y
        # `ya_atendido` la cuenta como atendida en esta publicación (nunca un segundo DM).
        escrito = {"dm_texto_id": texto_id} if e.codigo == CODIGO_CERRADO_TRAS_PULSAR else {}
        _cambiar(conn, cid, ahora, estado="reintentar", motivo=PENDIENTE_ALT, intentos=0, listo_desde=None,
                 codigo_error=e.codigo, ultimo_error=e.detalle[:500], **escrito)
        return _alternativa(conn, graph, cid, ahora, rng, cfg, canal)
    if isinstance(e, GraphError) and e.code == 100 and e.subcode == 33:
        return _cien_treinta_y_tres(conn, graph, cid, e, ahora, "dm", claro, "mensaje privado", canal)
    if isinstance(e, GraphError) and (e.token_invalido or e.permisos):
        return _por_permisos(conn, cid, e, ahora, "dm", claro, "mensaje privado", canal)
    if isinstance(e, GraphError) and e.limite:
        return _esperar_limite(conn, cid, e, ahora, "dm", claro, canal)
    if isinstance(e, GraphError) and e.clase == "otro" and 400 <= e.status < 500:
        # Meta lo rechazó con claridad (4xx que no encaja en ninguna clase): no salió. Final, sin pública y sin
        # marca de «en el aire» (no bloquea para siempre a esa persona).
        _evento(conn, "error", f"{cid}: Meta rechazó el mensaje privado: {e.detalle}", ahora, canal)
        if canal.sigue_solo and not claro:
            # §12, punto 4: en vez de quedarse sin respuesta, respuesta pública `respuesta_error`.
            _cambiar(conn, cid, ahora, estado="reintentar", motivo=PENDIENTE_ERROR, intentos=0, listo_desde=None,
                     codigo_error=e.codigo, ultimo_error=e.detalle[:500])
            return _responder(conn, graph, cid, ahora, rng, cfg, clase="error", canal=canal)
        _cambiar(conn, cid, ahora, estado="fallido", motivo=claro or "dm_rechazado", codigo_error=e.codigo,
                 ultimo_error=e.detalle[:500], listo_desde=None)
        if claro:
            _atencion(conn, cid, c["nombre"], "no se sabe si le llegó el mensaje privado", ahora, canal)
        return "fallido"
    if isinstance(e, ErrorRed) and not e.quiza_enviado:
        return _reintento(conn, cid, e, ahora, "dm", claro)
    if not isinstance(e, (GraphError, ErrorRed)):
        _evento(conn, "error", f"{cid}: {_detalle(e)}", ahora, canal)
    if not canal.reintento_dm_seguro:
        # §41 (perfil): quizá se le escribió. Queda apuntado qué texto (cuenta como atendida aunque luego vaya por la
        # respuesta de error); la próxima vez se mira en el chat, nunca se reenvía.
        _cambiar(conn, cid, ahora, dm_texto_id=texto_id)
    # Timeout, 5xx, 3xx, 200 sin message_id u otro fallo: no se sabe si salió → sigue «en el aire».
    return _reintento(conn, cid, e, ahora, "dm", DM_INCIERTO)


def _me_gusta(conn: sqlite3.Connection, graph: Graph, cid: str, ahora: datetime, cfg: dict) -> None:
    if not cfg["me_gusta"]:
        return
    c = _fila(conn, cid)
    inicio = _ahora_mono()
    try:
        graph.me_gusta(cid)
        _accion(conn, "me_gusta", c, None, "ok", ahora, _ms(inicio))
    except Exception as e:  # un «me gusta» nunca tumba nada
        log.warning("«Me gusta» al comentario %s falló: %s", cid, _detalle(e))
        try:
            _accion(conn, "me_gusta", c, None, _clase(e), ahora, _ms(inicio))
        except sqlite3.Error:
            log.exception("No se pudo apuntar el «me gusta» fallido")
        if isinstance(e, ParadaCanal):
            raise  # salvo una parada del canal: corta el lote (la respuesta ya quedó guardada)


def _publica(conn: sqlite3.Connection, graph: Graph, cid: str, ahora: datetime, rng: random.Random,
             cfg: dict, canal: Canal = PAGINA) -> str:
    """Respuesta pública `respuesta` de un comentario en `dm_enviado`. Nunca vuelve a mandar el DM."""
    return _responder(conn, graph, cid, ahora, rng, cfg, alt=False, canal=canal)


def _alternativa(conn: sqlite3.Connection, graph: Graph, cid: str, ahora: datetime, rng: random.Random,
                 cfg: dict, canal: Canal = PAGINA) -> str:
    """El DM no se pudo entregar: respuesta pública `respuesta_alt` (nunca «revisa tus mensajes»)."""
    return _responder(conn, graph, cid, ahora, rng, cfg, alt=True, canal=canal)


# clase → (tipo de texto y acción, fase de reintento, marca base, marca «en el aire», estado al publicarse)
_RESPUESTAS = {
    "publica": ("respuesta", "publica", None, PUBLICA_INCIERTA, "completado"),
    "alt": ("respuesta_alt", "alt", PENDIENTE_ALT, ALT_INCIERTA, "completado_alt"),
    "desborde": ("respuesta_desborde", "desborde", PENDIENTE_DESBORDE, DESBORDE_INCIERTA, "completado_desborde"),
    "error": ("respuesta_error", "error", PENDIENTE_ERROR, ERROR_INCIERTA, "completado_error"),
}
SIN_DM = ("alt", "desborde", "error")  # respuestas públicas de quien no recibió el DM
CONSERVAN_ERROR = ("alt", "error")  # al publicarse, codigo_error / ultimo_error dicen por qué no salió el DM


def _responder(conn: sqlite3.Connection, graph: Graph, cid: str, ahora: datetime, rng: random.Random, cfg: dict,
               alt: bool = False, clase: str | None = None, por: str | None = None, canal: Canal = PAGINA) -> str:
    """Publica la respuesta en el comentario. Antes de llamar se reclama el paso y se marca «en el aire» (commit);
    si un intento anterior quedó así (timeout, 5xx o el proceso murió), primero se mira en Meta si la Página ya
    respondió: si sí, se da por hecha y no se publica otra vez. Cualquier fallo después de la llamada deja la marca
    puesta (nunca se borra a ciegas). `clase`: publica | alt | desborde | error (`por`: por qué hubo desborde)."""
    clase = clase or ("alt" if alt else "publica")
    tipo, fase, base_motivo, incierta, hecho = _RESPUESTAS[clase]
    sin_dm = clase in SIN_DM  # aún en la cola, sin DM entregado
    c = _fila(conn, cid)
    # La fila se relee aquí: solo se reclama si sigue esperando ESTA respuesta. Si otro proceso ya la completó (o la
    # saltó) entretanto, reclamarla con sus valores nuevos «funcionaría» y se publicaría dos veces.
    if sin_dm:
        toca = c is not None and c["estado"] in ("pendiente", "reintentar") and c["motivo"] in (base_motivo, incierta)
    else:
        toca = c is not None and c["estado"] == "dm_enviado"
    if not toca:
        log.warning("Comentario %s: la respuesta pública ya no toca (estado %s); no se toca", cid,
                    c["estado"] if c else "desconocido")
        return _estado(conn, cid)
    if not _reclamar(conn, c, ahora):
        return _estado(conn, cid)
    c = _fila(conn, cid)
    if c["motivo"] == incierta:
        inicio = _ahora_mono()
        try:
            ya = graph.pagina_ya_respondio(cid)
        except Exception as e:  # sin saberlo no se publica: se reintenta después
            log.warning("No se pudo comprobar si ya se respondió al comentario %s: %s", cid, _detalle(e))
            estado = _reintento(conn, cid, e, ahora, fase, incierta)
            if isinstance(e, ParadaCanal):
                raise
            return estado
        if ya is None:  # «no se sabe»: sin saberlo no se publica otra vez (I2); se vuelve a mirar después
            log.warning("No se sabe si ya se respondió al comentario %s: se mira otra vez más tarde", cid)
            return _reintento(conn, cid, ErrorRed("no se pudo saber si la respuesta ya estaba publicada",
                                                  quiza_enviado=False), ahora, fase, incierta)
        if ya is True:
            with db.junto(conn, inmediata=True):
                cambios = {"estado": hecho, "publica_en": iso(ahora), "listo_desde": None,
                           "motivo": _motivo_hecho(clase, por)}
                if clase not in CONSERVAN_ERROR:
                    cambios.update(codigo_error=None, ultimo_error=None)
                _cambiar(conn, cid, ahora, **cambios)
                _accion(conn, tipo, c, None, "ok", ahora, _ms(inicio))
                if _info_tras_publica(clase, canal):
                    _contacto_desborde(conn, c)
            log.info("Comentario %s: la respuesta pública ya estaba publicada", cid)
            _me_gusta(conn, graph, cid, ahora, cfg)
            return hecho
        if canal is not PAGINA:
            # CONTRATOS §28 (auditoría H2/H3): en el perfil, «no está» se lee en la pantalla y puede fallar (respuestas
            # sin desplegar, alias de la cuenta mal sabido). Como mucho UNA respuesta pública en el aire por comentario:
            # nunca se publica otra encima. Queda para una persona («necesitan atención»), con la marca puesta.
            _cambiar(conn, cid, ahora, estado="fallido", motivo=incierta, listo_desde=None)
            _evento(conn, "error", f"{cid}: la respuesta pública quedó sin confirmar y no se ve publicada: no se "
                                   "publica otra (revísala a mano)", ahora, canal)
            log.warning("Comentario %s: respuesta pública sin confirmar y no se ve: no se repite", cid)
            return "fallido"
    try:
        texto_id, texto = textos.preparar(conn, tipo, c["nombre"], c["post_id"], rng)
    except (textos.SinTextos, textos.SinLanding, textos.NumeroEnPublico) as e:
        _evento(conn, "error", f"{cid}: no se puede preparar la respuesta pública ({tipo}): {e}", ahora, canal)
        return _reintento(conn, cid, e, ahora, fase, base_motivo)
    if not _reclamar(conn, c, ahora, sumar=False, motivo=incierta):  # en el aire (commit)
        return _estado(conn, cid)
    inicio = _ahora_mono()
    try:
        graph.responder_comentario(cid, texto)
    except Exception as e:  # cualquier fallo se clasifica y se anota
        _accion(conn, tipo, c, texto_id, _clase(e), ahora, _ms(inicio))
        log.warning("Respuesta pública (%s) al comentario %s falló: %s", tipo, cid, _detalle(e))
        estado = _error_respuesta(conn, graph, cid, e, ahora, clase, canal)
        if isinstance(e, ParadaCanal):
            raise  # la marca ya quedó como toca; el lote se corta aquí
        return estado
    duracion = _ms(inicio)
    with db.junto(conn, inmediata=True):
        cambios = {"estado": hecho, "publica_en": iso(ahora), "publica_texto_id": texto_id, "listo_desde": None,
                   "motivo": _motivo_hecho(clase, por)}
        if clase not in CONSERVAN_ERROR:  # en alt / error dicen por qué no llegó el DM
            cambios.update(codigo_error=None, ultimo_error=None)
        _cambiar(conn, cid, ahora, **cambios)
        _accion(conn, tipo, c, texto_id, "ok", ahora, duracion)
        _usado(conn, texto_id)
        if _info_tras_publica(clase, canal):
            _contacto_desborde(conn, c)
    log.info("Comentario %s: %s", cid, hecho)
    _me_gusta(conn, graph, cid, ahora, cfg)
    return hecho


def _info_tras_publica(clase: str, canal: Canal) -> bool:
    """¿Quien recibe esta respuesta pública queda esperando la información por Messenger (`resultado = 'desborde'`)?
    El desborde, en los dos canales; en la Página (§12, punto 6), también la alternativa y la de error."""
    return clase == "desborde" or (canal.sigue_solo and clase in SIN_DM)


def _error_respuesta(conn: sqlite3.Connection, graph: Graph, cid: str, e: Exception, ahora: datetime, clase: str,
                    canal: Canal) -> str:
    """Clasifica el fallo de una respuesta pública y deja la fila como toca. Un fallo que pudo publicarla deja la
    marca «en el aire» puesta (nunca se borra a ciegas)."""
    tipo, fase, base_motivo, incierta, _hecho = _RESPUESTAS[clase]
    sin_dm = clase in SIN_DM
    if isinstance(e, GraphError) and (e.no_respondible or e.destinatario_restringido):
        if sin_dm:
            _cambiar(conn, cid, ahora, estado="fallido", listo_desde=None, motivo=base_motivo,
                     ultimo_error=e.detalle[:500], codigo_error=e.codigo)
            return "fallido"
        _cambiar(conn, cid, ahora, estado="completado", listo_desde=None, codigo_error=e.codigo,
                 ultimo_error=e.detalle[:500], motivo="respuesta pública no publicada (Meta no la admite)")
        return "completado"
    if isinstance(e, GraphError) and e.code == 100 and e.subcode == 33:
        return _cien_treinta_y_tres(conn, graph, cid, e, ahora, fase, base_motivo, f"respuesta pública ({tipo})",
                                    canal)
    if isinstance(e, GraphError) and (e.token_invalido or e.permisos):
        return _por_permisos(conn, cid, e, ahora, fase, base_motivo, f"respuesta pública ({tipo})", canal)
    if isinstance(e, GraphError) and e.limite:
        return _esperar_limite(conn, cid, e, ahora, fase, base_motivo, canal)
    if isinstance(e, ErrorRed) and not e.quiza_enviado:
        return _reintento(conn, cid, e, ahora, fase, base_motivo)
    if isinstance(e, GraphError) and e.clase == "otro" and 400 <= e.status < 500:
        return _reintento(conn, cid, e, ahora, fase, base_motivo)  # Meta la rechazó: no se publicó
    if not isinstance(e, (GraphError, ErrorRed)):
        _evento(conn, "error", f"{cid}: {_detalle(e)}", ahora, canal)
    return _reintento(conn, cid, e, ahora, fase, incierta)  # timeout / 5xx / 3xx: quizá sí se publicó


def _motivo_hecho(clase: str, por: str | None) -> str | None:
    """`motivo` que queda al publicarse: en el desborde, por qué (si se sabe); en las demás, nada."""
    if clase != "desborde":
        return None
    return f"desborde: {POR_QUE_DESBORDE[por]}" if por in POR_QUE_DESBORDE else "desborde"


def _simular(conn: sqlite3.Connection, c: sqlite3.Row, ahora: datetime, rng: random.Random,
             desborde: bool = False) -> str:
    """Modo de prueba: se apunta lo que habría hecho, sin llamar a Graph."""
    partes = []
    ids = {}
    pasos = ((("respuesta_desborde", "respuesta pública de desborde"),) if desborde
             else (("dm", "DM"), ("respuesta", "respuesta pública")))
    for tipo, que in pasos:
        try:
            ids[tipo], texto = textos.preparar(conn, tipo, c["nombre"], c["post_id"], rng)
            partes.append(f"{que}: «{texto}»")
        except (textos.SinTextos, textos.SinLanding, textos.NumeroEnPublico) as e:
            partes.append(f"{que}: no se podría ({e})")
    with db.junto(conn, inmediata=True):
        _cambiar(conn, c["id"], ahora, estado="simulado", listo_desde=None,
                 motivo=("modo de prueba, habría enviado → " + " · ".join(partes))[:1000])
        for tipo, texto_id in ids.items():
            _accion(conn, tipo, c, texto_id, "simulado", ahora, 0)
    return "simulado"


# ---------------------------------------------------------------- la cola


def procesar_lote(conn: sqlite3.Connection, graph: Graph, ahora: datetime, rng: random.Random,
                  maximo: int = 10, reloj=None, solo_desborde: bool = False, canal: Canal = PAGINA) -> int:
    """Toma de la cola por orden de llegada (primero las públicas que faltan), como mucho `maximo`. Devuelve
    cuántos comentarios atendió (con algún cambio). Para en cuanto el bot deja de estar activo, se acaba el cupo
    del día o salta el cortacircuitos. `reloj`: función que da la hora; si se pasa, la hora se recalcula para cada
    comentario (el proceso «trabajar» la pasa; los tests usan una hora fija). `solo_desborde`: el bot no puede mandar
    DMs (límite de Meta o cortacircuitos) y solo se atienden los comentarios que pueden ir por el desborde.
    `canal`: solo se toman comentarios de su `plataforma`. Una `ParadaCanal` corta el lote y sale."""
    if solo_desborde:  # Plan 2.0: sin desborde (P6); se deja de llamar con esto en la fase 2
        return 0
    if conn.execute("SELECT 1 FROM comentarios WHERE plataforma = ? AND estado = ? AND listo_desde > ? LIMIT 1",
                    (canal.plataforma, PUBLICA_ENVIADA, iso(ahora))).fetchone():
        return 0  # D2: alguien espera sus 5 s para el DM; la pública del siguiente, después
    filtro, args = f"estado IN ({','.join('?' * len(EN_COLA))})", EN_COLA
    cola = [f[0] for f in conn.execute(
        f"SELECT id FROM comentarios WHERE plataforma = ? AND {filtro} AND (listo_desde IS NULL OR listo_desde <= ?) "
        "ORDER BY CASE estado WHEN 'publica_enviada' THEN 0 ELSE 1 END, recibido_en, id LIMIT ?",
        (canal.plataforma, *args, iso(ahora), maximo)).fetchall()]
    atendidos = 0
    for cid in cola:
        momento = reloj() if reloj else ahora
        if solo_desborde:
            if desborde_por_modo(conn, momento, canal) is None:
                break
        elif not puede_trabajar(conn, canal) or circuito_abierto(conn, momento, canal):
            break
        try:
            _, parar = _procesar(conn, graph, cid, momento, rng, canal)
        except ParadaCanal:
            # El canal tiene que pararse ya (checkpoint, captcha…): la marca ya quedó; ni un comentario más.
            log.warning("Parada del canal %s con el comentario %s: se corta el lote", canal.nombre, cid)
            if conn.in_transaction:
                conn.rollback()
            raise
        except Exception as e:
            log.exception("Fallo inesperado con el comentario %s", cid)
            if conn.in_transaction:
                conn.rollback()
            if not _fallo_inesperado(conn, cid, e, momento, canal):
                break
            atendidos += 1
            continue
        if parar in ("modo", "sin_cupo", "textos", "ritmo"):
            break
        if parar is None:
            atendidos += 1
            if revisar_cortacircuitos(conn, momento, canal):
                break
    return atendidos


def _fallo_inesperado(conn: sqlite3.Connection, cid: str, e: Exception, ahora: datetime, canal: Canal) -> bool:
    """Apunta un fallo inesperado (p. ej. «database is locked» justo después de publicar) y deja el comentario para
    más tarde SIN tocar su marca: si había un DM o una pública «en el aire», la marca sigue y nada se repite a
    ciegas. False si ni siquiera se pudo apuntar (la base no responde: mejor parar el lote)."""
    try:
        _evento(conn, "error", f"{cid}: {_detalle(e)}", ahora, canal)
        c = _fila(conn, cid)
        if c is None or c["estado"] not in EN_COLA:
            return True
        if c["estado"] == "dm_enviado":
            fase = "publica"
        elif c["motivo"] in (PENDIENTE_ALT, ALT_INCIERTA):
            fase = "alt"
        elif c["motivo"] in MARCAS_DESBORDE:
            fase = "desborde"
        elif c["motivo"] in MARCAS_ERROR:
            fase = "error"
        else:
            fase = "dm"
        _cambiar(conn, cid, ahora, intentos=c["intentos"] + 1)
        _reintento(conn, cid, e, ahora, fase, c["motivo"])
        return True
    except Exception:
        log.exception("No se pudo apuntar el fallo del comentario %s", cid)
        if conn.in_transaction:
            conn.rollback()
        return False


def reintentar(conn: sqlite3.Connection, comment_id: str, ahora: datetime) -> bool:
    """«Reintentar» del Registro (panel). Para `fallido` y, en el perfil, `saltado/lote_sospechoso` (§44.5 a,
    `_soltar_lote`). Si ya tenía `dm_en` → `dm_enviado` (solo se rehace la
    respuesta pública: el DM nunca se manda dos veces). Si no → `pendiente`, intentos 0, sin espera. Las marcas
    internas (`dm_incierto`, `pendiente_alt`) se conservan: siguen siendo verdad. Devuelve False si no se puede.
    El canal sale de la fila: en el perfil, un DM que quedó «en el aire» (`dm_incierto` sin `dm_en`) no se reintenta
    (reenviar podría ser un DM doble; el panel dice «No se sabe si llegó: míralo en el chat»)."""
    c = _fila(conn, comment_id)
    if c is not None and c["estado"] == "saltado" and c["motivo"] == LOTE_SOSPECHOSO:
        return _soltar_lote(conn, c, ahora)
    if c is None or c["estado"] != "fallido":
        return False
    canal = de_plataforma(c["plataforma"])
    if not canal.reintento_dm_seguro and not c["dm_en"] and c["motivo"] == DM_INCIERTO:
        return False
    motivo = c["motivo"] if c["motivo"] in MARCAS else None
    try:
        with db.junto(conn, inmediata=True):
            hecho = conn.execute(
                "UPDATE comentarios SET estado = ?, intentos = 0, listo_desde = NULL, motivo = ?, actualizado_en = ? "
                "WHERE id = ? AND estado = 'fallido'",
                ("dm_enviado" if c["dm_en"] else "pendiente",
                 (motivo if motivo == PUBLICA_INCIERTA else None) if c["dm_en"] else motivo, iso(ahora),
                 comment_id)).rowcount
            if hecho:
                _evento(conn, "reintentar", f"{comment_id}: reintento pedido desde el panel", ahora, canal)
    except sqlite3.IntegrityError:
        return False  # la persona ya tiene otro DM entregado en esa publicación
    return bool(hecho)


LOTE_SOSPECHOSO = "lote_sospechoso"  # lo pone el detector del perfil (§44.5 a)


def _soltar_lote(conn: sqlite3.Connection, c: sqlite3.Row, ahora: datetime) -> bool:
    """§44.5 a: el dueño suelta un comentario en cuarentena (`saltado/lote_sospechoso`): vuelve a `pendiente` y el
    bucle lo trata como cualquier otro (las reglas de siempre: ya atendido, propio, caducado…)."""
    try:
        with db.junto(conn, inmediata=True):
            hecho = conn.execute(
                "UPDATE comentarios SET estado = 'pendiente', motivo = NULL, intentos = 0, listo_desde = NULL, "
                "actualizado_en = ? WHERE id = ? AND estado = 'saltado' AND motivo = ?",
                (iso(ahora), c["id"], LOTE_SOSPECHOSO)).rowcount
            if hecho:
                _evento(conn, "reintentar", f"{c['id']}: soltado del lote sospechoso desde el panel", ahora,
                        de_plataforma(c["plataforma"]))
    except sqlite3.IntegrityError:
        return False
    return bool(hecho)


# ---------------------------------------------------------------- mensajes (leads básicos)


def procesar_mensajes(conn: sqlite3.Connection, graph: Graph | None, ahora: datetime, maximo: int = 50,
                      canal: Canal = PAGINA, salidas: int | None = None) -> int:
    """Leads básicos. Corre SIEMPRE (también en pausa, parado, en límite o con el cortacircuitos): un mensaje con
    teléfono → lead + correo + webhook enseguida, y la persona pasa al equipo (`humano`). La confirmación
    (`confirmar_numero`) queda pendiente en `leads.confirmacion` y solo sale con el bot activo y dentro de las 24 h
    del mensaje (`confirmar_pendientes`). Sin teléfono no se hace nada. Idempotente: el mensaje queda revisado
    (`procesado=1`) en la misma escritura que el lead. `graph` puede ser None (faltan los secretos de Meta): los
    leads se registran igual. Devuelve cuántos mensajes revisó más cuántas confirmaciones resolvió. Solo los mensajes,
    leads y contactos del `canal`. Una `ParadaCanal` sale (corta la vuelta).

    `salidas`: cuántos mensajes pueden salir como mucho en esta llamada (confirmaciones e información juntas). El
    perfil pasa 1 o 0 (CONTRATOS §15, punto 5: uno por paso, con la pausa de los DM); None = sin límite (Página).
    Los leads se registran siempre, sin límite."""
    filas = conn.execute("SELECT * FROM mensajes WHERE plataforma = ? AND de = 'persona' AND procesado = 0 "
                         "ORDER BY id LIMIT ?", (canal.plataforma, maximo)).fetchall()
    hechos = 0
    for m in filas:
        try:
            _mensaje(conn, graph, m, ahora, canal)
        except Exception as e:
            if conn.in_transaction:
                conn.rollback()
            if isinstance(e, ParadaCanal):
                raise  # el mensaje sigue sin revisar: se revisa en otra vuelta
            log.exception("Fallo inesperado con el mensaje %s", m["id"])
            if isinstance(e, sqlite3.OperationalError):
                # La base no responde (bloqueada, disco lleno…): no es culpa del mensaje y no cuenta para
                # descartarlo (un mensaje con teléfono descartado sería un lead perdido). Se sigue en otra vuelta.
                break
            _fallo_mensaje(conn, m["id"], e, ahora, canal)
            continue
        hechos += 1
    desde = _ultima_accion(conn)
    hechos += confirmar_pendientes(conn, graph, ahora, canal, salidas)
    if salidas is not None:
        salidas = max(salidas - _salidas_desde(conn, desde, canal), 0)
    return hechos + enviar_info_pendientes(conn, graph, ahora, canal, salidas)


def _ultima_accion(conn: sqlite3.Connection) -> int:
    return conn.execute("SELECT COALESCE(MAX(id), 0) FROM acciones").fetchone()[0]


def _salidas_desde(conn: sqlite3.Connection, desde: int, canal: Canal) -> int:
    """Mensajes por Messenger que se intentaron mandar de verdad (no simulados) después de la acción `desde`."""
    return conn.execute("SELECT COUNT(*) FROM acciones WHERE id > ? AND tipo = 'chat' AND resultado != 'simulado' "
                        "AND plataforma = ?", (desde, canal.plataforma)).fetchone()[0]


def _sin_salidas(conn: sqlite3.Connection, salidas: int | None, desde: int, canal: Canal) -> bool:
    return salidas is not None and _salidas_desde(conn, desde, canal) >= salidas


INTENTOS_MENSAJE = 5


def _fallo_mensaje(conn: sqlite3.Connection, mensaje_id: int, e: Exception, ahora: datetime, canal: Canal) -> None:
    """Cuenta el fallo (evento `mensaje_reintento`). Al 5.º, el mensaje se da por revisado con un evento de error,
    para que un mensaje raro no se quede atascado para siempre. Si ni esto se puede apuntar, se reintenta igual."""
    try:
        _evento(conn, "mensaje_reintento", f"mensaje {mensaje_id}: {_detalle(e)}", ahora, canal)
        veces = conn.execute("SELECT COUNT(*) FROM eventos WHERE tipo = 'mensaje_reintento' AND detalle LIKE ?",
                             (f"mensaje {mensaje_id}:%",)).fetchone()[0]
        if veces >= INTENTOS_MENSAJE:
            with db.junto(conn):
                conn.execute("UPDATE mensajes SET procesado = 1 WHERE id = ?", (mensaje_id,))
            _evento(conn, "error", f"mensaje {mensaje_id}: descartado tras {veces} intentos: {_detalle(e)}", ahora,
                    canal)
    except sqlite3.Error:
        log.exception("No se pudo apuntar el fallo del mensaje %s", mensaje_id)
        if conn.in_transaction:
            conn.rollback()


# ---------------------------------------------------------------- información por Messenger (modo desborde)

# Quien ya la tiene, la está recibiendo o quizá la recibió: nunca se le vuelve a mandar.
# `info_antigua_enviando`: la información antigua (§38) está saliendo o quedó a medias: nunca otra vez.
SIN_INFO_OTRA_VEZ = ("dm", "info", "info_pendiente", "info_enviando", "info_incierta", "info_simulada",
                     "info_antigua_enviando")


def _sin_acentos(texto: str) -> str:
    return "".join(ch for ch in unicodedata.normalize("NFKD", texto or "") if not unicodedata.combining(ch)).lower()


def escribio_palabra(texto: str, palabras: list[str]) -> bool:
    """¿El mensaje lleva alguna palabra clave (CONTRATOS §12.2)? Entera, sin distinguir mayúsculas ni acentos, con
    cualquier espacio entre las palabras de una frase, y nunca dentro de un correo o una web («academia@…»,
    «www.academia.com»)."""
    limpio = _sin_acentos(texto)
    for palabra in palabras:
        trozos = _sin_acentos(str(palabra)).split()
        if not trozos:
            continue
        patron = r"(?<![\w@.])" + r"\s+".join(map(re.escape, trozos)) + r"(?![\w@]|\.\w)"
        if re.search(patron, limpio):
            return True
    return False


def _pide_info(conn: sqlite3.Connection, k: sqlite3.Row, texto: str, canal: Canal) -> bool:
    """¿Se le manda la información a quien escribió? Si no la tiene ya y no la atiende una persona, y (a) escribió una
    palabra clave o (b) recibió una respuesta pública sin DM con este mismo id (`resultado = 'desborde'`). En la
    Página no depende del interruptor del desborde (§12, punto 6); en el perfil, sí."""
    if k["humano"] or k["resultado"] in SIN_INFO_OTRA_VEZ:
        return False
    if not canal.sigue_solo and not _leer(conn, "desborde", canal):
        return False
    if canal.plataforma == PERFIL.plataforma:
        return True  # §36 (decisión del usuario, 15 dic): en el perfil, cualquier mensaje recibe la información una vez
    return k["resultado"] == "desborde" or escribio_palabra(texto, config.leer(conn, "palabras_clave"))


def _info(conn: sqlite3.Connection, psid: str, estado: str, ahora: datetime, antes: str | None = None) -> bool:
    """Cambia `contactos.resultado` de la información por Messenger (solo si estaba en `antes`). True si cambió."""
    with db.junto(conn):
        sql = "UPDATE contactos SET resultado = ?, contactado_en = ? WHERE user_id = ?"
        args: tuple = (estado, iso(ahora), psid)
        if antes is not None:
            sql += " AND resultado = ?"
            args += (antes,)
        return conn.execute(sql, args).rowcount == 1


def enviar_info_pendientes(conn: sqlite3.Connection, graph: Graph | None, ahora: datetime,
                           canal: Canal = PAGINA, salidas: int | None = None) -> int:
    """Manda la información (texto `dm`) a quien la pidió por Messenger. Como `confirmar_pendientes`: nunca dos veces
    (`info_enviando` con commit antes de llamar), solo dentro de las 24 h del último mensaje de la persona y solo con
    el bot activo y el cortacircuitos cerrado. Devuelve cuántas resolvió."""
    resueltas = 0
    desde = _ultima_accion(conn)
    for k in conn.execute("SELECT * FROM contactos WHERE plataforma = ? AND resultado = 'info_pendiente' "
                          "ORDER BY rowid", (canal.plataforma,)).fetchall():
        psid = k["user_id"]
        ultimo = conn.execute("SELECT MAX(creado_en) FROM mensajes WHERE user_id = ? AND de = 'persona'",
                              (psid,)).fetchone()[0]
        if not ultimo or ahora - _fecha(ultimo) > VENTANA_MENSAJES:
            if _info(conn, psid, "info_fuera_de_plazo", ahora, antes="info_pendiente"):
                _evento(conn, "info_fuera_de_plazo", f"{k['usuario'] or 'una persona'}: pasaron más de 24 h desde su "
                                                     "mensaje; no se le manda la información", ahora, canal)
                resueltas += 1
            continue
        if k["humano"] or (not canal.sigue_solo and not _leer(conn, "desborde", canal)):
            # Ya la atiende el equipo (p. ej. dejó su número) o (perfil) se apagó el desborde: no se le manda.
            if _info(conn, psid, "info_omitida", ahora, antes="info_pendiente"):
                resueltas += 1
            continue
        if graph is None or not puede_trabajar(conn, canal) or circuito_abierto(conn, ahora, canal):
            continue
        if _sin_salidas(conn, salidas, desde, canal):
            continue  # perfil: ya salió el mensaje de este paso (los fuera de plazo se siguen resolviendo)
        if _mandar_info(conn, graph, k, ahora, canal):
            resueltas += 1
        if not puede_trabajar(conn, canal):
            break
    return resueltas


def _mandar_info(conn: sqlite3.Connection, graph: Graph, k: sqlite3.Row, ahora: datetime, canal: Canal) -> bool:
    """Una información por Messenger. True si quedó resuelta; False si sigue pendiente."""
    psid = k["user_id"]
    cfg = _cfg(conn, canal)
    try:
        texto_id, texto = textos.preparar(conn, "dm", k["usuario"], k["post_origen"], random.Random())
    except (textos.SinTextos, textos.SinLanding) as e:
        aviso = "No se puede preparar la información por Messenger"
        if not conn.execute("SELECT 1 FROM eventos WHERE tipo = 'error' AND detalle LIKE ? AND creado_en > ? LIMIT 1",
                            (aviso + ":%", iso(ahora - ESPERA_SIN_TEXTOS))).fetchone():
            _evento(conn, "error", f"{aviso}: {e}", ahora, canal)
        return False
    if cfg["modo_prueba"] and not es_usuario_prueba(psid, k["usuario"], cfg):
        if _info(conn, psid, "info_simulada", ahora, antes="info_pendiente"):
            _accion(conn, "chat", None, texto_id, "simulado", ahora, 0, canal=canal)
            _evento(conn, "simulado", f"modo de prueba: habría mandado la información a {k['usuario'] or 'una persona'}",
                    ahora, canal)
        return True
    if not _info(conn, psid, "info_enviando", ahora, antes="info_pendiente"):
        return False  # otro ya la tomó
    inicio = _ahora_mono()
    try:
        graph.enviar_mensaje(psid, texto)
    except Exception as e:  # cualquier fallo se clasifica y se anota
        _accion(conn, "chat", None, texto_id, _clase(e), ahora, _ms(inicio), canal=canal)
        log.warning("Información por Messenger no enviada: %s", _detalle(e))
        resuelta = _error_info(conn, psid, e, ahora, canal)
        if isinstance(e, ParadaCanal):
            raise  # `info_pendiente` (seguro que no salió) o `info_incierta` (nunca se repite); se corta aquí
        return resuelta
    duracion = _ms(inicio)
    with db.junto(conn):
        conn.execute("UPDATE contactos SET resultado = 'info', contactado = 1, contactado_en = ?, "
                     "etapa = CASE WHEN etapa = 'A' THEN 'B' ELSE etapa END WHERE user_id = ?", (iso(ahora), psid))
        _accion(conn, "chat", None, texto_id, "ok", ahora, duracion, canal=canal)
        conn.execute("INSERT INTO mensajes (user_id, de, texto, clase, creado_en, procesado, plataforma) "
                     "VALUES (?, 'bot', ?, NULL, ?, 1, ?)", (psid, texto, iso(ahora), canal.plataforma))
        _usado(conn, texto_id)
    log.info("Información mandada por Messenger")
    return True


def _error_info(conn: sqlite3.Connection, psid: str, e: Exception, ahora: datetime, canal: Canal) -> bool:
    """Fallo al mandar la información. True si quedó resuelta (con error o incierta); False si sigue pendiente."""
    if isinstance(e, GraphError) and (e.token_invalido or e.permisos or e.limite):
        _info(conn, psid, "info_pendiente", ahora)  # Meta la rechazó: sale cuando el bot vuelva
        if e.limite:
            _parar_por_limite(conn, e, ahora, "información por Messenger", canal)
        else:
            _parar_por_meta(conn, e, ahora, "información por Messenger", canal)
        return False
    if isinstance(e, ErrorRed) and not e.quiza_enviado:
        _info(conn, psid, "info_pendiente", ahora)  # no llegó a salir: se reintenta en otra vuelta
        return False
    rechazada = isinstance(e, GraphError) and e.clase in ("otro", "no_respondible", "destinatario_restringido")
    _info(conn, psid, "info_error" if rechazada else "info_incierta", ahora)
    _evento(conn, "error", f"información por Messenger {'no enviada' if rechazada else 'quizá no enviada'}: "
                           f"{_detalle(e)}", ahora, canal)
    return True


CONFIRMACION_COLGADA = timedelta(minutes=10)


def confirmaciones_colgadas(conn: sqlite3.Connection, ahora: datetime, canal: Canal = PAGINA) -> int:
    """Al arrancar (y cada minuto en «trabajar»): una confirmación que lleva más de 10 min en `enviando` es de un
    proceso que murió en mitad de la llamada. No se sabe si salió → `incierta` (nunca se repite)."""
    with db.junto(conn):
        n = conn.execute("UPDATE leads SET confirmacion = 'incierta' WHERE plataforma = ? AND confirmacion = 'enviando' "
                         "AND (confirmacion_en IS NULL OR confirmacion_en < ?)",
                         (canal.plataforma, iso(ahora - CONFIRMACION_COLGADA))).rowcount
        info = conn.execute("UPDATE contactos SET resultado = 'info_incierta' WHERE plataforma = ? "
                            "AND resultado = 'info_enviando' AND (contactado_en IS NULL OR contactado_en < ?)",
                            (canal.plataforma, iso(ahora - CONFIRMACION_COLGADA))).rowcount
        # §38: la información antigua a medias también; cuenta para el tope de lo antiguo (evento `antiguo`).
        antiguas = conn.execute("UPDATE contactos SET resultado = 'info_incierta' WHERE plataforma = ? "
                                "AND resultado = 'info_antigua_enviando' AND (contactado_en IS NULL OR contactado_en < ?)",
                                (canal.plataforma, iso(ahora - CONFIRMACION_COLGADA))).rowcount
        info += antiguas
        for _ in range(antiguas):
            _evento(conn, "antiguo", "información a un chat antiguo (a medias: el proceso se cortó)", ahora, canal)
        # §38: un DM antiguo que quedó a medias (el proceso se cortó) → en el aire, con aviso de atención.
        dms = conn.execute("SELECT id, nombre FROM comentarios WHERE plataforma = ? AND estado = 'saltado' "
                           "AND motivo = 'antiguo_enviando' AND actualizado_en < ?",
                           (canal.plataforma, iso(ahora - CONFIRMACION_COLGADA))).fetchall()
        for d in dms:
            _cambiar(conn, d["id"], ahora, estado="fallido", motivo=DM_INCIERTO,
                     ultimo_error="mensaje privado antiguo a medias (el proceso se cortó)")
            _atencion(conn, d["id"], d["nombre"], "no se sabe si le llegó el mensaje privado (comentario antiguo)",
                      ahora, canal)
            _evento(conn, "antiguo", "mensaje privado a un comentario antiguo (a medias: el proceso se cortó)", ahora,
                    canal)
    if n:
        _evento(conn, "error", f"{n} confirmación(es) del número quedaron a medias (el proceso se cortó): no se "
                               "repiten", ahora, canal)
    if info:
        _evento(conn, "error", f"{info} información(es) por Messenger quedaron a medias (el proceso se cortó): no se "
                               "repiten", ahora, canal)
    return n + info + len(dms)


def _nombre_conocido(conn: sqlite3.Connection, psid: str) -> str:
    k = conn.execute("SELECT usuario FROM contactos WHERE user_id = ?", (psid,)).fetchone()
    if k and k["usuario"]:
        return k["usuario"]
    fila = conn.execute("SELECT nombre FROM comentarios WHERE user_id = ? AND nombre IS NOT NULL "
                        "ORDER BY recibido_en DESC LIMIT 1", (psid,)).fetchone()
    return fila["nombre"] if fila else ""


def _mensaje(conn: sqlite3.Connection, graph: Graph | None, m: sqlite3.Row, ahora: datetime, canal: Canal) -> None:
    psid = m["user_id"]
    if reglas.es_ofensivo(m["texto"], config.leer(conn, "palabras_ofensivas")):
        # CONTRATOS §19: un mensaje con palabras ofensivas no hace nada (ni lead, ni información). Queda revisado.
        with db.junto(conn, inmediata=True):
            if conn.execute("UPDATE mensajes SET procesado = 1, clase = 'otro' WHERE id = ? AND procesado = 0",
                            (m["id"],)).rowcount:
                conn.execute("INSERT INTO eventos (tipo, detalle, creado_en, plataforma) VALUES (?, ?, ?, ?)",
                             ("mensaje_ofensivo", "mensaje con palabras ofensivas: el bot no contesta", iso(ahora),
                              canal.plataforma))
        return
    telefono = conversacion.extraer_telefono(m["texto"])
    k = conn.execute("SELECT humano, telefono FROM contactos WHERE user_id = ?", (psid,)).fetchone()
    sera_lead = bool(telefono) and not (k and (k["humano"] or k["telefono"] == telefono))
    nombre = _nombre_conocido(conn, psid)
    if sera_lead and not nombre and graph is not None:
        try:  # una sola vez, al crear el lead; si falla, sin nombre y sin bloquear nada
            nombre = graph.nombre_de(psid) or ""
        except ParadaCanal:
            raise  # nada escrito aún: el mensaje sigue sin revisar
        except Exception as e:  # noqa: BLE001
            log.info("No se pudo saber el nombre de quien escribió por Messenger: %s", _detalle(e))
    with db.junto(conn, inmediata=True):
        conn.execute("INSERT OR IGNORE INTO contactos (user_id, usuario, origen, plataforma) VALUES (?, ?, 'mensaje', ?)",
                     (psid, nombre, canal.plataforma))
        if nombre:
            conn.execute("UPDATE contactos SET usuario = ? WHERE user_id = ? AND usuario = ''", (nombre, psid))
        k = conn.execute("SELECT * FROM contactos WHERE user_id = ?", (psid,)).fetchone()
        if not conn.execute("UPDATE mensajes SET procesado = 1, clase = ? WHERE id = ? AND procesado = 0",
                            ("telefono" if telefono else None, m["id"])).rowcount:
            return  # ya lo revisó otro
        if not telefono:
            if _pide_info(conn, k, m["texto"], canal):
                conn.execute("UPDATE contactos SET resultado = 'info_pendiente' WHERE user_id = ?", (psid,))
            return
        if k["humano"] or telefono == k["telefono"]:
            return
        lead_id = leads.apuntar(conn, psid, telefono, ahora)
        conn.execute("UPDATE leads SET mensaje_en = ?, confirmacion = 'pendiente' WHERE id = ?",
                     (m["creado_en"], lead_id))
        conn.execute("UPDATE contactos SET humano = 1, humano_motivo = 'dio su número' WHERE user_id = ?", (psid,))
    try:
        with alertas.tiempo_smtp(TIEMPO_SMTP_TRABAJADOR):  # «trabajar»: un correo lento no puede parar la cola
            leads.avisar(conn, lead_id, ahora)
    except Exception:
        log.exception("No se pudo avisar del lead %s", lead_id)


def _confirmacion(conn: sqlite3.Connection, lead_id: int, estado: str, ahora: datetime, antes: str | None = None) -> bool:
    """Cambia `leads.confirmacion` (solo si estaba en `antes`, si se da). True si la cambió."""
    with db.junto(conn):
        sql = "UPDATE leads SET confirmacion = ?, confirmacion_en = ? WHERE id = ?"
        args: tuple = (estado, iso(ahora), lead_id)
        if antes is not None:
            sql += " AND confirmacion = ?"
            args += (antes,)
        return conn.execute(sql, args).rowcount == 1


def confirmar_pendientes(conn: sqlite3.Connection, graph: Graph | None, ahora: datetime,
                         canal: Canal = PAGINA, salidas: int | None = None) -> int:
    """Manda `confirmar_numero` a los leads que lo tienen pendiente. Nunca dos veces: justo antes de llamar a Meta
    queda `enviando` (commit); si después no se sabe si salió (timeout, 5xx, el proceso murió), no se repite.
    Fuera de las 24 h del mensaje de la persona ya no se puede: `fuera_de_plazo` y evento. Con el bot parado, en
    pausa o con el cortacircuitos, la confirmación espera. Devuelve cuántas resolvió."""
    resueltas = 0
    desde = _ultima_accion(conn)
    for lead in conn.execute("SELECT * FROM leads WHERE plataforma = ? AND confirmacion = 'pendiente' ORDER BY id",
                             (canal.plataforma,)).fetchall():
        mensaje_en = _fecha(lead["mensaje_en"] or lead["creado_en"])
        quien = lead["usuario"] or "una persona"
        if ahora - mensaje_en > VENTANA_MENSAJES:
            if _confirmacion(conn, lead["id"], "fuera_de_plazo", ahora, antes="pendiente"):
                _evento(conn, "confirmar_fuera_de_plazo",
                        f"{quien}: pasaron más de 24 h desde su mensaje; no se le confirma el número", ahora, canal)
                resueltas += 1
            continue
        if graph is None or not puede_trabajar(conn, canal) or circuito_abierto(conn, ahora, canal):
            continue
        if _sin_salidas(conn, salidas, desde, canal):
            continue  # perfil: ya salió el mensaje de este paso (los fuera de plazo se siguen resolviendo)
        if _confirmar(conn, graph, lead, ahora, canal):
            resueltas += 1
        if not puede_trabajar(conn, canal):
            break
    return resueltas


def _confirmar(conn: sqlite3.Connection, graph: Graph, lead: sqlite3.Row, ahora: datetime, canal: Canal) -> bool:
    """Una confirmación. True si quedó resuelta (enviada, simulada, incierta o con error); False si sigue pendiente."""
    psid, lid = lead["user_id"], lead["id"]
    k = conn.execute("SELECT usuario, post_origen FROM contactos WHERE user_id = ?", (psid,)).fetchone()
    usuario = (k["usuario"] if k else None) or lead["usuario"]
    cfg = _cfg(conn, canal)
    try:
        texto_id, texto = textos.preparar(conn, "confirmar_numero", usuario, lead["post_id"], random.Random())
    except (textos.SinTextos, textos.SinLanding) as e:
        # Como mucho un aviso cada 15 min (esto se mira en cada vuelta, cada pocos segundos, y por cada lead).
        aviso = "No se puede preparar la confirmación del número"
        if not conn.execute("SELECT 1 FROM eventos WHERE tipo = 'error' AND detalle LIKE ? AND creado_en > ? LIMIT 1",
                            (aviso + ":%", iso(ahora - ESPERA_SIN_TEXTOS))).fetchone():
            _evento(conn, "error", f"{aviso}: {e}", ahora, canal)
        return False
    if cfg["modo_prueba"] and not es_usuario_prueba(psid, usuario, cfg):
        if _confirmacion(conn, lid, "simulada", ahora, antes="pendiente"):
            _accion(conn, "chat", None, texto_id, "simulado", ahora, 0, canal=canal)
            _evento(conn, "simulado", f"modo de prueba: habría confirmado el número a {usuario or 'una persona'}",
                    ahora, canal)
        return True
    if not _confirmacion(conn, lid, "enviando", ahora, antes="pendiente"):
        return False  # otro ya la tomó
    inicio = _ahora_mono()
    try:
        graph.enviar_mensaje(psid, texto)
    except Exception as e:  # cualquier fallo se clasifica y se anota
        _accion(conn, "chat", None, texto_id, _clase(e), ahora, _ms(inicio), canal=canal)
        log.warning("Confirmación del número no enviada: %s", _detalle(e))
        resuelta = _error_confirmar(conn, lid, e, ahora, canal)
        if isinstance(e, ParadaCanal):
            raise  # `pendiente` (seguro que no salió) o `incierta` (nunca se repite); se corta aquí
        return resuelta
    duracion = _ms(inicio)
    with db.junto(conn):
        _confirmacion(conn, lid, "enviada", ahora)
        _accion(conn, "chat", None, texto_id, "ok", ahora, duracion, canal=canal)
        conn.execute("INSERT INTO mensajes (user_id, de, texto, clase, creado_en, procesado, plataforma) "
                     "VALUES (?, 'bot', ?, NULL, ?, 1, ?)", (psid, texto, iso(ahora), canal.plataforma))
        _usado(conn, texto_id)
    return True


def _error_confirmar(conn: sqlite3.Connection, lid: int, e: Exception, ahora: datetime, canal: Canal) -> bool:
    """Fallo al confirmar el número. True si quedó resuelta (con error o incierta); False si sigue pendiente."""
    if isinstance(e, GraphError) and (e.token_invalido or e.permisos or e.limite):
        _confirmacion(conn, lid, "pendiente", ahora)  # Meta la rechazó: sale cuando el bot vuelva
        if e.limite:
            _parar_por_limite(conn, e, ahora, "confirmación del número por Messenger", canal)
        else:
            _parar_por_meta(conn, e, ahora, "confirmación del número por Messenger", canal)
        return False
    if isinstance(e, ErrorRed) and not e.quiza_enviado:
        _confirmacion(conn, lid, "pendiente", ahora)  # no llegó a salir: se reintenta en otra vuelta
        return False
    rechazada = isinstance(e, GraphError) and e.clase in ("otro", "no_respondible", "destinatario_restringido")
    _confirmacion(conn, lid, "error" if rechazada else "incierta", ahora)
    _evento(conn, "error", f"confirmar_numero {'no enviado' if rechazada else 'quizá no enviado'}: "
                           f"{_detalle(e)}", ahora, canal)
    return True
