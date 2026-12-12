"""Leads (copiado del bot de TikTok): la persona dio su número por Messenger → se apunta y se pasa al equipo.

- `registrar`: guarda el lead (nombre, número, publicación de origen, fecha), pone la etapa C y avisa al momento:
  correo a `emails_leads` (o a los de alertas) y, si hay enlace, envío a GoHighLevel u otro sistema
  (`webhook_leads`, JSON por POST). Con la clave de GoHighLevel (CONTRATOS §20), el contacto se crea directamente
  por su API y el enlace no se usa.
- `reintentar`: lo que no se pudo mandar (sin internet, sistema caído, correo roto) se reintenta como mucho 1 vez
  cada 10 min (el webhook, por lead; el correo, para todos a la vez: si falla, es el correo y no el lead).
- `avisar_equipo`: la persona necesita que le conteste alguien del equipo → correo al equipo.
- `marcar_hablado`: el equipo ya habló con la persona → etapa D. (En Facebook no hay seguimiento automático: el
  resto de la conversación la lleva el equipo desde Meta Business Suite, o desde el Messenger del perfil.)

Dos canales (`bot/canal.py`): el correo dice de cuál viene el lead («Canal: …») y el JSON del webhook lleva
`plataforma` (`facebook` / `facebook_perfil`). En el perfil los ids son `perfil:<número>` o `perfil:u:<alias>`: no
hay enlace de Messenger de la Página; el correo enlaza al perfil de Facebook de la persona si se puede.
"""

from __future__ import annotations

import json
import logging
import re
import smtplib
import sqlite3
import urllib.error
import urllib.request
from datetime import datetime, timedelta

from bot import alertas, config, redaccion
from bot.canal import PAGINA, PERFIL
from bot.ritmo import _fecha, iso

log = logging.getLogger("bot.leads")

LEAD = "📞"
REINTENTO = timedelta(minutes=10)
CORREO_FALLO = "correo_lead_fallo"  # evento: el correo de un lead no salió (marca la espera de 10 min)
TIEMPO_WEBHOOK = 15  # segundos


def _destinatarios(conn: sqlite3.Connection) -> list[str]:
    return config.leer(conn, "emails_leads") or config.leer(conn, "emails_alerta")


def _evento(conn: sqlite3.Connection, tipo: str, detalle: str, ahora: datetime, plataforma: str | None = None) -> None:
    with conn:
        conn.execute("INSERT INTO eventos (tipo, detalle, creado_en, plataforma) VALUES (?, ?, ?, ?)",
                     (tipo, detalle, iso(ahora), plataforma or PAGINA.plataforma))


def telefono_legible(telefono: str) -> str:
    """«8015551234» → «801 555 1234»; con prefijo de país se deja tal cual."""
    if len(telefono) == 10 and telefono.isdigit():
        return f"{telefono[:3]} {telefono[3:6]} {telefono[6:]}"
    return telefono


# ---------------------------------------------------------------- registrar


PREFIJO_PERFIL = "perfil:"
CANAL_TEXTO = {PAGINA.plataforma: "Página de Facebook", PERFIL.plataforma: "Perfil personal de Facebook"}
# Lo que se acepta para construir el enlace al perfil de una persona (alias de Facebook: letras, números y puntos).
_ALIAS = re.compile(r"[A-Za-z0-9.]{5,50}")
_NUMERO = re.compile(r"\d{5,25}")


def url_publicacion(conn: sqlite3.Connection, post_id: str | None) -> str:
    """Enlace a la publicación: el guardado (`publicaciones.enlace`) o el de Facebook a partir del id (en el perfil,
    sin el prefijo `perfil:`)."""
    if not post_id:
        return ""
    fila = conn.execute("SELECT enlace FROM publicaciones WHERE id = ?", (post_id,)).fetchone()
    return (fila["enlace"] if fila and fila["enlace"] else None) or \
        f"https://www.facebook.com/{post_id.removeprefix(PREFIJO_PERFIL)}"


def url_persona(user_id: str | None) -> str:
    """Enlace al perfil de Facebook de una persona del canal perfil (`perfil:<número>` o `perfil:u:<alias>`). En la
    Página no hay (el PSID no sirve para abrir un perfil): cadena vacía. Si el id no tiene buena pinta, tampoco."""
    uid = (user_id or "").strip()
    if not uid.startswith(PREFIJO_PERFIL):
        return ""
    resto = uid.removeprefix(PREFIJO_PERFIL)
    if resto.startswith("u:"):
        alias = resto.removeprefix("u:")
        return f"https://www.facebook.com/{alias}" if _ALIAS.fullmatch(alias) and not alias.isdigit() else ""
    return f"https://www.facebook.com/profile.php?id={resto}" if _NUMERO.fullmatch(resto) else ""


def canal_texto(plataforma: str | None) -> str:
    return CANAL_TEXTO.get(plataforma or PAGINA.plataforma, CANAL_TEXTO[PAGINA.plataforma])


def _origen(conn: sqlite3.Connection, user_id: str) -> str | None:
    """La publicación de donde vino la persona: la apuntada o la de su primer comentario."""
    fila = conn.execute(
        "SELECT COALESCE(k.post_origen, (SELECT c.post_id FROM comentarios c WHERE c.user_id = k.user_id "
        "ORDER BY c.recibido_en LIMIT 1)) AS post FROM contactos k WHERE k.user_id = ?", (user_id,)).fetchone()
    return fila["post"] if fila else None


def apuntar(conn: sqlite3.Connection, user_id: str, telefono: str, ahora: datetime) -> int:
    """Solo la base: guarda el lead y pone la etapa C. Si ya hay una transacción abierta (`db.junto`), entra en ella:
    así `procesar.procesar_mensajes` marca el mensaje como revisado en la misma escritura (sin leads repetidos)."""
    from bot import db

    k = conn.execute("SELECT * FROM contactos WHERE user_id = ?", (user_id,)).fetchone()
    post = _origen(conn, user_id)
    with db.junto(conn):
        cursor = conn.execute(
            "INSERT INTO leads (user_id, usuario, nombre, telefono, post_id, creado_en, plataforma) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (user_id, k["usuario"], k["nombre"], telefono, post, iso(ahora), k["plataforma"]))
        conn.execute("UPDATE contactos SET telefono = ?, etapa = CASE WHEN etapa = 'D' THEN 'D' ELSE 'C' END "
                     "WHERE user_id = ?", (telefono, user_id))
    return cursor.lastrowid


def avisar(conn: sqlite3.Connection, lead_id: int, ahora: datetime) -> None:
    """Evento «lead» y envío al equipo (correo y webhook). Fuera de cualquier transacción: puede tardar."""
    lead = conn.execute("SELECT usuario, plataforma FROM leads WHERE id = ?", (lead_id,)).fetchone()
    usuario = lead["usuario"] or "Una persona"
    log.info("Lead nuevo: %s", alertas.sin_telefonos(usuario))
    _evento(conn, "lead", f"{usuario} dejó su número", ahora, lead["plataforma"])
    # También en modo de prueba: el número lo escribió de verdad una persona y el equipo tiene que llamarla.
    enviar(conn, lead_id, ahora)


def registrar(conn: sqlite3.Connection, user_id: str, telefono: str, ahora: datetime) -> int:
    lead_id = apuntar(conn, user_id, telefono, ahora)
    avisar(conn, lead_id, ahora)
    return lead_id


# ---------------------------------------------------------------- pasar al equipo


def datos(conn: sqlite3.Connection, lead_id: int) -> dict:
    lead = conn.execute("SELECT * FROM leads WHERE id = ?", (lead_id,)).fetchone()
    return {
        "nombre": lead["usuario"] or lead["nombre"] or "", "id_facebook": lead["user_id"], "telefono": lead["telefono"],
        "publicacion": url_publicacion(conn, lead["post_id"]), "fecha": lead["creado_en"], "origen": "Facebook (bot)",
        # Añadido en P5 (solo se añade: GoHighLevel ignora lo que no conoce). `facebook` o `facebook_perfil`.
        "plataforma": lead["plataforma"] or PAGINA.plataforma,
    }


_DONDE_SIGUE_PAGINA = "La conversación sigue en Meta Business Suite (bandeja de entrada de la Página)."
_DONDE_SIGUE_PERFIL = "La conversación sigue en el Messenger del perfil personal de Facebook."


def _correo(conn: sqlite3.Connection, lead_id: int, ahora: datetime) -> bool:
    d = datos(conn, lead_id)
    perfil = d["plataforma"] == PERFIL.plataforma
    enlace = url_persona(d["id_facebook"]) if perfil else ""
    # Sin el número en el asunto (sale en las notificaciones del móvil).
    asunto = redaccion.asunto(LEAD, f"Lead nuevo: {d['nombre'] or 'sin nombre'}")
    cuerpo = (
        f"{d['nombre'] or 'Una persona'} dejó su número por Messenger. Ya le contestamos que el equipo le escribe por "
        "WhatsApp: escríbele lo antes posible.\n\n"
        f"Número: {telefono_legible(d['telefono'])}\n"
        f"Nombre en Facebook: {d['nombre'] or '—'}\n"
        + (f"Su perfil de Facebook: {enlace}\n" if enlace else "")
        + f"Publicación donde comentó: {d['publicacion'] or '—'}\n"
        f"Canal: {canal_texto(d['plataforma'])}\n"
        f"Cuándo: {redaccion.cuando(_fecha(d['fecha']), ahora)}\n\n"
        + (_DONDE_SIGUE_PERFIL if perfil else _DONDE_SIGUE_PAGINA)
        + " Cuando ya hayas hablado con la persona, márcalo en «Panel del bot» → Leads → «Ya hablé con la persona»."
    )
    try:
        return alertas._enviar(asunto, cuerpo, _destinatarios(conn))
    except (OSError, smtplib.SMTPException, UnicodeError) as e:  # auditoría 29 nov #16
        log.error("Correo del lead %s no enviado: %s", lead_id, e)
        # El fallo es del correo, no del lead: ningún correo de lead se reintenta hasta pasada la espera.
        _evento(conn, CORREO_FALLO, f"lead {lead_id}: {alertas.explicar_error(e)}"[:500], ahora)
        return False


def _correo_en_pausa(conn: sqlite3.Connection, ahora: datetime) -> bool:
    """Tras un fallo del correo, 10 min sin volver a intentarlo (auditoría 26 nov: antes se reintentaba en cada
    vuelta del bot y con cada lead; Gmail podía bloquear la cuenta y cada intento frenaba el bot hasta 30 s).
    Si después se guarda en el panel un correo que funciona, la espera se acaba."""
    return alertas.en_espera_por_fallo(conn, (CORREO_FALLO,), REINTENTO, ahora)


class _SinRedirecciones(urllib.request.HTTPRedirectHandler):
    """Una redirección NO se sigue: urllib la repetiría como GET y sin el lead, el destino contestaría 200 y el lead
    quedaría como entregado sin haber llegado (auditoría 26 nov). Se trata como error y se avisa del enlace."""

    def redirect_request(self, *_args, **_kwargs):
        return None


_ABRIR = urllib.request.build_opener(_SinRedirecciones).open


def _webhook(conn: sqlite3.Connection, lead_id: int, url: str) -> str | None:
    """POST con el JSON del lead. None si el sistema lo aceptó; si no, el motivo."""
    if motivo := config.motivo_webhook(url, resolver=True):  # auditoría 29 nov #17
        return motivo
    cuerpo = json.dumps(datos(conn, lead_id), ensure_ascii=False).encode()
    peticion = urllib.request.Request(url, data=cuerpo, method="POST",
                                      headers={"Content-Type": "application/json", "User-Agent": "bot-facebook"})
    try:
        with _ABRIR(peticion, timeout=TIEMPO_WEBHOOK) as r:
            return None if 200 <= r.status < 300 else f"respondió {r.status}"
    except urllib.error.HTTPError as e:
        if 300 <= e.code < 400:
            destino = e.headers.get("Location", "") if e.headers else ""
            return (f"el enlace redirige a otra dirección ({e.code} → {destino or '¿?'}): "
                    "pon en Ajustes el enlace final del webhook")
        return f"respondió {e.code}"
    except (urllib.error.URLError, OSError) as e:
        return f"no se pudo conectar ({getattr(e, 'reason', e)})"


GHL_URL = "https://services.leadconnectorhq.com/contacts/upsert"
GHL_VERSION = "2021-07-28"
GHL_ORIGEN = "Bot Facebook"
_GHL_ETIQUETA = {PAGINA.plataforma: "facebook pagina", PERFIL.plataforma: "facebook perfil"}


def ghl(conn: sqlite3.Connection) -> tuple[str, str] | None:
    """(clave, Location ID) si GoHighLevel está conectado por su API (CONTRATOS §20); si falta algo, None."""
    clave = (config.cargar_secretos().get("GHL_TOKEN") or "").strip()
    location = config.leer(conn, "ghl_location_id").strip()
    return (clave, location) if clave and location else None


def hay_sistema(conn: sqlite3.Connection) -> bool:
    """¿Hay adónde pasar los leads aparte del correo? (GoHighLevel por su API o un enlace de webhook)."""
    return bool(ghl(conn) or config.leer(conn, "webhook_leads"))


def _ghl(conn: sqlite3.Connection, lead_id: int, clave: str, location: str) -> str | None:
    """Crea o actualiza el contacto en GoHighLevel. None si lo aceptó; si no, el motivo (sin la clave ni el número)."""
    d = datos(conn, lead_id)
    contacto = {"locationId": location, "phone": d["telefono"], "source": GHL_ORIGEN,
                "tags": ["bot facebook", _GHL_ETIQUETA.get(d["plataforma"], "facebook pagina")]}
    if d["nombre"]:
        contacto["name"] = d["nombre"]
    peticion = urllib.request.Request(
        GHL_URL, data=json.dumps(contacto, ensure_ascii=False).encode(), method="POST",
        headers={"Authorization": f"Bearer {clave}", "Version": GHL_VERSION, "Content-Type": "application/json",
                 "Accept": "application/json", "User-Agent": "bot-facebook"})
    try:
        with _ABRIR(peticion, timeout=TIEMPO_WEBHOOK) as r:
            return None if 200 <= r.status < 300 else f"GoHighLevel respondió {r.status}"
    except urllib.error.HTTPError as e:
        if e.code == 401:
            return "la clave de GoHighLevel no vale (401): pon en Ajustes una clave nueva"
        if e.code == 403:
            return ("a la clave de GoHighLevel le faltan permisos (contacts.write) o el Location ID no es de esa "
                    "clave (403)")
        if e.code in (400, 422):
            return f"GoHighLevel no aceptó el contacto ({e.code}): revisa el Location ID y el número"
        return f"GoHighLevel respondió {e.code}"
    except (urllib.error.URLError, OSError) as e:
        return f"no se pudo conectar con GoHighLevel ({getattr(e, 'reason', e)})"


def _al_sistema(conn: sqlite3.Connection, lead_id: int) -> str | None:
    """Pasa el lead al sistema de ventas: GoHighLevel por su API si está conectado (entonces el enlace de webhook no
    se usa: un solo destino, sin contactos repetidos); si no, el enlace de webhook. None si llegó."""
    if conectado := ghl(conn):
        return _ghl(conn, lead_id, *conectado)
    return _webhook(conn, lead_id, config.leer(conn, "webhook_leads"))


def enviar(conn: sqlite3.Connection, lead_id: int, ahora: datetime, correo: bool = True, webhook: bool = True) -> None:
    """Correo y envío al sistema del equipo, lo que falte de los dos (`correo`/`webhook`: cuáles toca intentar;
    `webhook` es el sistema de ventas: GoHighLevel por su API o el enlace de webhook)."""
    lead = conn.execute("SELECT * FROM leads WHERE id = ?", (lead_id,)).fetchone()
    if correo and lead["correo_en"] is None and not _correo_en_pausa(conn, ahora) and _correo(conn, lead_id, ahora):
        with conn:
            conn.execute("UPDATE leads SET correo_en = ? WHERE id = ?", (iso(ahora), lead_id))
    if webhook and lead["webhook_en"] is None and hay_sistema(conn):
        error = _al_sistema(conn, lead_id)
        with conn:
            if error:
                conn.execute("UPDATE leads SET webhook_error = ? WHERE id = ?", (f"{iso(ahora)} {error}", lead_id))
            else:
                conn.execute("UPDATE leads SET webhook_en = ?, webhook_error = NULL WHERE id = ?", (iso(ahora), lead_id))
        if error:
            log.warning("Lead %s no llegó al sistema del equipo: %s", lead_id, error)


def reintentar(conn: sqlite3.Connection, ahora: datetime) -> None:
    """Lo pendiente de pasar al equipo (de las últimas 48 h). Cada parte con su espera de 10 min: el sistema de
    ventas por lead (`webhook_error`) y el correo para todos a la vez (si falla, es el correo y no el lead)."""
    sistema = hay_sistema(conn)
    desde = iso(ahora - timedelta(hours=48))
    for lead in conn.execute(
            "SELECT * FROM leads WHERE creado_en >= ? AND (correo_en IS NULL OR (? AND webhook_en IS NULL))",
            (desde, int(sistema))).fetchall():
        falta_correo = (lead["correo_en"] is None and alertas.correo_configurado()
                        and not _correo_en_pausa(conn, ahora))
        ultimo = (lead["webhook_error"] or "").split(" ")[0]
        falta_webhook = sistema and lead["webhook_en"] is None and not (ultimo and ahora - _fecha(ultimo) < REINTENTO)
        if falta_correo or falta_webhook:
            enviar(conn, lead["id"], ahora, correo=falta_correo, webhook=falta_webhook)


# ---------------------------------------------------------------- pasar a una persona


def avisar_equipo(conn: sqlite3.Connection, user_id: str, motivo: str, ahora: datetime) -> None:
    k = conn.execute("SELECT usuario, nombre, plataforma FROM contactos WHERE user_id = ?", (user_id,)).fetchone()
    _evento(conn, "pasado_a_persona", alertas.sin_telefonos(f"{k['usuario']}: {motivo}"), ahora, k["plataforma"])
    asunto = redaccion.asunto(redaccion.TE_NECESITA, f"Contesta a {k['usuario']} por Messenger")
    donde = ("desde el Messenger del perfil personal de Facebook." if k["plataforma"] == PERFIL.plataforma
             else "desde Meta Business Suite (bandeja de entrada de la Página).")
    cuerpo = f"{k['usuario']} {motivo}.\n\nEl bot ya no le contesta: escríbele tú {donde}"
    try:
        alertas._enviar(asunto, cuerpo, _destinatarios(conn))
    except (OSError, smtplib.SMTPException, UnicodeError) as e:  # auditoría 29 nov #16
        log.error("Aviso al equipo no enviado: %s", e)


# ---------------------------------------------------------------- ya hablado


def marcar_hablado(conn: sqlite3.Connection, lead_id: int, vendedor: str, ahora: datetime) -> None:
    """El equipo ya habló con la persona: etapa D (una sola vez por lead)."""
    lead = conn.execute("SELECT * FROM leads WHERE id = ?", (lead_id,)).fetchone()
    if lead is None or lead["hablado_en"]:
        return
    vendedor = vendedor.strip()[:60] or None
    with conn:
        # La comprobación va en la misma escritura: con un doble clic, solo uno la gana.
        if conn.execute("UPDATE leads SET hablado_en = ?, vendedor = ? WHERE id = ? AND hablado_en IS NULL",
                        (iso(ahora), vendedor, lead_id)).rowcount != 1:
            return
        conn.execute("UPDATE contactos SET etapa = 'D' WHERE user_id = ?", (lead["user_id"],))
    _evento(conn, "hablado", f"{lead['usuario']}: el equipo ya habló" + (f" ({vendedor})" if vendedor else ""), ahora,
            lead["plataforma"])
