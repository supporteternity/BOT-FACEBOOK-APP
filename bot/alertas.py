"""Alertas por email (copiado del bot de TikTok). Datos SMTP solo en `.env`; destinatarios en `emails_alerta`.

- enviar_alerta: frenos y "necesita a una persona". La misma alerta no se repite antes de 1 h.
- revisar_cola: cola > `cola_alerta` (máx. 1 email cada 12 h).
- revisar_latido: el proceso «trabajar» no da señales hace > 15 min (lo llama el panel).
  Los avisos de caída (latido, latido del perfil, túnel y computadora del perfil) mandan UN correo por caída
  (decisión del usuario, 11 dic): antes, uno cada hora mientras durara (40 en 19 h). Ver `avisado_desde`.
- revisar_resumen: resumen diario a las 09:00 de Utah, una vez al día (lo llama el panel).
- revisar_fallos_repetidos: el MISMO fallo 5 veces en 24 h → aviso a soporte.
- revisar_latido_perfil: con el perfil en uso (computadora vinculada), el proceso «perfil» del VPS no da señales hace
  > 15 min (DISENO-PERFIL §6.5). El aviso de la computadora sin latido lo da ese proceso (`computadora.vigilar`).
- revisar_tunel: sin VPS (`python -m bot tunel`), con la Página conectada, el túnel lleva > 15 min sin señales, sin
  dirección o con una dirección que Meta no tiene. Solo si el túnel se ha usado alguna vez (en un VPS con Caddy, nunca).

El resumen diario lleva una sección del perfil solo si el perfil se usa (`perfil_en_uso`); si no, es el de siempre.
Ningún correo de aviso lleva teléfonos ni nombres: solo cuentas.
"""

from __future__ import annotations

import base64
import json
import logging
import mimetypes
import re
import smtplib
import sqlite3
import ssl
import threading
from contextlib import contextmanager
from datetime import UTC, datetime, time, timedelta
from email.message import EmailMessage
from email.utils import formataddr
from pathlib import Path

from bot import config, redaccion
from bot.canal import CANALES, PAGINA, PERFIL, Canal, clave
from bot.freno import MODOS_PERSONA, Alerta
from bot.ritmo import ZONA, _fecha, iso

log = logging.getLogger("bot.alertas")

REPETIR_TRAS = timedelta(hours=1)
COLA_CADA = timedelta(hours=12)
LATIDO_MAX = timedelta(minutes=15)
HORA_RESUMEN = time(9, 0)
# Auditoría 26 nov (hallazgo 17): tras un fallo del correo, ningún aviso se intenta en este tiempo (antes, cada
# minuto: Gmail podía bloquear la cuenta). El fallo se apunta como «alerta_fallida», no como error del bot.
ESPERA_TRAS_FALLO = timedelta(minutes=15)
_ultimo_aviso_sin_correo: datetime | None = None
# Teléfonos (7 cifras o más, con espacios, guiones, paréntesis o «+»): fuera de bot.log (hallazgo 18).
_TELEFONO = re.compile(r"\+?\d[\d\s().-]{5,}\d")
_FECHA = re.compile(r"\d{4}-\d{2}-\d{2}")


def sin_telefonos(texto: str) -> str:
    """Quita los números de teléfono (7 cifras o más) de un texto que va a bot.log; las fechas (2026-11-26) no."""
    def cambiar(m: re.Match) -> str:
        trozo = m.group(0)
        if _FECHA.fullmatch(trozo) or sum(c.isdigit() for c in trozo) < 7:
            return trozo
        return "[número]"
    return _TELEFONO.sub(cambiar, texto)


# ---------------------------------------------------------------- envío


def _contexto_tls() -> ssl.SSLContext:
    return ssl.create_default_context()


def datos_smtp() -> dict[str, str | None]:
    s = config.cargar_secretos()
    return {k: s.get(k) for k in ("SMTP_HOST", "SMTP_PUERTO", "SMTP_USUARIO", "SMTP_CONTRASENA", "SMTP_REMITENTE")}


def correo_configurado() -> bool:
    d = datos_smtp()
    return bool(d["SMTP_HOST"] and d["SMTP_USUARIO"] and d["SMTP_CONTRASENA"])


CADA_SIN_CORREO = timedelta(days=1)


def apuntar_sin_correo(conn: sqlite3.Connection, ahora: datetime, canal: Canal = PAGINA) -> None:
    """CONTRATOS §13: el canal no trabaja porque falta el correo de alertas. Como mucho un evento al día por canal."""
    ultimo = conn.execute("SELECT MAX(creado_en) FROM eventos WHERE tipo = 'sin_correo' AND plataforma = ?",
                          (canal.plataforma,)).fetchone()[0]
    if ultimo and ahora - _fecha(ultimo) < CADA_SIN_CORREO:
        return
    log.warning("%s: sin correo de alertas, no se escribe a nadie", canal.plataforma)
    with conn:
        conn.execute("INSERT INTO eventos (tipo, detalle, creado_en, plataforma) VALUES ('sin_correo', ?, ?, ?)",
                     ("no se escribe a nadie hasta que se configure el correo de alertas (Panel → Correo)",
                      iso(ahora), canal.plataforma))


def _entrar(srv: smtplib.SMTP, usuario: str, clave: str) -> None:
    """Inicia sesión con UN solo método. smtplib, si el primero falla, prueba otro; Gmail entonces corta la
    conexión y el error real («usuario o contraseña no aceptados», 535) se perdía como «no se pudo conectar»."""
    if hasattr(srv, "ehlo_or_helo_if_needed"):
        srv.ehlo_or_helo_if_needed()
    metodos = (getattr(srv, "esmtp_features", {}).get("auth") or "").upper().split()
    if "PLAIN" in metodos:
        # Auditoría 29 nov #16: smtplib codifica el usuario y la contraseña en ASCII y lanzaba UnicodeEncodeError con
        # una ñ o un acento. Se manda AUTH PLAIN en UTF-8 (RFC 4616).
        credencial = base64.b64encode(f"\0{usuario}\0{clave}".encode()).decode("ascii")
        codigo, respuesta = srv.docmd("AUTH", "PLAIN " + credencial)
        if codigo == 334:  # el servidor pide la credencial aparte
            codigo, respuesta = srv.docmd(credencial)
        if codigo not in (235, 503):
            raise smtplib.SMTPAuthenticationError(codigo, respuesta)
    else:
        srv.login(usuario, clave)


TIEMPO_SMTP = 30.0  # segundos por conexión SMTP
_tiempo = threading.local()


@contextmanager
def tiempo_smtp(segundos: float):
    """Dentro de este bloque, las conexiones SMTP esperan como mucho `segundos` (el proceso «trabajar» usa 10 s:
    un correo lento no puede parar la cola)."""
    anterior = getattr(_tiempo, "valor", None)
    _tiempo.valor = segundos
    try:
        yield
    finally:
        _tiempo.valor = anterior


def _tiempo_smtp() -> float:
    return getattr(_tiempo, "valor", None) or TIEMPO_SMTP


def enviar_con(datos: dict, asunto: str, cuerpo: str, destinatarios: list[str], adjunto: str | None = None) -> None:
    """Envía con esos datos SMTP. Lanza la excepción de smtplib/red si falla."""
    host, usuario, clave = datos["SMTP_HOST"], datos["SMTP_USUARIO"], datos["SMTP_CONTRASENA"]
    msg = EmailMessage()
    remitente = datos.get("SMTP_REMITENTE") or usuario
    # Auditoría 1 dic (C6): el asunto puede llevar el nombre de Facebook de la persona; un salto de línea hacía
    # fallar EmailMessage con ValueError (que nadie captura) y el aviso del lead no salía.
    asunto = " ".join(asunto.split())
    msg["Subject"], msg["To"] = asunto, ", ".join(destinatarios)
    msg["From"] = remitente if "<" in remitente else formataddr((redaccion.REMITENTE, remitente))
    msg.set_content(cuerpo)
    if adjunto and Path(adjunto).is_file():
        tipo = (mimetypes.guess_type(adjunto)[0] or "application/octet-stream").split("/")
        msg.add_attachment(Path(adjunto).read_bytes(), maintype=tipo[0], subtype=tipo[1], filename=Path(adjunto).name)
    puerto = int(datos.get("SMTP_PUERTO") or 587)
    if puerto == 465:
        with smtplib.SMTP_SSL(host, puerto, timeout=_tiempo_smtp(), context=_contexto_tls()) as srv:
            _entrar(srv, usuario, clave)
            srv.send_message(msg)
    else:
        with smtplib.SMTP(host, puerto, timeout=_tiempo_smtp()) as srv:
            srv.starttls(context=_contexto_tls())
            _entrar(srv, usuario, clave)
            srv.send_message(msg)


def _enviar(asunto: str, cuerpo: str, destinatarios: list[str], adjunto: str | None = None) -> bool:
    if not (correo_configurado() and destinatarios):
        global _ultimo_aviso_sin_correo
        ahora = datetime.now(UTC)
        if _ultimo_aviso_sin_correo is None or ahora - _ultimo_aviso_sin_correo >= REPETIR_TRAS:
            _ultimo_aviso_sin_correo = ahora  # el panel lo intenta cada minuto: no llenar el registro
            log.warning("Email no enviado (falta configurar el correo en el panel): %s", sin_telefonos(asunto))
        return False
    enviar_con(datos_smtp(), asunto, cuerpo, destinatarios, adjunto)
    return True


def explicar_error(e: Exception) -> str:
    """El fallo de envío explicado para alguien que no es técnico."""
    if isinstance(e, UnicodeError):
        return ("El correo o la contraseña llevan letras que ese servidor de correo no acepta (ñ, acentos…). "
                "Prueba con una contraseña sin esas letras o con una contraseña de aplicación.")
    if isinstance(e, smtplib.SMTPAuthenticationError):
        return ("El correo o la contraseña no son correctos. Si es Gmail, tiene que ser la «contraseña de "
                "aplicación» de 16 letras (paso 3), no la contraseña con la que entras a Gmail, y la "
                "verificación en 2 pasos tiene que estar activada (paso 2). Revisa también que el correo "
                "escrito sea el mismo con el que creaste la contraseña de aplicación.")
    if isinstance(e, smtplib.SMTPRecipientsRefused):
        return "El servidor de correo no acepta la dirección a la que hay que avisar. Revisa que esté bien escrita."
    if isinstance(e, smtplib.SMTPSenderRefused):
        return "El servidor no deja enviar desde ese correo. Revisa que el correo esté bien escrito."
    if isinstance(e, smtplib.SMTPNotSupportedError):
        return "Ese servidor de correo no admite conexión segura en ese puerto. Prueba con el puerto 587 o 465."
    if isinstance(e, (smtplib.SMTPServerDisconnected, smtplib.SMTPConnectError)) or (
            isinstance(e, OSError) and not isinstance(e, smtplib.SMTPException)):
        return ("No se pudo conectar con el servidor de correo. Comprueba que hay internet"
                " y, si elegiste «Otro», que el servidor y el puerto estén bien.")
    return f"No se pudo enviar el email de prueba ({type(e).__name__}: {e})."


def probar_correo(datos: dict, destinatarios: list[str]) -> str | None:
    """Manda un email de prueba con esos datos. None si llegó al servidor; si no, el motivo en lenguaje sencillo."""
    try:
        enviar_con(datos, redaccion.asunto(redaccion.TODO_BIEN, "Correo de prueba: los avisos te van a llegar"),
                   "¡Funciona! Así te llegarán los avisos del bot de Facebook.\n\n"
                   f"Busca siempre los correos que empiezan con «{redaccion.REMITENTE}»:\n"
                   f"{redaccion.TE_NECESITA} rojo = te necesita, tienes que hacer algo.\n"
                   f"{redaccion.REVISAR} naranja = avisa a soporte.\n"
                   f"{redaccion.SOLO_AVISO} amarillo = solo para que lo sepas, se arregla solo.\n"
                   f"{redaccion.RESUMEN} resumen = cada mañana, cómo le fue ayer.\n\n"
                   "No tienes que responder a este correo.", destinatarios)
    except (OSError, smtplib.SMTPException, UnicodeError) as e:  # UnicodeError: auditoría 29 nov #16
        log.warning("Prueba de correo fallida: %s", type(e).__name__)
        return explicar_error(e)
    return None


def _ultima(conn: sqlite3.Connection, clave: str) -> datetime | None:
    fila = conn.execute(
        "SELECT MAX(creado_en) FROM eventos WHERE tipo IN ('alerta_email', 'resumen') AND detalle = ?", (clave,)
    ).fetchone()
    return _fecha(fila[0]) if fila and fila[0] else None


def avisado_desde(conn: sqlite3.Connection, clave: str, desde: datetime) -> bool:
    """¿Ya salió un correo de esta clave en la caída que empezó en `desde` (el último latido)? Un correo por caída
    (decisión del usuario, 11 dic): no se repite hasta que vuelve y se cae otra vez. Solo cuenta el que salió."""
    ultima = _ultima(conn, clave)
    return ultima is not None and ultima >= desde


def correo_arreglado(conn: sqlite3.Connection, ahora: datetime) -> None:
    """Se guardó en el panel un correo nuevo que ya pasó la prueba: las esperas por fallos anteriores se acaban."""
    with conn:
        conn.execute("INSERT INTO eventos (tipo, detalle, creado_en) VALUES ('correo_guardado', 'correo probado y guardado', ?)",
                     (iso(ahora),))


def en_espera_por_fallo(conn: sqlite3.Connection, tipos_fallo: tuple[str, ...], espera: timedelta, ahora: datetime) -> bool:
    """¿Falló el correo hace menos de `espera`? Un correo guardado después del fallo (correo_arreglado) la anula."""
    marcas = ",".join("?" * len(tipos_fallo))
    fallo = conn.execute(f"SELECT MAX(creado_en) FROM eventos WHERE tipo IN ({marcas})", tipos_fallo).fetchone()[0]
    if not fallo or ahora - _fecha(fallo) >= espera:
        return False
    arreglo = conn.execute("SELECT MAX(creado_en) FROM eventos WHERE tipo = 'correo_guardado'").fetchone()[0]
    return not (arreglo and _fecha(arreglo) >= _fecha(fallo))


def _enviar_registrado(conn: sqlite3.Connection, clave: str, tipo_evento: str, asunto: str, cuerpo: str,
                       ahora: datetime, adjunto: str | None = None, no_antes_de: timedelta | None = None) -> bool:
    if no_antes_de and (ultima := _ultima(conn, clave)) and ahora - ultima < no_antes_de:
        return False
    if en_espera_por_fallo(conn, ("alerta_fallida",), ESPERA_TRAS_FALLO, ahora):
        return False  # el correo falló hace poco: se espera antes de volver a intentarlo
    try:
        ok = _enviar(asunto, cuerpo, config.leer(conn, "emails_alerta"), adjunto)
    except (OSError, smtplib.SMTPException, UnicodeError) as e:  # UnicodeError: auditoría 29 nov #16
        log.error("Fallo al enviar email «%s»: %s", sin_telefonos(asunto), e)
        with conn:
            conn.execute("INSERT INTO eventos (tipo, detalle, creado_en) VALUES ('alerta_fallida', ?, ?)",
                         (sin_telefonos(f"email no enviado ({asunto}): {explicar_error(e)}")[:500], iso(ahora)))
        return False
    if ok:
        with conn:
            conn.execute("INSERT INTO eventos (tipo, detalle, captura, creado_en) VALUES (?, ?, ?, ?)",
                         (tipo_evento, clave, adjunto, iso(ahora)))
    return ok


def enviar_aviso(conn: sqlite3.Connection, clave: str, asunto: str, cuerpo: str, ahora: datetime) -> bool:
    """Un correo a los de alertas sin la espera de 1 h por asunto (quien llama decide cada cuánto; p. ej. el aviso de
    atención de CONTRATOS §12.4). True si salió."""
    return _enviar_registrado(conn, clave, "alerta_email", asunto, cuerpo, ahora)


def enviar_alerta(conn: sqlite3.Connection, alerta: Alerta, ahora: datetime, canal: Canal = PAGINA) -> bool:
    """Alerta de freno o de "necesita a una persona". La misma (mismo asunto) no se repite antes de 1 h.
    Si una de "necesita a una persona" no sale (sin internet, el correo falló hace poco…), queda pendiente y el panel
    la reintenta cada minuto (`reintentar_pendientes`): el bot está parado y es la única forma de que alguien lo sepa."""
    clave = f"{alerta.tipo}|{alerta.asunto}"
    if _enviar_registrado(conn, clave, "alerta_email", alerta.asunto, alerta.cuerpo, ahora, alerta.captura,
                          no_antes_de=REPETIR_TRAS):
        return True
    ultima = _ultima(conn, clave)
    if alerta.tipo == "necesita_persona" and not (ultima and ahora - ultima < REPETIR_TRAS):
        # Con el modo de la parada: solo se reintenta mientras el canal siga en ESA parada (auditoría 7 dic).
        modo = conn.execute("SELECT modo FROM estado_bot WHERE id = ?", (canal.fila_estado,)).fetchone()
        with conn:
            conn.execute("INSERT INTO eventos (tipo, detalle, captura, creado_en, plataforma) "
                         "VALUES ('alerta_pendiente', ?, ?, ?, ?)",
                         (json.dumps({"clave": clave, "asunto": alerta.asunto, "cuerpo": alerta.cuerpo,
                                      "modo": modo[0] if modo else None}),
                          alerta.captura, iso(ahora), canal.plataforma))
    return False


# Modos en los que el canal espera a una persona. El perfil también con `sesion_cerrada` (bot.perfil.freno): antes su
# alerta de «Hay que volver a entrar» no se reintentaba nunca (auditoría 7 dic).
# §15, punto 3: también `computadora_con_problemas` (su correo «necesita a una persona» se reintenta si no salió).
MODOS_ESPERA_PERSONA = (*MODOS_PERSONA, "sesion_cerrada", "computadora_con_problemas")


def reintentar_pendientes(conn: sqlite3.Connection, ahora: datetime) -> bool:
    """Las alertas de "necesita a una persona" que no salieron, mientras el bot siga parado esperando a alguien.
    Solo las de esta parada (después del último «Reanudar») y de la última semana. Cada canal con su fila de
    `estado_bot` y sus propios «Reanudar» (revisión de P1, D3)."""
    enviado = False
    for canal in CANALES:
        enviado |= _reintentar_pendientes_canal(conn, ahora, canal)
    return enviado


def _reintentar_pendientes_canal(conn: sqlite3.Connection, ahora: datetime, canal: Canal) -> bool:
    modo = conn.execute("SELECT modo FROM estado_bot WHERE id = ?", (canal.fila_estado,)).fetchone()
    if modo is None or modo[0] not in MODOS_ESPERA_PERSONA:
        return False
    filas = conn.execute(
        "SELECT detalle, captura, creado_en FROM eventos WHERE tipo = 'alerta_pendiente' AND plataforma = ? "
        "AND creado_en > ? "
        "AND creado_en > (SELECT COALESCE(MAX(creado_en), '') FROM eventos WHERE tipo = 'reanudar' AND plataforma = ?) "
        "ORDER BY id DESC", (canal.plataforma, iso(ahora - timedelta(days=7)), canal.plataforma)).fetchall()
    vistas, enviado = set(), False
    for f in filas:
        datos = json.loads(f["detalle"])
        if datos["clave"] in vistas:
            continue
        vistas.add(datos["clave"])
        if datos.get("modo") and datos["modo"] != modo[0]:
            continue  # es de otra parada (p. ej. «vuelve a entrar» cuando ahora el problema es otro)
        ultima = _ultima(conn, datos["clave"])
        if ultima and ultima >= _fecha(f["creado_en"]):
            continue  # ya salió
        enviado |= _enviar_registrado(conn, datos["clave"], "alerta_email", datos["asunto"], datos["cuerpo"], ahora,
                                      f["captura"])
    return enviado


# ---------------------------------------------------------------- cola y latido


# Comentarios a los que aún no se les ha mandado el DM (en cola o esperando un reintento).
EN_COLA = ("pendiente", "reintentar")


def _datos_cola(conn: sqlite3.Connection, ahora: datetime, canal: Canal = PAGINA) -> tuple[int, str, str]:
    # La alerta de cola mira solo la Página: el perfil tiene su propio tope y sus propias esperas (revisión de P1,
    # D2). El resumen diario usa la del perfil en su sección.
    marcas = ",".join("?" * len(EN_COLA))
    filtro = f"estado IN ({marcas}) AND plataforma = ?"
    args = (*EN_COLA, canal.plataforma)
    cola = conn.execute(f"SELECT COUNT(*) FROM comentarios WHERE {filtro}", args).fetchone()[0]
    viejo = conn.execute(f"SELECT MIN(recibido_en) FROM comentarios WHERE {filtro}", args).fetchone()[0]
    antiguedad = redaccion.duracion(max(0, (ahora - _fecha(viejo)).total_seconds())) if viejo else "—"
    por_dia = max(1, config.leer(conn, clave(canal, "tope_diario_dm")))
    estimado = redaccion.duracion(cola / por_dia * 86400) if cola else "—"
    return cola, antiguedad, estimado


def revisar_cola(conn: sqlite3.Connection, ahora: datetime) -> bool:
    cola, antiguedad, estimado = _datos_cola(conn, ahora)
    if cola <= config.leer(conn, "cola_alerta"):
        return False
    return _enviar_registrado(
        conn, "cola_grande", "alerta_email",
        redaccion.asunto(redaccion.SOLO_AVISO, f"{redaccion.plural(cola, 'persona espera', 'personas esperan')} respuesta"),
        f"Se están juntando comentarios: {redaccion.plural(cola, 'persona espera', 'personas esperan')} su mensaje.\n"
        f"La que más lleva esperando, desde hace {antiguedad}. Con el máximo diario de ahora, tardaría unos {estimado} "
        "en atender a todas.\n\n"
        "No es una urgencia: el bot sigue trabajando. Si quieres que vaya más rápido, sube el máximo de mensajes al día "
        "en «Panel del bot» → Ajustes (más riesgo de que Meta limite la mensajería).",
        ahora, no_antes_de=COLA_CADA)


def revisar_latido(conn: sqlite3.Connection, ahora: datetime) -> bool:
    e = conn.execute("SELECT modo, ultimo_latido FROM estado_bot WHERE id = ?", (PAGINA.fila_estado,)).fetchone()
    # Parado o en espera, el bot sigue dando señales cada minuto: si dejan de llegar, también hay que avisar.
    # Apagado desde el panel no.
    if e is None or e["modo"] == "apagado" or config.leer(conn, "apagado"):
        return False
    desde = _fecha(e["ultimo_latido"])
    hace = ahora - desde
    if hace <= LATIDO_MAX or avisado_desde(conn, "sin_actividad", desde):
        return False
    return _enviar_registrado(
        conn, "sin_actividad", "alerta_email",
        redaccion.asunto(redaccion.TE_NECESITA, f"No responde desde hace {redaccion.duracion(hace.total_seconds())}"),
        f"El bot lleva {redaccion.duracion(hace.total_seconds())} sin dar señales de vida, así que no está atendiendo comentarios.\n\n"
        "Qué tienes que hacer: reenvía este correo a soporte. Los comentarios no se pierden: esperan en la cola y el "
        "bot los atiende cuando vuelva.",
        ahora)


def _latido_perfil(conn: sqlite3.Connection) -> datetime | None:
    fila = conn.execute("SELECT valor FROM telemetria WHERE clave = 'perfil_latido'").fetchone()
    try:
        return _fecha(fila[0]) if fila and fila[0] else None
    except ValueError:
        return None


def revisar_latido_perfil(conn: sqlite3.Connection, ahora: datetime) -> bool:
    """El proceso «perfil» del VPS no da señales hace > 15 min, con la computadora vinculada y el perfil sin apagar
    (DISENO-PERFIL §6.5). Sin él, nadie encarga trabajos a la computadora ni avisa si esta se cae."""
    from bot.perfil import vinculo

    if not vinculo.vinculada() or config.leer(conn, "perfil_apagado"):
        return False
    desde = _latido_perfil(conn) or vinculo.vinculado_en(conn)
    if desde is None:
        return False
    hace = ahora - desde
    if hace <= LATIDO_MAX or avisado_desde(conn, "sin_actividad_perfil", desde):
        return False
    return _enviar_registrado(
        conn, "sin_actividad_perfil", "alerta_email",
        redaccion.asunto(redaccion.TE_NECESITA,
                         f"El perfil no responde desde hace {redaccion.duracion(hace.total_seconds())}"),
        f"La parte del bot que maneja el perfil personal de Facebook lleva {redaccion.duracion(hace.total_seconds())} "
        "sin dar señales de vida, así que el perfil no está atendiendo comentarios. La Página sigue igual.\n\n"
        "Qué tienes que hacer: reenvía este correo a soporte. Los comentarios no se pierden: el bot los lee cuando "
        "vuelva.",
        ahora)


def _momento_telemetria(estado: dict, clave_: str) -> datetime | None:
    try:
        return _fecha(estado[clave_]) if estado.get(clave_) else None
    except ValueError:
        return None


def revisar_tunel(conn: sqlite3.Connection, ahora: datetime) -> bool:
    """«La Página no recibe comentarios: el túnel no funciona» (un correo por caída). Solo si el servicio del
    túnel se usa (hay `tunel_latido`) y la Página está conectada. Salta si el túnel lleva > 15 min sin latido, sin
    dirección, o con una dirección nueva que Meta aún no tiene (> 15 min desde el primer intento con META_APP_ID)."""
    from bot import tunel

    estado = tunel.leer_estado(conn)
    latido = _momento_telemetria(estado, tunel.LATIDO)
    if latido is None or not tunel.pagina_conectada() or config.leer(conn, "apagado"):
        return False
    motivo, inicio = None, latido  # inicio: desde cuándo dura esta caída (un correo por caída)
    if ahora - latido > LATIDO_MAX:
        motivo = (f"El servicio del túnel lleva {redaccion.duracion((ahora - latido).total_seconds())} sin dar "
                  "señales de vida.")
    elif not estado.get(tunel.URL):
        desde = _momento_telemetria(estado, tunel.SIN_URL_DESDE)
        if desde and ahora - desde > LATIDO_MAX:
            inicio = desde
            motivo = (f"El túnel lleva {redaccion.duracion((ahora - desde).total_seconds())} sin dirección de internet."
                      + (f" Motivo: {estado[tunel.AVISO]}" if estado.get(tunel.AVISO) else ""))
    elif estado.get(tunel.META_URL) != estado[tunel.URL] and config.cargar_secretos().get("META_APP_ID"):
        # Desde el primer intento con META_APP_ID puesto (no desde que se abrió el túnel: si el App ID se puso
        # después, saltaría enseguida una alerta falsa).
        desde = _momento_telemetria(estado, tunel.META_DESDE)
        if desde and ahora - desde > LATIDO_MAX:
            inicio = desde
            motivo = (f"Meta todavía no tiene la dirección nueva del túnel ({estado[tunel.URL]}/webhook) desde hace "
                      f"{redaccion.duracion((ahora - desde).total_seconds())}."
                      + (f" Último error: {estado[tunel.META_ERROR]}" if estado.get(tunel.META_ERROR) else ""))
    if motivo is None or avisado_desde(conn, "tunel_caido", inicio):
        return False
    return _enviar_registrado(
        conn, "tunel_caido", "alerta_email",
        redaccion.asunto(redaccion.TE_NECESITA, "La Página no recibe comentarios: el túnel no funciona"),
        f"{motivo}\n\nMientras tanto, Meta no puede avisar al bot de los comentarios ni de los mensajes de la Página. "
        "Si dura más de una hora, Meta deja de mandarlos hasta que el bot vuelva a suscribirse (lo hace solo al "
        "volver el túnel).\n\n"
        "Qué tienes que hacer: comprueba que la computadora del bot está encendida y con internet. Si sigue igual, "
        "reenvía este correo a soporte.",
        ahora)


# ---------------------------------------------------------------- resumen diario


def perfil_en_uso(conn: sqlite3.Connection) -> bool:
    """¿Se usa el perfil personal? Hay computadora vinculada o hay filas del perfil (comentarios, leads o acciones)."""
    from bot.perfil import vinculo

    if vinculo.vinculada():
        return True
    return any(conn.execute(f"SELECT 1 FROM {t} WHERE plataforma = ? LIMIT 1", (PERFIL.plataforma,)).fetchone()
               for t in ("comentarios", "leads", "acciones"))


def _texto_perfil(conn: sqlite3.Connection, ahora: datetime, n) -> str:
    """Sección del perfil del resumen: solo cuentas y estados (nada de nombres ni teléfonos)."""
    from bot.perfil import computadora

    p = (PERFIL.plataforma,)
    enviados = n("acciones", "hecho_en", "tipo='dm' AND resultado IN ('ok','simulado') AND plataforma=?", p)
    publicas = n("acciones", "hecho_en", "tipo IN ('respuesta','respuesta_alt') AND resultado IN ('ok','simulado') "
                 "AND plataforma=?", p)
    desbordes = n("acciones", "hecho_en", "tipo='respuesta_desborde' AND resultado IN ('ok','simulado') "
                  "AND plataforma=?", p)
    recibidos = n("comentarios", "recibido_en", "plataforma=?", p)
    fallidos = n("comentarios", "actualizado_en", "estado='fallido' AND plataforma=?", p)
    errores = n("eventos", "creado_en", "tipo='error' AND plataforma=?", p)
    leads_ayer = n("leads", "creado_en", "plataforma=?", p)
    cola, antiguedad, _ = _datos_cola(conn, ahora, PERFIL)
    fila = conn.execute("SELECT modo FROM estado_bot WHERE id = ?", (PERFIL.fila_estado,)).fetchone()
    prueba = config.leer(conn, clave(PERFIL, "modo_prueba"))
    return (
        "\nPerfil personal de Facebook (ayer)\n"
        + ("⚠️ Estaba en MODO DE PRUEBA: no se envió nada de verdad.\n" if prueba else "")
        + f"Mensajes privados enviados: {enviados}\n"
        f"Respuestas en público: {publicas}\n"
        f"Respuestas sin mensaje privado (desborde): {desbordes}\n"
        f"Comentarios nuevos: {recibidos}\n"
        f"Leads (dejaron su número): {leads_ayer}\n"
        f"Fallidos: {fallidos}\n"
        f"Errores: {errores}\n"
        f"Ahora: {computadora.etiqueta(conn, ahora)}; estado del perfil: {fila['modo'] if fila else '—'}; "
        + (f"esperando respuesta {redaccion.plural(cola, 'persona', 'personas')} (la que más, desde hace "
           f"{antiguedad}).\n" if cola else "nadie esperando respuesta.\n")
    )


def texto_resumen(conn: sqlite3.Connection, ahora: datetime) -> tuple[str, str]:
    hoy = ahora.astimezone(ZONA).date()
    ayer = hoy - timedelta(days=1)
    desde = datetime.combine(ayer, time(0), tzinfo=ZONA).astimezone(UTC)
    hasta = datetime.combine(hoy, time(0), tzinfo=ZONA).astimezone(UTC)
    rango = (iso(desde), iso(hasta))

    def n(tabla: str, campo: str, condicion: str, args: tuple = ()) -> int:
        sql = f"SELECT COUNT(*) FROM {tabla} WHERE {condicion} AND {campo} >= ? AND {campo} < ?"
        return conn.execute(sql, (*args, *rango)).fetchone()[0]

    # Con el perfil en uso, las cifras de arriba son solo de la Página y el perfil va en su sección. Sin perfil no
    # hay filas suyas: filtrar por la Página da las mismas cifras de siempre (el correo queda idéntico).
    con_perfil = perfil_en_uso(conn)
    pag = (PAGINA.plataforma,)
    recibidos = n("comentarios", "recibido_en", "plataforma=?", pag)
    enviados = n("acciones", "hecho_en", "tipo='dm' AND resultado IN ('ok','simulado') AND plataforma=?", pag)
    publicas = n("acciones", "hecho_en", "tipo IN ('respuesta','respuesta_alt','respuesta_desborde','respuesta_error') "
                 "AND resultado IN ('ok','simulado') AND plataforma=?", pag)
    no_entregados = n("comentarios", "actualizado_en", "estado IN ('completado_alt','completado_error') AND plataforma=?",
                      pag)
    fallidos = n("comentarios", "actualizado_en", "estado='fallido' AND plataforma=?", pag)
    saltados = n("comentarios", "actualizado_en", "estado='saltado' AND plataforma=?", pag)
    errores = n("eventos", "creado_en", "tipo='error' AND plataforma=?", pag)
    leads_ayer = n("leads", "creado_en", "plataforma=?", pag)
    cola, antiguedad, estimado = _datos_cola(conn, ahora)
    prueba = " (MODO DE PRUEBA: nada se envió de verdad)" if config.leer(conn, "modo_prueba") else ""

    momento_ayer = datetime.combine(ayer, time(12), tzinfo=ZONA)
    revisar_n = fallidos + errores
    total_dm, total_publicas = enviados, publicas
    if con_perfil:
        p = (PERFIL.plataforma,)
        total_dm += n("acciones", "hecho_en", "tipo='dm' AND resultado IN ('ok','simulado') AND plataforma=?", p)
        total_publicas += n("acciones", "hecho_en", "tipo IN ('respuesta','respuesta_alt','respuesta_desborde','respuesta_error') "
                            "AND resultado IN ('ok','simulado') AND plataforma=?", p)
        revisar_n += (n("comentarios", "actualizado_en", "estado='fallido' AND plataforma=?", p)
                      + n("eventos", "creado_en", "tipo='error' AND plataforma=?", p))
    asunto = redaccion.asunto(redaccion.RESUMEN, f"Ayer: {redaccion.plural(total_dm, 'mensaje', 'mensajes')} y "
                              f"{redaccion.plural(total_publicas, 'respuesta', 'respuestas')}"
                              + (" · revisa algo" if revisar_n else "") + (" (modo de prueba)" if prueba else ""))
    aviso_prueba = "⚠️ Estaba en MODO DE PRUEBA: no se envió nada de verdad.\n" if prueba else ""
    cuerpo = (
        f"Resumen de ayer, {redaccion.fecha(momento_ayer)} (hora de Utah)\n"
        + (f"\nPágina de Facebook\n{aviso_prueba}" if con_perfil else f"{aviso_prueba}\n")
        + f"Mensajes privados enviados: {enviados}\n"
        f"Respuestas en público: {publicas}\n"
        f"Personas a las que no se pudo escribir (se les contestó en público): {no_entregados}\n"
        f"Comentarios nuevos: {recibidos}\n"
        f"Saltados (Página, equipo, ya atendidos u ofensivos): {saltados}\n"
        f"Leads (dejaron su número): {leads_ayer}\n"
        f"Fallidos: {fallidos}" + (" → míralos en «Panel del bot» → Registro" if fallidos else "") + "\n"
        f"Errores del bot: {errores}\n\n"
        "Ahora mismo\n"
        + (f"Esperando respuesta: {redaccion.plural(cola, 'persona', 'personas')} (la que más, desde hace {antiguedad}); "
           f"atendidas en unos {estimado}.\n" if cola else "Esperando respuesta: nadie.\n")
        + (_texto_perfil(conn, ahora, n) if con_perfil else "")
        + "\nSi una mañana no te llega este resumen, el bot está apagado o sin conexión: avisa a soporte."
    )
    return asunto, cuerpo


def revisar_resumen(conn: sqlite3.Connection, ahora: datetime) -> bool:
    local = ahora.astimezone(ZONA)
    if local.time() < HORA_RESUMEN:
        return False
    clave = f"resumen|{local.date().isoformat()}"
    if _ultima(conn, clave):
        return False
    asunto, cuerpo = texto_resumen(conn, ahora)
    return _enviar_registrado(conn, clave, "resumen", asunto, cuerpo, ahora)


# ---------------------------------------------------------------- fallos repetidos

VECES_FALLO = 5  # el mismo fallo estas veces en 24 h = algo cambió o está roto
VENTANA_REPETIDOS = timedelta(hours=24)
# Lo que cambia de un fallo a otro y no importa para saber si es «el mismo»: el comentario del principio, las
# @cuentas y los números (ids, milisegundos…). «bucle: X» y «<comentario>: X» son el mismo fallo X.
_PREFIJO_FALLO = re.compile(r"^(?:(?:[\d_]{6,}|bucle):\s*)?")
_CUENTA = re.compile(r"@[\w.\-]+")
_NUMERO = re.compile(r"\d+")


def primera_linea(detalle: str | None) -> str:
    return _PREFIJO_FALLO.sub("", (detalle or "").strip().split("\n", 1)[0]).strip()


def huella_fallo(detalle: str | None) -> str:
    """Lo que tienen en común dos veces el mismo fallo: «… de @ana» y «… de @luis» dan la misma huella."""
    linea = primera_linea(detalle)
    return _NUMERO.sub("#", _CUENTA.sub("@…", linea))[:200]


def revisar_fallos_repetidos(conn: sqlite3.Connection, ahora: datetime) -> bool:
    """Un fallo suelto es normal (la red); el mismo fallo varias veces quiere decir que algo cambió o está roto. Se
    avisa a soporte en cuanto se repite, sin esperar a que el freno pare al bot. Cada fallo distinto, como mucho un
    correo al día."""
    filas = conn.execute("SELECT detalle, captura, creado_en FROM eventos WHERE tipo = 'error' AND creado_en > ? "
                         "ORDER BY id", (iso(ahora - VENTANA_REPETIDOS),)).fetchall()
    grupos: dict[str, list] = {}
    for f in filas:
        grupos.setdefault(huella_fallo(f["detalle"]), []).append(f)
    enviado = False
    for huella, veces in grupos.items():
        if len(veces) < VECES_FALLO:
            continue
        ultima = veces[-1]
        captura = next((v["captura"] for v in reversed(veces) if v["captura"]), None)
        cuando = ", ".join(redaccion.hora(_fecha(v["creado_en"])) for v in veces[-5:])
        enviado |= _enviar_registrado(
            conn, f"fallo_repetido|{huella}", "alerta_email",
            redaccion.asunto(redaccion.REVISAR, f"El mismo fallo se repitió {len(veces)} veces: avisa a soporte"),
            f"En las últimas 24 horas el bot tuvo {len(veces)} veces el mismo fallo:\n\n"
            f"«{primera_linea(ultima['detalle'])}»\n\n"
            "El bot sigue trabajando (si los fallos siguen, se pausa solo), pero que se repita suele querer decir que "
            "algo cambió (por ejemplo, en Meta) y hay que ajustar el bot.\n\n"
            "Qué tienes que hacer: reenvía este correo a soporte."
            + ("\n\nVa adjunta una captura de la última vez." if captura else "")
            + redaccion.tecnico(f"{huella} · veces (hora de Utah): {cuando} · último: {(ultima['detalle'] or '')[:600]}"),
            ahora, adjunto=captura, no_antes_de=VENTANA_REPETIDOS)
    return enviado


def vigilar_una_vez(conn: sqlite3.Connection, ahora: datetime) -> None:
    """Lo que el proceso del panel revisa cada minuto (si el bot se cae, el panel sigue avisando)."""
    for revisar in (reintentar_pendientes, revisar_latido, revisar_latido_perfil, revisar_tunel, revisar_cola,
                    revisar_resumen, revisar_fallos_repetidos):
        try:
            revisar(conn, ahora)
        except Exception:  # el vigilante no debe morir nunca
            log.exception("Fallo en %s", revisar.__name__)
