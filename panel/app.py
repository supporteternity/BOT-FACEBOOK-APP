"""Panel web del bot de Facebook (copiado del panel del bot de TikTok, con la marca SALVAJE). Con contraseña (su
resumen, PANEL_CONTRASENA en .env).

El panel y el bot son procesos separados que solo comparten bot.db: lo que se cambia aquí
(textos, ajustes, pausar/reanudar) lo usa el bot en su siguiente vuelta.

Fase 3: el panel vive en internet, en un VPS detrás de Caddy (HTTPS). Lo que eso cambia (PLAN.md «Seguridad en
internet», CONTRATOS.md §7):
- Solo se atienden peticiones dirigidas a PANEL_DOMINIO o a este ordenador (localhost): ni la IP pública ni otro nombre.
- Un formulario solo vale si sale del propio panel (Origin/Referer https://PANEL_DOMINIO, o http local).
- Cookie de sesión `secure` con PANEL_HTTPS=1 (además de httponly y samesite=strict).
- Límite de contraseñas falsas por usuario y también por IP (la IP real la da Caddy en X-Forwarded-For; esa cabecera
  solo se cree si la petición llega desde 127.0.0.1).
- Rutas públicas, sin login ni comprobación de origen: /webhook (lo protege su firma), /privacidad, /terminos,
  /borrado-datos y /salud.
- Cabeceras de seguridad en todas las respuestas (CSP con nonce para los scripts en línea, X-Frame-Options…).
"""
# ruff: noqa: B008 — Depends()/Form() en los valores por defecto es como FastAPI declara los parámetros

from __future__ import annotations

import csv
import hashlib
import hmac
import io
import ipaddress
import json
import logging
import os
import re
import secrets
import sqlite3
import threading
from datetime import UTC, datetime, time, timedelta
from pathlib import Path
from time import monotonic
from urllib.parse import urlsplit

from fastapi import Depends, FastAPI, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from bot import alertas, config, db, ritmo, textos, usuarios, webhook
from bot.canal import PAGINA, PERFIL, Canal
from bot.canal import clave as clave_canal
from bot.freno import MODOS_PARADO, MODOS_PERSONA, Freno
from bot.perfil import api as api_perfil
from bot.ritmo import ZONA, _fecha, iso
from panel import admin, auditoria, telemetria

log = logging.getLogger("panel")

AQUI = Path(__file__).resolve().parent
plantillas = Jinja2Templates(directory=str(AQUI / "plantillas"))
# «?v=…» en los enlaces a estilo.css y panel.js: cambia cuando cambian los archivos, así el navegador
# no se queda con una versión vieja guardada tras una actualización.
plantillas.env.globals["version_estaticos"] = str(max(int(f.stat().st_mtime) for f in (AQUI / "estaticos").rglob("*.*")))
# 11 dic: no puede llamarse como la del panel de TikTok («panel_bot»). Los dos corren en 127.0.0.1 y las cookies
# no distinguen puertos: entrar aquí echaba del panel de TikTok (CONTRATOS §«Panel»).
COOKIE = "panel_bot_fb"
HOST, PUERTO = config.PANEL_HOST_POR_DEFECTO, config.PANEL_PUERTO_POR_DEFECTO
# Auditoría 26 nov (hallazgos 10 y 13). El panel solo atiende peticiones dirigidas a su dominio (PANEL_DOMINIO) o a
# este ordenador por su nombre local: una web que haga que su dominio apunte aquí («DNS rebinding»), o quien llegue
# por la IP pública, trae otro nombre y se rechaza.
NOMBRES_LOCALES = {"127.0.0.1", "localhost", "::1"}
# Quien puede poner X-Forwarded-For: Caddy, en este mismo ordenador.
PROXIES_CONFIABLES = {"127.0.0.1", "::1"}
METODOS_SIN_CAMBIOS = {"GET", "HEAD", "OPTIONS"}
# Rutas públicas (CONTRATOS §7): sin login ni comprobación de origen. /webhook tampoco se apunta en la auditoría.
# /conexion/facebook/vuelta: la vuelta del diálogo de Facebook (CONTRATOS §7.1). La cookie es SameSite=strict y
# no llega desde facebook.com; la protege el `state` de un solo uso.
RUTAS_PUBLICAS = ("/webhook", "/privacidad", "/terminos", "/borrado-datos", "/salud", "/conexion/facebook/vuelta")
FALLOS_ANTES_DE_ESPERAR = 5  # contraseñas falsas seguidas (de un usuario) antes de hacer esperar
# Desde una misma IP: más margen (una oficina con varias personas sale por la misma IP), pero con tope.
FALLOS_IP_ANTES_DE_ESPERAR = 20
ESPERA_FALLOS_SEG, ESPERA_FALLOS_MAX_SEG = 60, 900  # 1 min, y se dobla con cada fallo más (máximo 15 min)
MAX_CONTADORES = 2000  # contadores de intentos que se recuerdan (los nombres inventados no pueden llenar la memoria)
# Formularios rechazados (otra web, otra dirección) de quien no ha entrado: como mucho tantos por hora en la auditoría.
MAX_RECHAZOS_ANONIMOS = 100
# Auditoría 1 dic (B1): al llenarse los contadores solo se olvidan los que no cuentan para la próxima espera (por debajo
# del umbral) o los que llevan un día sin fallar. Antes se borraban todos los que no estaban esperando en ese momento, y
# la espera de un usuario o de una IP volvía a empezar de cero.
OLVIDAR_FALLOS_SEG = 24 * 3600
_reloj = monotonic
# Auditoría 26 nov (hallazgo 19): la sesión del navegador caduca; pasado este tiempo el panel vuelve a pedir la contraseña.
DIAS_SESION = 30

# Estados de `comentarios.estado` (CONTRATOS.md §2), en el orden en que se enseñan en el Registro.
ESTADOS_COMENTARIO = ("pendiente", "reintentar", "dm_enviado", "completado", "completado_alt", "completado_desborde",
                      "completado_error", "saltado", "simulado", "fallido")
# Eventos con lo último que se sabe del token de la Página (Inicio y Conexión).
EVENTOS_TOKEN = ("token_ok", "token_error", "meta_token")
RE_VERIFY = re.compile(r"[A-Za-z0-9_-]{8,100}")
RE_UTM = re.compile(r"[\w.-]{0,60}")
# Acortadores de enlaces: Meta los marca rápido (PLAN: el editor los desaconseja).
ACORTADORES = {"bit.ly", "tinyurl.com", "t.co", "goo.gl", "ow.ly", "cutt.ly", "is.gd", "rebrand.ly", "shorturl.at",
               "rb.gy", "t.ly", "tiny.cc", "buff.ly", "s.id", "v.gd", "shorte.st", "bl.ink", "lnkd.in"}
ESTADOS_FINALES = ("completado", "completado_alt", "completado_desborde", "completado_error", "saltado", "simulado",
                   "fallido")
# Comentarios cuya persona aún no ha recibido su mensaje (Inicio: «N personas esperando su mensaje»).
SIN_MENSAJE = ("pendiente", "reintentar")
PENDIENTES = "pendientes"  # filtro del Registro que muestra justo esa lista
# «Necesitan atención»: a quien el bot no pudo escribir por privado (completado_alt, completado_error) o no pudo
# terminar (fallido).
ATENDER = "atender"
ESTADOS_ATENDER = ("completado_alt", "completado_error", "fallido")


def _sql_atender(c: str = "c") -> str:
    return f"{c}.estado IN ('completado_alt', 'completado_error', 'fallido')"


SQL_ATENDER = _sql_atender()
# Un renglón por persona: su último comentario de la lista.
SQL_ATENDER_UNO = (f"{SQL_ATENDER} AND c.id = (SELECT c2.id FROM comentarios c2 WHERE c2.user_id IS c.user_id "
                   f"AND {_sql_atender('c2')} ORDER BY c2.recibido_en DESC, c2.id DESC LIMIT 1)")
NOMBRES_MODO = {
    "activo": "Activo", "pausado": "En pausa", "apagado": "Apagado",
    "parado_revision": "Necesita a una persona", "token_invalido": "Hay que reconectar la Página",
    "limite_meta": "En espera: Meta limitó los envíos", "falta_configurar": "Le falta algo para trabajar",
    # Perfil personal (los pone el proceso «perfil» en la fila 2; DISENO-PERFIL §2.6).
    "descansando": "Descansando", "frenado": "En espera: Facebook frenó al perfil",
    "sesion_cerrada": "Hay que volver a entrar en Facebook", "sin_computadora": "Falta vincular la computadora",
    "computadora_desconectada": "La computadora no da señales", "actualizar_computadora": "Hay que actualizar la computadora",
    "sin_internet_pc": "La computadora no tiene internet",
    "computadora_con_problemas": "La computadora no puede trabajar",  # §15, punto 3
    "ventana_sesion_abierta": "Ventana de inicio de sesión abierta",
    "sin_trabajar": "Lleva 1 hora sin trabajar",  # §39: solo lo pone el panel
    "sin_completados": "24 h sin ninguna respuesta completa",  # §42: solo lo pone el panel
}
# Selector de canal del panel (P5): cookie del navegador, no de la sesión. Sin cookie o con un valor raro, la Página.
COOKIE_CANAL = "panel_canal"
CANALES_PANEL = {"pagina": PAGINA, "perfil": PERFIL}
# Adónde se vuelve tras cambiar de canal: solo secciones del panel (nunca otra web).
RE_VOLVER = re.compile(r"/(leads|registro|publicaciones|ajustes|textos|correo|conexion|usuarios|admin"
                       r"|admin/perfil|admin/perfil/avisos)?")  # auditoría 7 dic: también «Computadora del perfil»
# Modos del perfil en que el bot no trabaja y espera algo (Registro: «seguirá cuando…»).
MODOS_ESPERA_PERFIL = ("frenado", "parado_revision", "sesion_cerrada", "sin_computadora", "computadora_desconectada",
                       "sin_internet_pc", "actualizar_computadora", "computadora_con_problemas",
                       "ventana_sesion_abierta")
# Topes del perfil (respuesta del dueño, 1 dic): los de más de 500 (750 y 1000) solo con «Entiendo el riesgo».
TOPES_PERFIL_RIESGO = tuple(t for t in config.TOPES_DIA["perfil_tope_diario_dm"][0]
                            if t > config.TOPES_DIA["perfil_tope_diario_dm"][1])
TIPOS_TEXTO = {
    "dm": "Mensaje privado con el enlace", "respuesta": "Respuesta pública (el mensaje privado llegó)",
    "respuesta_alt": "Respuesta pública alternativa (el mensaje privado no llegó)",
    "respuesta_desborde": "Respuesta pública de desborde (no había hueco para el mensaje privado)",
    "respuesta_error": "Respuesta pública cuando no se pudo enviar el mensaje privado",
    "confirmar_numero": "Cuando deja su número",
}
# «respuesta_error» también (CONTRATOS §23): en los dos canales, el DM que no sale tras 3 intentos va por ella; sin
# ninguna activa, esa persona se queda sin respuesta en su comentario.
TEXTOS_NECESARIOS = ("dm", "respuesta", "respuesta_alt", "respuesta_error")


# Rol «equipo» (PLAN-PANEL-ADMIN A1): lo que puede abrir o pulsar. Todo lo demás es para Dueño y Soporte.
RUTAS_EQUIPO = re.compile(r"^/$|^/(pausar|reanudar|salir|ver|leads|leads\.csv|registro|registro\.csv|publicaciones|textos)$"
                          r"|^/(leads|registro|publicaciones|textos)/")
# Solo Dueño y Soporte (también se comprueba en cada ruta).
RUTAS_ADMIN = re.compile(r"^/(usuarios|admin)(/|$)")


def puede(rol: str, ruta: str) -> bool:
    if rol in usuarios.ADMIN:
        return True
    return rol == "equipo" and bool(RUTAS_EQUIPO.match(ruta))


GMAIL = {"SMTP_HOST": "smtp.gmail.com", "SMTP_PUERTO": "587"}
RE_EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
MIN_CONTRASENA = 6
# Páginas legales: lo que se borra solo a los 180 días (bot/limpieza.py: mensajes, eventos y auditoría).
DIAS_REGISTROS = 180
FECHA_TEXTOS_LEGALES = "30 de noviembre de 2026"
# El bot apunta su latido al empezar cada vuelta (nunca espera más de 60 s entre vueltas, pero una vuelta
# atendiendo a alguien puede tardar minutos). Más de 10 min sin latido = el bot no está funcionando.
MIN_SIN_SENAL = 10
# §39 (decisión del usuario, 15 dic): el perfil dice «Trabajando» pero lleva este rato sin leer comentarios ni mandar
# mensajes → alarma en rojo. Cuenta desde que volvió a «Trabajando» (descanso, pausa, computadora…).
SIN_TRABAJAR = timedelta(hours=1)
# Eventos con los que el perfil vuelve a «Trabajando» (bucle._modo, freno del perfil, Reanudar, Encender).
_VUELTA_A_ACTIVO = ("SELECT MAX(creado_en) FROM eventos WHERE plataforma = ? AND (tipo IN ('reanudar', "
                    "'reintento_meta', 'encendido') OR (tipo = 'perfil_estado' AND detalle LIKE '%→ activo'))")


# §42 (decisión del usuario, 15 dic): 24 h con comentarios nuevos y ninguna respuesta completa → alarma en rojo.
SIN_COMPLETADOS = timedelta(hours=24)
MIN_SIN_COMPLETADOS = 3
MARGEN_SIN_COMPLETADOS = timedelta(minutes=30)


def ahora() -> datetime:
    return datetime.now(UTC)


def sin_trabajar(conn: sqlite3.Connection, momento: datetime) -> bool:
    """§39: el perfil lleva más de 1 h en «Trabajando» sin una lectura de comentarios buena ni un mensaje enviado."""
    desde = momento - SIN_TRABAJAR
    vuelta = conn.execute(_VUELTA_A_ACTIVO, (PERFIL.plataforma,)).fetchone()[0]
    if vuelta and _fecha(vuelta) > desde:
        return False  # aún no ha tenido su hora para trabajar
    if conn.execute("SELECT 1 FROM acciones WHERE plataforma = ? AND tipo IN ('dm', 'chat') "
                    "AND resultado IN ('ok', 'simulado') AND hecho_en > ? LIMIT 1",
                    (PERFIL.plataforma, iso(desde))).fetchone():
        return False
    for (resultado,) in conn.execute("SELECT resultado FROM trabajos_perfil WHERE tipo = 'leer_comentarios' "
                                     "AND estado = 'hecho' AND terminado_en > ?", (iso(desde),)):
        try:
            r = json.loads(resultado or "{}")
        except ValueError:
            continue
        if r.get("ok") is True and "error" not in r:
            return False
    return True


def sin_completados(conn: sqlite3.Connection, momento: datetime) -> bool:
    """§42: en las últimas 24 h el perfil detectó al menos `MIN_SIN_COMPLETADOS` comentarios nuevos (ni saltados ni del
    modo de prueba) y ninguno acabó en `completado` (DM + «ya te lo mandé»). Los de los últimos 30 min no cuentan
    todavía: aún pueden estar en la cola."""
    desde = iso(momento - SIN_COMPLETADOS)
    if conn.execute("SELECT 1 FROM comentarios WHERE plataforma = ? AND estado = 'completado' "
                    "AND COALESCE(publica_en, actualizado_en) > ? LIMIT 1", (PERFIL.plataforma, desde)).fetchone():
        return False
    detectados = conn.execute(
        "SELECT COUNT(*) FROM comentarios WHERE plataforma = ? AND recibido_en > ? AND recibido_en <= ? "
        "AND estado NOT IN ('saltado', 'simulado')",
        (PERFIL.plataforma, desde, iso(momento - MARGEN_SIN_COMPLETADOS))).fetchone()[0]
    return detectados >= MIN_SIN_COMPLETADOS


def _firma(clave_sesion: str, uid: int, resumen: str, expira: int) -> str:
    # La firma depende también del usuario y del resumen de SU contraseña: si se cambia la contraseña (o se da de baja
    # al usuario), sus sesiones viejas no valen.
    return hmac.new(f"{clave_sesion}|{uid}|{resumen}".encode(), str(expira).encode(), hashlib.sha256).hexdigest()


def _token(clave_sesion: str, uid: int, resumen: str, momento: datetime) -> str:
    """Valor de la cookie de sesión: «usuario.caduca.firma» (caduca en segundos desde 1970, DIAS_SESION días después).
    29 nov (usuarios del panel): las cookies de antes («caduca.firma») ya no valen: hay que entrar una vez."""
    expira = int(momento.timestamp()) + DIAS_SESION * 86400
    return f"{uid}.{expira}.{_firma(clave_sesion, uid, resumen, expira)}"


def _uid_del_token(valor: str) -> int | None:
    uid = valor.split(".", 1)[0]
    return int(uid) if uid.isdigit() and valor.count(".") == 2 else None


def _token_valido(valor: str, clave_sesion: str | None, uid: int, resumen: str | None, momento: datetime) -> bool:
    if not clave_sesion or not resumen:
        return False
    _, expira_texto, firma = (valor.split(".") + ["", ""])[:3]
    if not expira_texto.isdigit() or int(expira_texto) <= momento.timestamp():
        return False
    return _iguales(firma, _firma(clave_sesion, uid, resumen, int(expira_texto)))


def _pasar_a_resumen() -> None:
    """Instalaciones anteriores guardaban la contraseña del panel tal cual en .env: se cambia por su resumen (la
    contraseña sigue siendo la misma). También crea la clave de las sesiones si aún no hay."""
    secretos = config.cargar_secretos()
    cambios = {}
    if not secretos.get("PANEL_SESION"):
        cambios["PANEL_SESION"] = secrets.token_hex(32)
    if cambios:
        config.guardar_secretos(cambios)


# Excel (y Google Sheets) toman como fórmula una celda que empieza por = + - @ (o tabulador / salto de línea).
_FORMULA = ("=", "+", "-", "@", "\t", "\r", "\n")
# Lo que sí puede empezar así y no es una fórmula: un teléfono (+1 801…) o un @usuario (letras, números, punto y
# guion bajo: sin paréntesis no se puede montar ninguna fórmula).
_SEGURO = re.compile(r"[+-]?[\d\s().-]+|@[\w.]+")
# Auditoría 29 nov (#31): un Excel en español (es-ES, es-MX) separa las celdas por «;», y un tabulador o un salto de
# línea también pueden empezar celda nueva. Lo que va justo después también se trata como el principio de una celda.
_TRAS_SEPARADOR = re.compile(r"(?<=[;\t\r\n])[=+\-@][^;\t\r\n]*")


def _celda(valor):
    """Celda del CSV que se abre en Excel. Auditoría 26 nov (hallazgo 12): un comentario o nombre que
    empiece por «=» se ejecutaba como fórmula (p. ej. un enlace trampa en el Excel de los leads, con teléfonos).
    Se le pone ' delante, que Excel entiende como «esto es texto». También a lo que va después de cada «;»,
    tabulador o salto de línea («Ana;=HYPERLINK(…)»)."""
    if not isinstance(valor, str):
        return valor
    texto = _TRAS_SEPARADOR.sub(lambda m: m[0] if _SEGURO.fullmatch(m[0]) else "'" + m[0], valor)
    if valor.startswith(_FORMULA) and not _SEGURO.fullmatch(valor):
        return "'" + texto
    return texto


def _ajuste_web(clave: str) -> str:
    """PANEL_DOMINIO, PANEL_HTTPS…: del entorno (systemd) o, si no, del .env de la carpeta de datos."""
    return (os.environ.get(clave) or config.cargar_secretos().get(clave) or "").strip()


def dominio() -> str:
    """El nombre con el que se abre el panel en internet (PANEL_DOMINIO), sin «https://», puerto ni barra."""
    valor = _ajuste_web("PANEL_DOMINIO").lower()
    if "//" not in valor:
        valor = "//" + valor
    try:
        return (urlsplit(valor).hostname or "").rstrip(".")
    except ValueError:
        return ""


def con_https() -> bool:
    return _ajuste_web("PANEL_HTTPS").lower() in ("1", "true", "si", "sí", "yes")


def _nombre_host(host: str) -> str | None:
    try:
        return urlsplit(f"//{host}").hostname
    except ValueError:
        return None


def _host_local(host: str) -> bool:
    """¿La cabecera Host nombra a este ordenador? («127.0.0.1:8766», «localhost», «[::1]:8766»…)"""
    return _nombre_host(host) in NOMBRES_LOCALES


def _host_permitido(host: str, dominio_: str | None = None) -> bool:
    """¿La cabecera Host es el dominio del panel (PANEL_DOMINIO) o este ordenador?"""
    nombre = _nombre_host(host)
    if nombre in NOMBRES_LOCALES:
        return True
    dominio_ = dominio() if dominio_ is None else dominio_
    return bool(dominio_) and nombre is not None and nombre.rstrip(".") == dominio_


def _origen_valido(request: Request, dominio_: str | None = None) -> bool:
    """Un formulario (POST) solo vale si lo envía el propio panel. El navegador dice desde qué página sale
    (Origin, o si no Referer). Vale:
    - https://PANEL_DOMINIO (el panel en internet, detrás de Caddy), o
    - http:// con la misma dirección y puerto que la petición, y solo si es este ordenador (127.0.0.1, localhost).
    Así otra web, o el panel de prueba de otro puerto (para el navegador, «el mismo sitio»), no pueden pulsar botones
    con la sesión del cliente. Sin ninguna de las dos no es un navegador engañado (los navegadores las mandan en los
    POST): se deja pasar."""
    origen = request.headers.get("origin") or request.headers.get("referer")
    if not origen:
        return True
    try:
        partes = urlsplit(origen)
        puerto = partes.port
    except ValueError:
        return False
    dominio_ = dominio() if dominio_ is None else dominio_
    if partes.scheme == "https" and dominio_ and (partes.hostname or "") == dominio_ and puerto in (None, 443):
        return True
    host = request.headers.get("host", "").lower()
    return partes.scheme == "http" and partes.netloc.lower() == host and _host_local(host)


def _es_proxy_confiable(ip: str | None) -> bool:
    return ip in PROXIES_CONFIABLES


def clave_ip(ip: str) -> str:
    """Con qué IP cuentan los intentos. Auditoría 1 dic (B2): en IPv6, la red /64 entera (quien tiene una dirección
    IPv6 suele tener la red /64 completa y podía estrenar una dirección en cada intento)."""
    try:
        d = ipaddress.ip_address(ip)
    except ValueError:
        return ip
    if d.version == 6:
        if d.ipv4_mapped:
            return str(d.ipv4_mapped)
        return str(ipaddress.ip_network(f"{d}/64", strict=False))
    return str(d)


def por_tunel(request: Request) -> bool:
    """¿La petición llega directa a este ordenador (un túnel SSH o el propio servidor), sin pasar por Caddy?
    Caddy siempre añade X-Forwarded-For y manda el Host del dominio; un túnel llega desde 127.0.0.1 con un nombre
    local. Solo así se deja crear el primer usuario (decisión del usuario, 1 dic)."""
    if request.headers.get("x-forwarded-for") is not None:
        return False
    host = (request.headers.get("host") or "").rsplit(":", 1)[0].strip("[]").lower()
    if host not in NOMBRES_LOCALES:
        return False
    directa = request.client.host if request.client else None
    try:
        return ipaddress.ip_address(directa).is_loopback
    except (TypeError, ValueError):
        return directa == "testclient"  # el cliente de pruebas de Starlette no tiene IP


def ip_cliente(request: Request) -> str | None:
    """La IP de quien hace la petición. Detrás de Caddy (la petición llega desde 127.0.0.1) es la de X-Forwarded-For:
    la más a la derecha que no sea de un proxy confiable (las de la izquierda las puede inventar cualquiera). Si la
    petición no llega de 127.0.0.1, esa cabecera no se cree: la escribe quien quiere."""
    directa = request.client.host if request.client else None
    reenviada = request.headers.get("x-forwarded-for")
    if not reenviada or not _es_proxy_confiable(directa):
        return directa
    for trozo in reversed([t.strip() for t in reenviada.split(",")]):
        if not trozo:
            continue
        try:
            ip = str(ipaddress.ip_address(trozo))
        except ValueError:
            return directa  # cabecera rara: mejor la dirección real de la conexión
        if not _es_proxy_confiable(ip):
            return ip
    return directa


def _es_publica(ruta: str) -> bool:
    # /api/perfil/*: la API del agente del perfil (CONTRATOS §9). La protege su propio token, como al webhook su firma.
    return ruta in RUTAS_PUBLICAS or ruta.startswith(("/webhook/", "/api/perfil/"))


def _csp(nonce: str) -> str:
    """Solo lo propio del panel. Los scripts en línea (el del modo claro/oscuro, que va en <head> para no parpadear,
    y el del correo) llevan el nonce de esta respuesta. Los estilos en línea se permiten (atributos style=…)."""
    return ("default-src 'self'; "
            f"script-src 'self' 'nonce-{nonce}'; "
            "style-src 'self' 'unsafe-inline'; img-src 'self' data:; font-src 'self'; connect-src 'self'; "
            "object-src 'none'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'")


def _iguales(a: str, b: str) -> bool:
    """Comparación en tiempo constante que acepta ñ y tildes (con texto, compare_digest solo admite ASCII y daba
    error 500: el cliente se quedaba fuera del panel; auditoría 26 nov)."""
    return hmac.compare_digest(a.encode("utf-8", "surrogatepass"), b.encode("utf-8", "surrogatepass"))


def _ultimos4(valor: str | None) -> str:
    """De un secreto solo se enseñan los 4 últimos caracteres (y solo si es largo: si no, nada)."""
    return valor[-4:] if valor and len(valor) >= 12 else ""


def _explicar_error_graph(e: Exception) -> str:
    """Texto para la persona a partir de un error al hablar con Meta (GraphError, ErrorRed u otro)."""
    from bot import graph

    if isinstance(e, getattr(graph, "GraphError", ())):
        try:
            detalle = e.detalle
        except Exception:  # noqa: BLE001 — el núcleo aún sin terminar: lo que haya
            detalle = str(e)
        try:
            pista = ("el token no vale o caducó: genera uno nuevo de la Página" if e.token_invalido else
                     "faltan permisos en la app de Meta (pages_messaging, pages_manage_metadata…)" if e.permisos else "")
        except Exception:  # noqa: BLE001
            pista = ""
        return f"Meta respondió con un error ({detalle})" + (f": {pista}." if pista else ".")
    if isinstance(e, getattr(graph, "ErrorRed", ())):
        return f"No se pudo hablar con Meta (sin conexión o no responde): {e}"
    if isinstance(e, getattr(graph, "SinSecretos", ())):
        return f"Faltan datos de la Página: {e}. Guárdalos abajo."
    if isinstance(e, NotImplementedError):
        return "Esta parte del bot aún no está lista en esta versión."
    if isinstance(e, (ValueError, KeyError)):
        return f"Faltan datos de la Página: {e}"
    return f"No se pudo comprobar ({type(e).__name__}: {e})"


def _lineas(texto: str) -> list[str]:
    return [x.strip().lstrip("@") for x in texto.replace(",", "\n").splitlines() if x.strip()]


def _hace(iso_texto: str | None, momento: datetime) -> str:
    if not iso_texto:
        return "—"
    s = (momento - _fecha(iso_texto)).total_seconds()
    if s < 3600:
        return f"{int(s // 60)} min"
    if s < 86400:
        return f"{s / 3600:.1f} h".replace(".", ",")
    return f"{s / 86400:.1f} días".replace(".", ",")


def _local(iso_texto: str | None) -> str:
    return _fecha(iso_texto).astimezone(ZONA).strftime("%d/%m %H:%M") if iso_texto else "—"


def canal_de(request: Request) -> Canal:
    """El canal elegido en el selector (cookie del navegador). Sin cookie o con un valor raro, la Página."""
    return CANALES_PANEL.get(request.cookies.get(COOKIE_CANAL, ""), PAGINA)


def canal_pedido(request: Request, valor: str) -> Canal:
    """El canal de un botón: el que va en el formulario (así dos pestañas, una en cada canal, no se pisan). Si el
    formulario no lo dice, la Página, como antes de P5: nunca la cookie, que otra pestaña pudo cambiar (revisión P5,
    D1: «Apagar el bot» en la Página apagaba el perfil)."""
    return CANALES_PANEL.get(valor) or PAGINA


def _duracion_corta(segundos: float) -> str:
    """«45 s», «2 min», «1 h 10 min»: para «Escribe de media cada …» (CONTRATOS §14)."""
    s = max(0, int(round(segundos)))
    if s < 60:
        return f"{s} s"
    if s < 600:  # medios minutos: «2,5 min» (las opciones de «Cada cuánto escribe», CONTRATOS §14.1)
        medios = round(s / 30) / 2
        return f"{medios:g} min".replace(".", ",")
    m = round(s / 60)
    if m < 60:
        return f"{m} min"
    h, m = divmod(m, 60)
    return f"{h} h {m} min" if m else f"{h} h"


def calentamiento(conn: sqlite3.Connection, momento: datetime) -> dict:
    """En qué punto del calentamiento está el perfil (ritmo.CALENTAMIENTO: cuenta desde su primer DM enviado; sin
    ninguno, semana 1). El tope real lo da `ritmo.tope_dm`; esto es solo el texto para el cliente."""
    elegido = config.leer(conn, "perfil_tope_diario_dm")
    primero = conn.execute("SELECT MIN(hecho_en) FROM acciones WHERE plataforma = ? AND tipo = 'dm' AND resultado = 'ok'",
                           (PERFIL.plataforma,)).fetchone()[0]
    edad = momento - _fecha(primero) if primero else timedelta(0)
    if len(ritmo.CALENTAMIENTO) < 2:  # §37: sin calentamiento (decisión del usuario, 15 dic)
        return {"semana": None, "tope": elegido, "texto": f"Hasta {elegido} al día (tu tope)"}
    (hasta1, tope1), (hasta2, tope2) = ritmo.CALENTAMIENTO
    if edad < hasta1:
        return {"semana": 1, "tope": min(elegido, tope1),
                "texto": f"Semana 1 de calentamiento: hasta {tope1} al día (después, {tope2} y luego tu tope)"}
    if edad < hasta2:
        return {"semana": 2, "tope": min(elegido, tope2),
                "texto": f"Semana 2 de calentamiento: hasta {tope2} al día (después, tu tope de {elegido})"}
    return {"semana": None, "tope": elegido, "texto": f"Calentamiento terminado: hasta {elegido} al día (tu tope)"}


def crear_app() -> FastAPI:
    app = FastAPI(title="Panel Bot Facebook", docs_url=None, redoc_url=None, openapi_url=None)
    app.mount("/estaticos", StaticFiles(directory=str(AQUI / "estaticos")), name="estaticos")
    # CONTRATOS §7: el webhook de Meta vive en la misma web (GET de verificación y POST con firma).
    app.include_router(webhook.router)
    app.include_router(api_perfil.router)  # CONTRATOS §9: la computadora del perfil (con su token)
    plantillas.env.filters["local"] = _local

    def conexion():
        conn = db.conectar(hilos=True)
        try:
            yield conn
        finally:
            conn.close()

    _pasar_a_resumen()
    _arranque = db.conectar(hilos=True)
    try:
        usuarios.desde_contrasena_antigua(_arranque)  # la contraseña de antes (o una escrita a mano) → usuario Dueño
        auditoria.limpiar(_arranque, ahora())
    finally:
        _arranque.close()

    def hay_usuarios() -> bool:
        """¿Ya hay alguien que pueda entrar? (si no, el panel pide crear la contraseña). La contraseña de antes
        (PANEL_CONTRASENA) se convierte sola en el usuario «Dueño»."""
        conn = db.conectar(hilos=True)
        try:
            return usuarios.hay(conn)
        finally:
            conn.close()

    def clave_sesion() -> str:
        clave = config.cargar_secretos().get("PANEL_SESION")
        if not clave:
            clave = secrets.token_hex(32)
            config.guardar_secretos({"PANEL_SESION": clave})
        return clave

    def abrir_sesion(respuesta: Response, u: usuarios.Usuario) -> Response:
        respuesta.set_cookie(COOKIE, _token(clave_sesion(), u.id, u.clave, ahora()), max_age=DIAS_SESION * 86400,
                             httponly=True, samesite="strict", secure=con_https())
        return respuesta

    def usuario_de(request: Request, conn: sqlite3.Connection) -> usuarios.Usuario | None:
        """El usuario de la cookie, si la sesión vale."""
        valor = request.cookies.get(COOKIE, "")
        uid = _uid_del_token(valor)
        u = usuarios.por_id(conn, uid) if uid is not None else None
        if u and _token_valido(valor, config.cargar_secretos().get("PANEL_SESION"), u.id, u.clave, ahora()):
            return u
        return None

    def _ip(request: Request) -> str | None:
        return ip_cliente(request)

    def latido_canal(conn: sqlite3.Connection, canal: Canal, fila) -> str | None:
        """Última señal del proceso que trabaja ese canal. Página: `estado_bot.ultimo_latido` (fila 1). Perfil: el
        latido del proceso «perfil» (`telemetria.perfil_latido`); el de la fila 2 es el de la computadora."""
        if canal is PAGINA:
            return fila[1] if fila else None
        valor = conn.execute("SELECT valor FROM telemetria WHERE clave = 'perfil_latido'").fetchone()
        return valor[0] if valor else None

    def pagina(request: Request, nombre: str, conn: sqlite3.Connection, codigo: int = 200,
               canal_forzado: Canal | None = None, **datos) -> HTMLResponse:
        canal = canal_forzado or canal_de(request)
        modo_prueba = config.leer(conn, clave_canal(canal, "modo_prueba"))
        fila = conn.execute("SELECT modo, ultimo_latido FROM estado_bot WHERE id = ?", (canal.fila_estado,)).fetchone()
        latido = latido_canal(conn, canal, fila)
        sin_senal = bool(fila) and (not latido or (ahora() - _fecha(latido)).total_seconds() > MIN_SIN_SENAL * 60)
        modo_bot = ("apagado" if config.leer(conn, clave_canal(canal, "apagado")) else fila[0]) if fila else None
        # Inicio ya trae sus pasos pendientes: no se calculan dos veces (leen el .env, la base y el latido).
        faltan = bool(datos["pasos_pendientes"]) if "pasos_pendientes" in datos else None
        if modo_bot == "activo" and (faltan if faltan is not None else falta_configurar(conn, canal)):
            modo_bot = "falta_configurar"  # «Trabajando» no: no puede escribir a nadie hasta completar los pasos
        if modo_bot == "activo" and descansa_pagina(conn, canal):
            modo_bot = "descansando"
        if sin_computadora(canal):  # no es «no responde»: falta vincularla (capturas P5)
            sin_senal = False
            if modo_bot in ("activo", "falta_configurar"):
                modo_bot = "sin_computadora"
        if modo_bot == "activo" and canal is PERFIL and sin_trabajar(conn, ahora()):
            modo_bot = "sin_trabajar"  # §39
        if modo_bot == "activo" and canal is PERFIL and sin_completados(conn, ahora()):
            modo_bot = "sin_completados"  # §42
        cabecera = {"modo_bot": modo_bot, "pausado_bot": config.leer(conn, clave_canal(canal, "orden_pausa")),
                    "sin_senal_bot": sin_senal, "usuario": getattr(request.state, "usuario", None),
                    "canal": canal.nombre, "ruta_actual": request.url.path}
        return plantillas.TemplateResponse(
            request, nombre, {"modo_prueba": modo_prueba, "seccion": nombre.split(".")[0], **cabecera, **datos},
            status_code=codigo,
        )

    # Auditoría 1 dic (B3): los rechazos de quien no ha entrado tienen tope por hora. Sin tope, cualquiera de internet
    # escribía una fila por petición (y todas salían después al servidor central).
    rechazos_anonimos = {"hora": -1, "n": 0}
    cerrojo_rechazos = threading.Lock()

    def cupo_rechazo_anonimo() -> bool:
        hora = int(_reloj() // 3600)
        with cerrojo_rechazos:
            if rechazos_anonimos["hora"] != hora:
                rechazos_anonimos.update(hora=hora, n=0)
            rechazos_anonimos["n"] += 1
            if rechazos_anonimos["n"] == MAX_RECHAZOS_ANONIMOS + 1:
                log.warning("Más de %s formularios rechazados sin sesión en una hora: no se apuntan más",
                            MAX_RECHAZOS_ANONIMOS)
            return rechazos_anonimos["n"] <= MAX_RECHAZOS_ANONIMOS

    def apuntar_rechazo(request: Request, codigo: int, motivo: str, cabecera: str) -> None:
        """Auditoría 29 nov (#20): un formulario (POST…) rechazado por dirección u origen también queda en el registro,
        con su código y la cabecera que lo delató. Las visitas (GET) rechazadas no: no cambian nada."""
        if request.method in METODOS_SIN_CAMBIOS:
            return
        ruta = request.url.path
        try:
            conn = db.conectar(hilos=True)
            try:
                u = usuario_de(request, conn)
                if not u and not cupo_rechazo_anonimo():
                    return
                auditoria.registrar(conn, ahora(), usuario=u.nombre if u else "(desconocido)",
                                    usuario_id=u.id if u else None, rol=u.rol if u else None,
                                    accion_=f"Rechazado ({motivo}): " + auditoria.accion(ruta)[0], ruta=ruta,
                                    datos={"resultado": str(codigo),
                                           cabecera: (request.headers.get(cabecera) or "")[:auditoria.MAX_VALOR]},
                                    ip=_ip(request))
            finally:
                conn.close()
        except sqlite3.Error:
            log.exception("No se pudo apuntar en la auditoría: %s %s", request.method, ruta)

    @app.middleware("http")
    async def exigir_login(request: Request, siguiente):
        ruta = request.url.path
        dominio_ = dominio()
        # Antes que nada (también en /entrar, /entrar/crear y las rutas públicas): el panel solo atiende a su dominio
        # y a este ordenador. Meta llega al webhook con Host = PANEL_DOMINIO.
        if not _host_permitido(request.headers.get("host", ""), dominio_):
            if not ruta.startswith(("/webhook", "/api/perfil/")):  # lo de Meta y del agente no va a la auditoría
                apuntar_rechazo(request, 400, "dirección no permitida", "host")
            donde = f"https://{dominio_}" if dominio_ else f"http://{HOST}:{PUERTO}"
            return Response(f"Dirección no permitida: abre el panel en {donde}", status_code=400,
                            media_type="text/plain; charset=utf-8")
        if _es_publica(ruta):  # sin login ni comprobación de origen (CONTRATOS §7); el webhook lo protege su firma
            return await siguiente(request)
        if request.method not in METODOS_SIN_CAMBIOS and not _origen_valido(request, dominio_):
            apuntar_rechazo(request, 403, "formulario de otra web",
                            "origin" if request.headers.get("origin") else "referer")
            return Response("Este formulario no viene del panel del bot: no se ha hecho nada.", status_code=403,
                            media_type="text/plain; charset=utf-8")
        if ruta.startswith(("/entrar", "/estaticos")):
            return await siguiente(request)
        conn = db.conectar(hilos=True)
        try:
            u = usuario_de(request, conn)
            if not u:
                return RedirectResponse("/entrar", status_code=303)
            request.state.usuario = u
            if not puede(u.rol, ruta):
                auditoria.registrar(conn, ahora(), usuario=u.nombre, usuario_id=u.id, rol=u.rol,
                                    accion_="Sin permiso: " + auditoria.accion(ruta)[0], ruta=ruta, ip=_ip(request))
                return Response("Tu usuario no tiene permiso para esta parte del panel. Pídeselo al dueño de la cuenta.",
                                status_code=403, media_type="text/plain; charset=utf-8")
            # PLAN-PANEL-ADMIN A2: todo lo que cambia algo (y las descargas con datos) queda en «auditoria».
            if request.method in METODOS_SIN_CAMBIOS and not auditoria.GET_AUDITADOS.match(ruta):
                return await siguiente(request)
            cuerpo = await request.body() if request.method not in METODOS_SIN_CAMBIOS else b""
            antes = auditoria.instantanea(conn)
            # Auditoría 29 nov (#20): si la acción falla con un error inesperado, también se apunta (resultado 500)
            # y el error sigue saliendo igual que antes.
            codigo = 500
            try:
                respuesta = await siguiente(request)
                codigo = respuesta.status_code
                return respuesta
            finally:
                nombre, objeto = auditoria.accion(ruta)
                datos = auditoria.datos_formulario(cuerpo, request.headers.get("content-type", ""))  # #12
                datos["resultado"] = str(codigo)
                try:
                    auditoria.registrar(conn, ahora(), usuario=u.nombre, usuario_id=u.id, rol=u.rol, accion_=nombre,
                                        ruta=ruta, objeto=objeto, datos=datos,
                                        cambios=auditoria.diferencias(antes, auditoria.instantanea(conn)),
                                        ip=_ip(request))
                except sqlite3.Error:
                    log.exception("No se pudo apuntar en la auditoría: %s %s", request.method, ruta)
        finally:
            conn.close()

    @app.middleware("http")
    async def cabeceras_seguridad(request: Request, siguiente):
        """Va por fuera de todo (se añade la última): también las respuestas 400/403 llevan estas cabeceras."""
        nonce = secrets.token_urlsafe(16)
        request.state.csp_nonce = nonce
        respuesta = await siguiente(request)
        h = respuesta.headers
        h.setdefault("Content-Security-Policy", _csp(nonce))
        h.setdefault("X-Frame-Options", "DENY")
        h.setdefault("X-Content-Type-Options", "nosniff")
        h.setdefault("Referrer-Policy", "same-origin")
        h.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=(), payment=()")
        if not request.url.path.startswith("/estaticos"):
            h.setdefault("Cache-Control", "no-store")  # páginas con datos de personas: que no se guarden
        if con_https():
            h.setdefault("Strict-Transport-Security", "max-age=31536000")
        return respuesta

    # ------------------------------------------------------------ login

    # Contraseñas falsas seguidas (en memoria: el panel es un solo proceso). Auditoría 29 nov (#21): se cuentan por
    # usuario (así los fallos de otro, o de un nombre inventado, no dejan fuera a la dueña) y con cerrojo, porque
    # /entrar corre en varios hilos a la vez. Fase 3 (en internet): también por IP, con más margen
    # (FALLOS_IP_ANTES_DE_ESPERAR), para que nadie pruebe contraseñas de muchos usuarios desde la misma dirección.
    intentos: dict[tuple[str, str], dict[str, float]] = {}
    cerrojo_intentos = threading.Lock()
    UMBRAL = {"usuario": FALLOS_ANTES_DE_ESPERAR, "ip": FALLOS_IP_ANTES_DE_ESPERAR}

    def clave_intentos(conn: sqlite3.Connection, usuario: str) -> str:
        """De quién son los intentos: el nombre escrito (sin mayúsculas ni espacios de más). Sin nombre y con un
        solo usuario, es ese usuario (entrar sin nombre o con su nombre cuenta igual)."""
        nombre = " ".join((usuario or "").split())
        if not nombre:
            filas = usuarios.activos(conn)
            nombre = filas[0]["nombre"] if len(filas) == 1 else ""
        return nombre.casefold()

    def reservar_intento(claves: list[tuple[str, str]], momento: float) -> float:
        """Apunta el intento ANTES de comprobar la contraseña (como si fuera a fallar), así varios a la vez no se
        cuelan mientras se comprueba. `claves`: («usuario», nombre) y («ip», dirección). Devuelve los segundos que
        quedan de espera (0 = se puede comprobar). Si cualquiera de las dos está esperando, no se comprueba."""
        with cerrojo_intentos:
            if any(k not in intentos for k in claves) and len(intentos) >= MAX_CONTADORES:
                for k in [k for k, v in intentos.items() if v["hasta"] <= momento and (
                        v["fallos"] < UMBRAL[k[0]] or v["ultimo"] <= momento - OLVIDAR_FALLOS_SEG)]:
                    del intentos[k]
            espera = max((intentos[k]["hasta"] - momento for k in claves if k in intentos), default=0.0)
            if espera > 0:  # mientras dura la espera no se comprueba ninguna, ni la buena (ni se crean contadores: B1)
                return espera
            for tipo, valor in claves:
                cuenta_ = intentos.setdefault((tipo, valor), {"fallos": 0, "hasta": 0.0, "ultimo": momento})
                cuenta_["fallos"] += 1
                cuenta_["ultimo"] = momento
                umbral = UMBRAL[tipo]
                if cuenta_["fallos"] >= umbral:
                    extra = cuenta_["fallos"] - umbral
                    cuenta_["hasta"] = momento + min(ESPERA_FALLOS_SEG * 2 ** min(extra, 10), ESPERA_FALLOS_MAX_SEG)
            return 0.0

    def intento_bueno(claves: list[tuple[str, str]]) -> None:
        """Entró: su usuario vuelve a cero; a la IP solo se le descuenta este intento (entrar bien con un usuario no
        borra los fallos de esa IP con otros)."""
        with cerrojo_intentos:
            for tipo, valor in claves:
                if tipo == "usuario":
                    intentos.pop((tipo, valor), None)
                elif (tipo, valor) in intentos:
                    intentos[(tipo, valor)]["fallos"] = max(0, intentos[(tipo, valor)]["fallos"] - 1)

    @app.get("/entrar", response_class=HTMLResponse)
    def entrar_form(request: Request):
        crear = not hay_usuarios()
        return plantillas.TemplateResponse(request, "entrar.html", {
            "error": None, "crear": crear, "solo_tunel": crear and not por_tunel(request),
            "con_usuario": varios_usuarios()})

    def varios_usuarios() -> bool:
        conn = db.conectar(hilos=True)
        try:
            return len(usuarios.activos(conn)) > 1
        finally:
            conn.close()

    @app.post("/entrar")
    def entrar(request: Request, contrasena_form: str = Form(alias="contrasena"), usuario: str = Form(""),
               conn=Depends(conexion)):
        crear = not hay_usuarios()
        claves = [("usuario", clave_intentos(conn, usuario))]
        ip = _ip(request)
        if ip:
            claves.append(("ip", clave_ip(ip)))
        espera = reservar_intento(claves, _reloj())
        if espera:
            segundos = int(espera) + 1
            return plantillas.TemplateResponse(
                request, "entrar.html", {"error": f"Demasiados intentos seguidos. Espera {segundos} segundos y vuelve "
                                                  "a escribir la contraseña.", "crear": crear,
                                         "con_usuario": varios_usuarios()}, status_code=429)
        u, motivo = usuarios.comprobar(conn, usuario, contrasena_form)
        if not u:
            if not crear:
                auditoria.registrar(conn, ahora(), usuario=usuario.strip()[:40] or "(sin usuario)",
                                    accion_="Contraseña incorrecta al entrar", ruta="/entrar", ip=_ip(request))
            return plantillas.TemplateResponse(request, "entrar.html", {"error": motivo, "crear": crear,
                                                                        "con_usuario": varios_usuarios()},
                                               status_code=401)
        intento_bueno(claves)  # entró: su contador vuelve a cero
        usuarios.apuntar_acceso(conn, u.id, ahora())
        auditoria.registrar(conn, ahora(), usuario=u.nombre, usuario_id=u.id, rol=u.rol, accion_="Entrar al panel",
                            ruta="/entrar", ip=_ip(request))
        return abrir_sesion(RedirectResponse("/", status_code=303), u)

    @app.post("/salir")
    def salir():
        """Botón «Salir»: cierra la sesión en este navegador (borra su cookie). Auditoría 29 nov (#19): antes cambiaba
        la clave de las sesiones, que es una para todos, y echaba del panel a todos los usuarios. Para cerrarlo en
        todos los navegadores está «Cerrar todas las sesiones» en Usuarios (solo el dueño)."""
        r = RedirectResponse("/entrar", status_code=303)
        r.delete_cookie(COOKIE, httponly=True, samesite="strict", secure=con_https())
        return r

    @app.post("/entrar/crear")
    def crear_contrasena(request: Request, nueva: str = Form(...), repetida: str = Form(...), conn=Depends(conexion)):
        """Primera vez: el panel pide crear la contraseña (solo si aún no hay ninguna). Queda como usuario «Dueño»."""
        if hay_usuarios():
            return RedirectResponse("/entrar", status_code=303)
        if not por_tunel(request):  # decisión del usuario (1 dic): desde internet nadie se hace Dueño
            return plantillas.TemplateResponse(request, "entrar.html", {"error": None, "crear": True,
                                                                        "solo_tunel": True}, status_code=403)
        error = None
        if len(nueva) < MIN_CONTRASENA:
            error = f"La contraseña tiene que tener al menos {MIN_CONTRASENA} caracteres."
        elif nueva != repetida:
            error = "Las dos contraseñas no coinciden. Escríbelas otra vez."
        if error:
            return plantillas.TemplateResponse(request, "entrar.html", {"error": error, "crear": True}, status_code=400)
        u = usuarios.crear(conn, usuarios.NOMBRE_DUENO, "dueno", nueva, ahora())
        # También en .env, como antes: si algún día se vuelve a una versión sin usuarios, la contraseña sigue valiendo.
        config.guardar_secretos({"PANEL_CONTRASENA": u.clave})
        auditoria.registrar(conn, ahora(), usuario=u.nombre, usuario_id=u.id, rol=u.rol,
                            accion_="Crear la contraseña del panel", ruta="/entrar/crear", ip=_ip(request))
        # Inicio: la lista de lo que falta (cuenta, correo, landing, textos)
        return abrir_sesion(RedirectResponse("/", status_code=303), u)

    # ------------------------------------------------------------ páginas públicas (Meta las exige para el modo Live)

    def datos_legales() -> dict:
        secretos = config.cargar_secretos()
        return {"nombre_legal": (secretos.get("NOMBRE_LEGAL") or "SALVAJE").strip(),
                "contacto": (secretos.get("CONTACTO_EMAIL") or "").strip(), "dominio": dominio(),
                "dias_registros": DIAS_REGISTROS, "actualizado": FECHA_TEXTOS_LEGALES}

    @app.get("/privacidad", response_class=HTMLResponse)
    def privacidad(request: Request):
        return plantillas.TemplateResponse(request, "privacidad.html", {**datos_legales(), "seccion": "privacidad"})

    @app.get("/terminos", response_class=HTMLResponse)
    def terminos(request: Request):
        return plantillas.TemplateResponse(request, "terminos.html", {**datos_legales(), "seccion": "terminos"})

    @app.get("/borrado-datos", response_class=HTMLResponse)
    def borrado_datos(request: Request):
        return plantillas.TemplateResponse(request, "borrado_datos.html", {**datos_legales(), "seccion": "borrado"})

    @app.get("/salud")
    def salud_publica():
        """Para vigilar desde fuera (como el /health de hushreply). Sin datos de personas: solo el modo del bot, su
        último latido y cuándo llegó el último aviso de Meta con firma buena."""
        try:
            conn = db.conectar(hilos=True)
            try:
                fila = conn.execute("SELECT modo, ultimo_latido FROM estado_bot WHERE id = 1").fetchone()
                aviso = conn.execute("SELECT MAX(recibido_en) FROM avisos_meta WHERE firma_ok = 1").fetchone()[0]
                apagado = config.leer(conn, "apagado")
            finally:
                conn.close()
        except sqlite3.Error:
            log.exception("/salud: no se pudo leer la base")
            return JSONResponse({"ok": False, "modo": None, "ultimo_latido": None, "ultimo_aviso": None},
                                status_code=503)
        return {"ok": True, "modo": "apagado" if apagado else (fila["modo"] if fila else None),
                "ultimo_latido": fila["ultimo_latido"] if fila else None, "ultimo_aviso": aviso}

    # ------------------------------------------------------------ inicio

    def resumen(conn: sqlite3.Connection, momento: datetime, canal: Canal = PAGINA) -> dict:
        """Las cifras de Inicio, solo las del canal (`plataforma`). Con la Página, las mismas de siempre."""
        cfg = config.leer_todo(conn)
        plat = canal.plataforma
        estado = dict(conn.execute("SELECT * FROM estado_bot WHERE id = ?", (canal.fila_estado,)).fetchone())
        if cfg[clave_canal(canal, "apagado")]:  # apagado manda en lo que se ve; la parada de debajo sigue al encender
            estado["modo"] = "apagado"
        # Quien aún no ha recibido su mensaje: en cola o esperando un reintento.
        cola, mas_viejo = conn.execute(f"SELECT COUNT(*), MIN(recibido_en) FROM comentarios WHERE plataforma = ? "
                                       f"AND estado IN {SIN_MENSAJE}", (plat,)).fetchone()
        medianoche = datetime.combine(momento.astimezone(ZONA).date(), time(0), tzinfo=ZONA).astimezone(UTC).isoformat()

        def contar(sql: str) -> int:
            return conn.execute(sql, (plat, medianoche)).fetchone()[0]

        por_estado = {e: n for e, n in conn.execute(
            "SELECT estado, COUNT(*) FROM comentarios WHERE plataforma = ? AND estado IN ('pendiente', 'reintentar', "
            "'dm_enviado') GROUP BY estado", (plat,))}
        aviso = conn.execute("SELECT recibido_en, campo, firma_ok FROM avisos_meta ORDER BY id DESC LIMIT 1").fetchone()
        datos = {
            "estado": estado, "nombre_modo": NOMBRES_MODO.get(estado["modo"], estado["modo"]),
            "pausado": cfg[clave_canal(canal, "orden_pausa")], "cola": cola, "mas_viejo": _hace(mas_viejo, momento),
            "cola_estados": {e: por_estado.get(e, 0) for e in ("pendiente", "reintentar", "dm_enviado")},
            # El tope del bot es por las últimas 24 h (ritmo.cupo_dm): la barra usa la misma cuenta (ritmo.dm_24h).
            "dms_24h": ritmo.dm_24h(conn, momento, canal),
            "fallidos_hoy": contar("SELECT COUNT(*) FROM comentarios WHERE plataforma = ? AND estado = 'fallido' "
                                   "AND actualizado_en >= ?"),
            "ultimo_aviso": dict(aviso) if aviso else None,
            "ultimo_aviso_hace": _hace(aviso["recibido_en"], momento) if aviso else None,
            "token": ultimo_token(conn, momento),
            # «Hoy» = desde la medianoche de Utah, igual para todas las cifras. Mensajes: solo los que salieron de
            # verdad (los mismos resultados que cuenta el tope); los del modo de prueba, aparte.
            "enviados": contar("SELECT COUNT(*) FROM acciones WHERE plataforma = ? AND tipo='dm' AND resultado = 'ok' "
                               "AND hecho_en >= ?"),
            "simulados": contar("SELECT COUNT(*) FROM acciones WHERE plataforma = ? AND tipo='dm' "
                                "AND resultado = 'simulado' AND hecho_en >= ?"),
            "publicas": contar("SELECT COUNT(*) FROM acciones WHERE plataforma = ? AND tipo IN ('respuesta',"
                               "'respuesta_alt','respuesta_desborde','respuesta_error') AND resultado IN ('ok','simulado') "
                               "AND hecho_en >= ?"),
            "errores": contar("SELECT COUNT(*) FROM eventos WHERE plataforma = ? AND tipo='error' AND creado_en >= ?"),
            "leads_hoy": contar("SELECT COUNT(*) FROM leads WHERE plataforma = ? AND creado_en >= ?"),
            "leads_sin_hablar": conn.execute("SELECT COUNT(*) FROM leads WHERE plataforma = ? AND hablado_en IS NULL",
                                             (plat,)).fetchone()[0],
            # En el perfil, el tope real (con el calentamiento: ritmo.tope_dm); en la Página, el ajuste.
            "tope_diario_dm": ritmo.tope_dm(conn, momento, canal),
            "latido": _hace(latido_canal(conn, canal, (estado["modo"], estado["ultimo_latido"])), momento),
            "atender": conn.execute(f"SELECT COUNT(DISTINCT +c.user_id) FROM comentarios c WHERE {SQL_ATENDER} "
                                    f"AND c.plataforma = ? AND c.recibido_en >= ?",
                                    (plat, (momento - timedelta(days=7)).isoformat(timespec="seconds"))).fetchone()[0],
            "correo_fallo": correo_fallido(conn),
        }
        clave_tope = clave_canal(canal, "tope_diario_dm")
        opciones, recomendado = config.TOPES_DIA[clave_tope]
        datos.update(tope_elegido=cfg[clave_tope], topes_dia=opciones, tope_recomendado=recomendado)
        clave_cada = clave_canal(canal, "cada_dm")
        clave_extra = clave_canal(canal, "tope_diario_desborde")
        cadas, cada_recomendada, cadas_rojas = config.CADAS[clave_cada]
        extras, extra_recomendado = config.EXTRAS[clave_extra]
        datos.update(cadas=cadas, cada_recomendada=cada_recomendada, cadas_rojas=cadas_rojas,
                     cada_elegida=cfg[clave_cada], extras=extras, extra_recomendado=extra_recomendado,
                     extra_elegido=cfg[clave_extra] if cfg[clave_canal(canal, "desborde")] else 0,
                     cada_etiquetas={v: _duracion_corta(v) if v else "En cuanto comentan" for v in cadas})
        if cfg[clave_cada]:
            horas = 24.0
            if canal is PERFIL:
                from bot.perfil import ritmo as ritmo_perfil

                horas = ritmo_perfil.horas_activas(conn)
            datos.update(al_ritmo=int(horas * 3600 // cfg[clave_cada]))
        if canal is PERFIL:
            from bot.perfil import computadora
            from bot.perfil import ritmo as ritmo_perfil

            datos.update(cada_media=_duracion_corta(ritmo_perfil.pausa_media(conn, momento).total_seconds()),
                         horas_activas=round(ritmo_perfil.horas_activas(conn)))
            datos.update(calentamiento=calentamiento(conn, momento),
                         tope_elegido=cfg["perfil_tope_diario_dm"],
                         estado_pc=computadora.etiqueta(conn, momento), pc=computadora.estado(conn, momento))
        return datos

    def correo_fallido(conn: sqlite3.Connection) -> str | None:
        """Motivo del último correo de alertas que no salió, si después no salió ninguno ni se arregló el correo.
        Sin esto, con el correo mal puesto, el cliente no se enteraba de que no le llegaban los avisos."""
        fallo = conn.execute("SELECT detalle, creado_en FROM eventos WHERE tipo = 'alerta_fallida' "
                             "ORDER BY id DESC LIMIT 1").fetchone()
        if not fallo:
            return None
        despues = conn.execute("SELECT 1 FROM eventos WHERE tipo IN ('alerta_email', 'resumen', 'correo_guardado') "
                               "AND creado_en >= ? LIMIT 1", (fallo[1],)).fetchone()
        if despues:
            return None
        motivo = fallo[0] or ""
        return motivo.split("): ", 1)[1] if "): " in motivo else motivo  # «email no enviado (asunto): motivo»

    def ultimo_token(conn: sqlite3.Connection, momento: datetime) -> dict | None:
        """Lo último que se sabe del token de la Página: «Comprobar token» en Conexión (token_ok / token_error) o el
        bot, que apunta meta_token cuando Meta dice que no vale. None si nunca se ha comprobado."""
        fila = conn.execute(f"SELECT tipo, detalle, creado_en FROM eventos WHERE tipo IN {EVENTOS_TOKEN} "
                            "ORDER BY id DESC LIMIT 1").fetchone()
        if not fila:
            return None
        return {"ok": fila["tipo"] == "token_ok", "detalle": fila["detalle"] or "", "cuando": fila["creado_en"],
                "hace": _hace(fila["creado_en"], momento)}

    def pagina_conectada() -> bool:
        secretos = config.cargar_secretos()
        return bool(secretos.get("META_PAGE_ID") and secretos.get("META_PAGE_TOKEN"))

    def primeros_pasos(conn: sqlite3.Connection, canal: Canal = PAGINA) -> list[dict]:
        """Lo que hace falta para que el bot pueda trabajar. Cada paso: hecho, texto, enlace y si es opcional.
        En el perfil, en lugar de conectar la Página, vincular su computadora; el resto (correo, enlace y textos) es
        compartido."""
        cfg = config.leer_todo(conn)
        activos = {t: n for t, n in conn.execute("SELECT tipo, COUNT(*) FROM textos WHERE activo = 1 GROUP BY tipo")}
        correo = alertas.correo_configurado()
        if canal is PERFIL:
            from bot.perfil import computadora, vinculo

            vinculada = vinculo.vinculada()
            # El equivalente a «Conecta la Página»: la computadora tiene abierto Facebook con la cuenta del perfil
            # (la cookie c_user que manda en su latido) y no otra. Sin computadora, el botón espera a «Vincular».
            cuenta = (computadora.ultimo_latido(conn) or {}).get("cuenta")
            esperada = cfg["perfil_cuenta_id"]
            dentro = vinculada and bool(cuenta) and (not esperada or cuenta == esperada)
            primeros = [
                {"hecho": vinculada, "texto": "Computadora del perfil vinculada" if vinculada else
                 "Vincula la computadora del perfil (la que tiene abierto Facebook)",
                 "enlace": "/admin/perfil#t-vinculo", "boton": "Vincular la computadora", "opcional": False},
                {"hecho": dentro, "texto": "Facebook conectado con la cuenta del perfil" if dentro else
                 "Conecta Facebook con la cuenta del perfil" + ("" if vinculada else " (después de vincular)"),
                 "enlace": "/admin/perfil#t-sesion" if vinculada else None, "boton": "Conectar Facebook",
                 "opcional": False}]
        else:
            conectada = pagina_conectada()
            primeros = [{"hecho": conectada,
                         "texto": "Página de Facebook conectada" if conectada else "Conecta la Página de Facebook",
                         "enlace": "/conexion", "boton": "Ir a Conexión" if conectada else "Conectar con Facebook",
                         "opcional": False}]
        pasos = [*primeros,
                 {"hecho": correo, "texto": "Correo de alertas configurado" if correo else
                  "Falta configurar el correo de alertas",
                  "enlace": "/correo", "boton": "Configurar el correo", "opcional": False}]
        hay = bool(cfg["landing"])
        pasos.append({"hecho": hay, "texto": "Enlace de tu página (landing): listo" if hay else "Escribe el enlace de tu página (landing)",
                      "enlace": f"/ajustes?vista={canal.nombre}#landing", "boton": "Ir a Ajustes",
                      "opcional": False})
        for tipo in TEXTOS_NECESARIOS:
            hay = activos.get(tipo, 0) > 0
            pasos.append({"hecho": hay, "texto": f"{TIPOS_TEXTO[tipo]}: {'listo' if hay else 'escribe al menos una versión'}",
                          "enlace": f"/textos#grupo-{tipo}", "boton": "Escribir", "opcional": False})
        if canal is PERFIL and activos.get("dm", 0) > 0:
            # CONTRATOS §17, punto 1: sin {landing} el perfil no manda el DM (§15.8). Con una versión basta para
            # frenarlo: el bot elige una al azar.
            sin = conn.execute("SELECT COUNT(*) FROM textos WHERE tipo = 'dm' AND activo = 1 "
                               "AND instr(contenido, '{landing}') = 0").fetchone()[0]
            pasos.append({"hecho": not sin, "texto": "Mensaje privado: todas las versiones llevan {landing}" if not sin
                          else f"Mensaje privado: añade {{landing}} ({sin} versión{'es' if sin > 1 else ''} sin "
                               "él). Sin el enlace, el perfil no manda el mensaje a nadie",
                          "enlace": "/textos#grupo-dm", "boton": "Ir a Textos", "opcional": False})
        real = not cfg[clave_canal(canal, "modo_prueba")]
        pasos.append({"hecho": real, "texto": ("Modo de prueba del perfil quitado: el perfil escribe a todos" if real else
                                               "Quitar el modo de prueba del perfil (ahora solo escribe a los usuarios "
                                               "de prueba)") if canal is PERFIL else
                      ("Modo de prueba quitado: el bot escribe a todos" if real else
                       "Quitar el modo de prueba (ahora solo escribe a los usuarios de prueba)"),
                      "nota": "cuando las pruebas salgan bien", "enlace": "/ajustes#modo-prueba",
                      "boton": "Ir a Ajustes", "opcional": True})
        return pasos

    def sin_computadora(canal: Canal) -> bool:
        """Perfil sin computadora vinculada: no hay latido que esperar, falta vincularla."""
        from bot.perfil import vinculo

        return canal is not PAGINA and not vinculo.vinculada()

    def descansa_pagina(conn: sqlite3.Connection, canal: Canal) -> bool:
        """La Página está en su descanso de noche (CONTRATOS §12, punto 7). Solo se enseña: el modo no cambia."""
        return canal is PAGINA and ritmo.fin_descanso(conn, ahora()) is not None

    def falta_configurar(conn: sqlite3.Connection, canal: Canal = PAGINA) -> bool:
        return any(not p["hecho"] and not p["opcional"] for p in primeros_pasos(conn, canal))

    @app.get("/", response_class=HTMLResponse)
    def inicio(request: Request, conn=Depends(conexion)):
        canal = canal_de(request)
        pasos = primeros_pasos(conn, canal)
        u = request.state.usuario
        for paso in pasos:  # el equipo no puede abrir Conexión, Ajustes ni Correo: sin botón que da «sin permiso»
            if paso["enlace"] and not puede(u.rol, paso["enlace"].split("#")[0].split("?")[0]):
                paso["enlace"] = None
        datos = resumen(conn, ahora(), canal)
        pendientes = [p for p in pasos if not p["hecho"] and not p["opcional"]]
        if pendientes and datos["estado"]["modo"] == "activo":
            datos["estado"]["modo"] = "falta_configurar"
        if datos["estado"]["modo"] == "activo" and descansa_pagina(conn, canal):
            datos["estado"]["modo"] = "descansando"
        if sin_computadora(canal) and datos["estado"]["modo"] in ("activo", "falta_configurar"):
            datos["estado"]["modo"] = "sin_computadora"
        if datos["estado"]["modo"] == "activo" and canal is PERFIL and sin_trabajar(conn, ahora()):
            datos["estado"]["modo"] = "sin_trabajar"  # §39
        if datos["estado"]["modo"] == "activo" and canal is PERFIL and sin_completados(conn, ahora()):
            datos["estado"]["modo"] = "sin_completados"  # §42
        return pagina(request, "inicio.html", conn, falta_correo=not alertas.correo_configurado(), pasos=pasos,
                      pasos_pendientes=pendientes, aviso_tope=request.query_params.get("tope"),
                      cfg_desborde=config.leer(conn, clave_canal(canal, "desborde")), **datos)

    def _evento_canal(conn: sqlite3.Connection, canal: Canal, tipo: str, detalle: str) -> None:
        conn.execute("INSERT INTO eventos (tipo, detalle, creado_en, plataforma) VALUES (?, ?, ?, ?)",
                     (tipo, detalle, iso(ahora()), canal.plataforma))

    def _a_inicio(canal: Canal, destino: str = "/") -> RedirectResponse:
        """Vuelve a Inicio en el canal del botón (auditoría 7 dic: si otra pestaña había cambiado la vista, el cliente
        pulsaba en el Perfil y volvía a la Página, sin ver el cambio)."""
        r = RedirectResponse(destino, status_code=303)
        r.set_cookie(COOKIE_CANAL, "perfil" if canal is PERFIL else "pagina", max_age=365 * 86400, httponly=True,
                     samesite="strict", secure=con_https())
        return r

    @app.post("/pausar")
    def pausar(request: Request, vista: str = Form(""), conn=Depends(conexion)):
        k = canal_pedido(request, vista)
        config.guardar(conn, clave_canal(k, "orden_pausa"), True)  # el perfil lo ve en su vuelta (bucle._modo)
        return _a_inicio(k)

    @app.post("/apagar")
    def apagar(request: Request, vista: str = Form(""), conn=Depends(conexion)):
        """Apaga el bot del todo: no escribe a nadie y sigue apagado al reiniciar."""
        k = canal_pedido(request, vista)
        if k is PERFIL:
            # El modo de la fila 2 no se toca: lo decide el proceso «perfil», que con `perfil_apagado` no hace nada.
            # (Si se escribiera «apagado» ahí, al encender se quedaría parado: no es un modo que el bucle quite.)
            config.guardar(conn, "perfil_apagado", True)
            with conn:
                _evento_canal(conn, PERFIL, "apagado", "perfil apagado desde el panel")
            return _a_inicio(k)
        config.guardar(conn, "apagado", True)
        with conn:
            conn.execute(f"UPDATE estado_bot SET modo = 'apagado', mensaje = 'Apagado desde el panel' WHERE id = 1 "
                         f"AND modo NOT IN {MODOS_PARADO}")  # un freno o una parada siguen ahí al encender
            conn.execute("INSERT INTO eventos (tipo, detalle, creado_en) VALUES ('apagado', 'apagado desde el panel', ?)",
                         (iso(ahora()),))
        return _a_inicio(k)

    @app.post("/encender")
    def encender(request: Request, vista: str = Form(""), conn=Depends(conexion)):
        k = canal_pedido(request, vista)
        if k is PERFIL:
            config.guardar(conn, "perfil_apagado", False)
            config.guardar(conn, "perfil_orden_pausa", False)
            with conn:
                # Por si alguien dejó «apagado» en la fila 2: el bucle no lo quitaría nunca. Las paradas, intactas.
                conn.execute("UPDATE estado_bot SET modo = 'activo', mensaje = 'Encendiendo' WHERE id = ? "
                             "AND modo = 'apagado'", (PERFIL.fila_estado,))
                _evento_canal(conn, PERFIL, "encendido", "perfil encendido desde el panel")
            return _a_inicio(k)
        config.guardar(conn, "apagado", False)
        config.guardar(conn, "orden_pausa", False)
        with conn:
            conn.execute("UPDATE estado_bot SET ultimo_latido = ? WHERE id = 1", (iso(ahora()),))
            conn.execute(f"UPDATE estado_bot SET modo = 'activo', mensaje = 'Encendiendo' WHERE id = 1 "
                         f"AND modo NOT IN {MODOS_PARADO}")
            conn.execute("INSERT INTO eventos (tipo, detalle, creado_en) VALUES ('encendido', 'encendido desde el panel', ?)",
                         (iso(ahora()),))
        return _a_inicio(k)

    @app.post("/tope")
    def cambiar_tope(request: Request, vista: str = Form(""), tope: str = Form(""), cada: str = Form(""),
                     extra: str = Form(""), entiendo_riesgo: str = Form("")):
        """«Velocidad de respuesta» desde Inicio, como en el bot de TikTok (CONTRATOS §14 y §14.1): máximo al día,
        cada cuánto escribe y extra (desborde). `cada` y `extra` vacíos = no se tocan. Solo Dueño y Soporte (no está
        en RUTAS_EQUIPO). Las opciones en rojo, solo con «Entiendo el riesgo» al pasar a ellas; si algo no vale o
        falta la casilla, no se guarda nada."""
        k = canal_pedido(request, vista)
        clave_tope = clave_canal(k, "tope_diario_dm")
        clave_cada = clave_canal(k, "cada_dm")
        clave_extra = clave_canal(k, "tope_diario_desborde")
        clave_desborde = clave_canal(k, "desborde")
        opciones, recomendado = config.TOPES_DIA[clave_tope]
        cadas, _, cadas_rojas = config.CADAS[clave_cada]
        extras, extra_recomendado = config.EXTRAS[clave_extra]
        volver = "/?tope={}#tope-dia"

        def numero(texto: str, vacio: int | None = -1) -> int | None:
            if not texto.strip():
                return vacio
            try:
                return int(texto.strip())
            except ValueError:
                return -1

        valor, v_cada, v_extra = numero(tope), numero(cada, None), numero(extra, None)
        if valor not in opciones or (v_cada is not None and v_cada not in cadas) \
                or (v_extra is not None and v_extra not in extras):
            return _a_inicio(k, volver.format("no_vale"))
        conn = db.conectar(hilos=True)
        try:
            antes = config.leer(conn, clave_tope)
            cada_antes = config.leer(conn, clave_cada)
            extra_antes = config.leer(conn, clave_extra) if config.leer(conn, clave_desborde) else 0
            nuevo_rojo = ((valor > recomendado and valor != antes)
                          or (v_cada is not None and v_cada in cadas_rojas and v_cada != cada_antes)
                          or (v_extra is not None and v_extra > extra_recomendado and v_extra != extra_antes))
            if nuevo_rojo and entiendo_riesgo != "1":
                return _a_inicio(k, volver.format("riesgo"))
            # El middleware apunta «antes → después» en Administración.
            if valor != antes:
                config.guardar(conn, clave_tope, valor)
            if v_cada is not None and v_cada != cada_antes:
                config.guardar(conn, clave_cada, v_cada)
            if v_extra is not None and v_extra != extra_antes:
                if v_extra == 0:
                    config.guardar(conn, clave_desborde, False)  # apagado: su tope se queda como estaba
                else:
                    config.guardar(conn, clave_extra, v_extra)
                    config.guardar(conn, clave_desborde, True)
        finally:
            conn.close()
        return _a_inicio(k, volver.format("ok"))

    @app.post("/reanudar")
    def reanudar(request: Request, vista: str = Form(""), conn=Depends(conexion)):
        k = canal_pedido(request, vista)
        if k is PERFIL:
            from bot.perfil import freno as freno_perfil

            config.guardar(conn, "perfil_orden_pausa", False)
            modo = conn.execute("SELECT modo FROM estado_bot WHERE id = ?", (PERFIL.fila_estado,)).fetchone()[0]
            # Solo las paradas que quita una persona (sesión cerrada, verificación…). «frenado» acaba solo: Reanudar no
            # se salta la espera que pidió Facebook.
            if modo in freno_perfil.MODOS_PERSONA:
                freno_perfil.reanudar(conn, ahora())
            return _a_inicio(k)
        config.guardar(conn, "orden_pausa", False)
        modo = conn.execute("SELECT modo FROM estado_bot WHERE id = 1").fetchone()[0]
        if modo in MODOS_PERSONA:
            Freno(conn).reanudar_manual(ahora())
        return _a_inicio(k)

    # ------------------------------------------------------------ selector de canal (P5)

    @app.post("/ver")
    def elegir_canal(vista: str = Form(""), volver: str = Form("/")):
        """Selector «Página · Perfil». Se guarda en una cookie de este navegador (no en el usuario): cada persona ve
        el canal que eligió. Todos los roles pueden cambiarlo."""
        valor = vista if vista in CANALES_PANEL else "pagina"
        destino = volver if RE_VOLVER.fullmatch(volver or "") else "/"
        r = RedirectResponse(destino, status_code=303)
        r.set_cookie(COOKIE_CANAL, valor, max_age=365 * 86400, httponly=True, samesite="strict", secure=con_https())
        return r

    # ------------------------------------------------------------ conexión con la Página (dueño y soporte)

    def ver_conexion_(request: Request, conn: sqlite3.Connection, codigo: int = 200, **extra) -> HTMLResponse:
        secretos = config.cargar_secretos()
        avisos = conn.execute("SELECT * FROM avisos_meta ORDER BY id DESC LIMIT 20").fetchall()
        dominio_ = dominio()
        modo = (conn.execute("SELECT modo FROM estado_bot WHERE id = 1").fetchone() or [""])[0]
        tunel_ = None if dominio_ else estado_tunel(conn)  # sin dominio (sin VPS): Meta llega por el túnel
        base = f"https://{dominio_}" if dominio_ else (tunel_["url"] if tunel_ else "")
        datos = {"conectada": pagina_conectada(), "page_id": secretos.get("META_PAGE_ID") or "",
                 "token_fin": _ultimos4(secretos.get("META_PAGE_TOKEN")),
                 "secreto_fin": _ultimos4(secretos.get("META_APP_SECRET")),
                 "app_id": secretos.get("META_APP_ID") or "",
                 "verify_token": secretos.get("META_VERIFY_TOKEN") or "",
                 "graph_version": secretos.get("GRAPH_VERSION") or config.GRAPH_VERSION_POR_DEFECTO,
                 "callback": f"{base}/webhook" if base else "", "dominio": dominio_, "tunel": tunel_,
                 "legales": [(n, f"{base}{r}") for n, r in (("Privacidad", "/privacidad"), ("Términos", "/terminos"),
                                                           ("Borrado de datos", "/borrado-datos"))] if base else [],
                 "avisos": avisos, "token": ultimo_token(conn, ahora()), "modo": modo,
                 "app_lista": bool(secretos.get("META_APP_ID") and secretos.get("META_APP_SECRET")),
                 "redirect_uri": uri_vuelta(request), "elegir": None, "elegir_s": "",
                 "resultado": None, "error": None, **extra}
        return pagina(request, "conexion.html", conn, codigo=codigo, **datos)

    def estado_tunel(conn: sqlite3.Connection) -> dict:
        """Lo que apunta `python -m bot tunel` (bot.tunel): dirección actual, última señal y si Meta ya la tiene."""
        from bot import tunel

        e = tunel.leer_estado(conn)
        url = e.get(tunel.URL) or ""
        latido = e.get(tunel.LATIDO)
        momento = ahora()
        sin_senal = not latido or (momento - _fecha(latido)).total_seconds() > MIN_SIN_SENAL * 60
        return {"url": url, "latido": latido, "hace": _hace(latido, momento) if latido else "",
                "sin_senal": sin_senal, "usado": bool(latido), "modo": e.get(tunel.MODO) or "",
                "rapido": not url or url.endswith(".trycloudflare.com"), "aviso": e.get(tunel.AVISO) or "",
                "meta_al_dia": bool(url) and e.get(tunel.META_URL) == url, "meta_en": e.get(tunel.META_EN),
                "meta_error": e.get(tunel.META_ERROR) or ""}

    @app.get("/conexion", response_class=HTMLResponse)
    def ver_conexion(request: Request, conn=Depends(conexion)):
        return ver_conexion_(request, conn)

    def _evento(conn: sqlite3.Connection, tipo: str, detalle: str) -> None:
        with conn:
            conn.execute("INSERT INTO eventos (tipo, detalle, creado_en) VALUES (?, ?, ?)",
                         (tipo, detalle[:500], iso(ahora())))

    def comprobar_token_(conn: sqlite3.Connection) -> tuple[bool, str]:
        """Pregunta a Meta de quién es el token (GET /me). (bueno, texto para la persona). Lo apunta en eventos
        (token_ok / token_error): Inicio enseña el último resultado."""
        from bot import graph

        page_id = config.cargar_secretos().get("META_PAGE_ID") or ""
        try:
            yo = graph.desde_entorno().comprobar_token()
        except Exception as e:  # noqa: BLE001 — GraphError, ErrorRed o lo que sea: se explica, nunca un 500
            texto = _explicar_error_graph(e)
            _evento(conn, "token_error", texto)
            return False, texto
        nombre, ident = str(yo.get("name") or "").strip(), str(yo.get("id") or "").strip()
        if page_id and ident and ident != page_id:
            texto = (f"El token es de «{nombre or ident}» ({ident}), no de la Página {page_id}. "
                     "Pega el token de la Página (no el de tu usuario) o corrige el Page ID.")
            _evento(conn, "token_error", texto)
            return False, texto
        texto = f"Token correcto: Página «{nombre or '(sin nombre)'}»" + (f" ({ident})" if ident else "") + "."
        _evento(conn, "token_ok", texto)
        return True, texto

    @app.post("/conexion", response_class=HTMLResponse)
    def guardar_conexion(request: Request, page_id: str = Form(""), page_token: str = Form(""),
                         app_secret: str = Form(""), verify_token: str = Form(""), app_id: str = Form(""),
                         conn=Depends(conexion)):
        """Guarda los datos de Meta en el .env. Un campo secreto vacío = se deja el que había (nunca se enseñan).
        Si se pega un token nuevo, se comprueba; si es bueno y el bot estaba parado por el token, sigue (CONTRATOS §5)."""
        page_id, page_token = page_id.strip(), "".join(page_token.split())
        app_secret, verify_token, app_id = app_secret.strip(), verify_token.strip(), app_id.strip()
        actuales = config.cargar_secretos()
        if page_id and not page_id.isdigit():
            return ver_conexion_(request, conn, codigo=400, error="El Page ID son solo números (lo ves en la "
                                 "Página › Información, o en la app de Meta).")
        if app_id and not (app_id.isascii() and app_id.isdigit() and len(app_id) <= 30):
            return ver_conexion_(request, conn, codigo=400, error="El App ID son solo números (lo ves en la app de "
                                 "Meta › Configuración › Básica).")
        if verify_token and not RE_VERIFY.fullmatch(verify_token):
            return ver_conexion_(request, conn, codigo=400, error="El verify token solo puede llevar letras, números, "
                                 "guion y guion bajo (de 8 a 100).")
        cambios = {}
        if page_id and page_id != actuales.get("META_PAGE_ID"):
            cambios["META_PAGE_ID"] = page_id
        if page_token:
            cambios["META_PAGE_TOKEN"] = page_token
        if app_secret:
            cambios["META_APP_SECRET"] = app_secret
        if app_id and app_id != actuales.get("META_APP_ID"):
            cambios["META_APP_ID"] = app_id
        if verify_token:
            cambios["META_VERIFY_TOKEN"] = verify_token
        elif not actuales.get("META_VERIFY_TOKEN"):
            cambios["META_VERIFY_TOKEN"] = secrets.token_urlsafe(24)  # uno al azar, para copiarlo en Meta
        if not (page_id or page_token or app_secret or verify_token or app_id):
            # Auditoría 7 dic: con todo vacío se guardaba solo un verify token al azar y salía «Guardado.».
            return ver_conexion_(request, conn, codigo=400, error="No escribiste ningún dato, así que no se guardó "
                                 "nada. Lo más fácil es «Conectar con Facebook», arriba.")
        if not cambios:
            return ver_conexion_(request, conn, resultado="No había nada nuevo que guardar.")
        try:
            config.guardar_secretos(cambios)
        except ValueError as e:
            return ver_conexion_(request, conn, codigo=400, error=f"No se ha guardado: {e}")
        _evento(conn, "conexion_guardada", "datos de la Página guardados: " + ", ".join(sorted(cambios)))
        resultado = "Guardado."
        if "META_PAGE_TOKEN" in cambios or "META_PAGE_ID" in cambios:
            bueno, texto = comprobar_token_(conn)
            if not bueno:
                return ver_conexion_(request, conn, codigo=400, error=f"Guardado, pero el token no funciona: {texto}")
            resultado = f"Guardado. {texto}"
            modo = (conn.execute("SELECT modo FROM estado_bot WHERE id = 1").fetchone() or [""])[0]
            if modo == "token_invalido":
                config.guardar(conn, "orden_pausa", False)
                Freno(conn).reanudar_manual(ahora())
                resultado += " El bot estaba parado por el token y ya sigue trabajando."
        despues = config.cargar_secretos()
        faltan = [n for c, n in (("META_PAGE_ID", "el Page ID"), ("META_PAGE_TOKEN", "el token de la Página"))
                  if not despues.get(c)]
        if faltan:
            resultado += (" Falta todavía " + " y ".join(faltan) + " para que la Página funcione.")
        return ver_conexion_(request, conn, resultado=resultado)

    @app.post("/conexion/comprobar", response_class=HTMLResponse)
    def comprobar_conexion(request: Request, conn=Depends(conexion)):
        bueno, texto = comprobar_token_(conn)
        if bueno:
            return ver_conexion_(request, conn, resultado=texto)
        return ver_conexion_(request, conn, codigo=400, error=texto)

    @app.post("/conexion/suscribir", response_class=HTMLResponse)
    def suscribir_conexion(request: Request, conn=Depends(conexion)):
        """Pide a Meta que mande a este webhook los avisos de la Página (comentarios y mensajes)."""
        from bot import graph

        try:
            respuesta = graph.desde_entorno().suscribir_pagina()
        except Exception as e:  # noqa: BLE001
            texto = _explicar_error_graph(e)
            _evento(conn, "webhook_error", "no se pudo suscribir la Página: " + texto)
            return ver_conexion_(request, conn, codigo=400, error=f"No se pudo suscribir la Página: {texto}")
        if isinstance(respuesta, dict) and respuesta.get("success") is False:
            _evento(conn, "webhook_error", "Meta no confirmó la suscripción")
            return ver_conexion_(request, conn, codigo=400, error="Meta no confirmó la suscripción. Revisa que el "
                                 "token sea de la Página y tenga el permiso pages_manage_metadata.")
        _evento(conn, "webhook_suscrito", "Página suscrita al webhook (comentarios y mensajes)")
        return ver_conexion_(request, conn, resultado="Página suscrita: Meta mandará aquí los comentarios y los "
                             "mensajes. Comenta en una publicación de prueba y mira «Últimos avisos de Meta».")

    # ------------------------------------------------------------ «Conectar con Facebook» (CONTRATOS §7.1)
    # Pensado para el cliente con una Página de creador: entra con su usuario, elige la Página y listo. Nada de Page ID
    # ni tokens a mano. Las Páginas (con sus tokens) viven solo en memoria, 15 min, atadas a quien empezó.

    conectando: dict[str, dict] = {}
    VIGENCIA_CONECTAR = timedelta(minutes=15)

    def _vigentes() -> None:
        momento = ahora()
        for clave in [k for k, v in conectando.items() if v["expira"] < momento]:
            conectando.pop(clave, None)
        while len(conectando) > 20:  # nunca crece sin límite
            conectando.pop(next(iter(conectando)))

    def _nuevo_intento(usuario_id: int, redirect_uri: str = "") -> str:
        _vigentes()
        s = secrets.token_urlsafe(24)
        conectando[s] = {"usuario": usuario_id, "expira": ahora() + VIGENCIA_CONECTAR, "uri": redirect_uri,
                         "paginas": None, "error": None, "usado": False}
        return s

    def uri_vuelta(request: Request) -> str:
        """Adónde vuelve el diálogo de Facebook. Con dominio, el de internet (HTTPS); sin él, la dirección con la
        que se abrió el panel en esta computadora (http://127.0.0.1:8766)."""
        if dominio():
            return f"https://{dominio()}/conexion/facebook/vuelta"
        return f"{request.url.scheme}://{request.url.netloc}/conexion/facebook/vuelta"

    def _version() -> str:
        from bot import graph

        return config.cargar_secretos().get("GRAPH_VERSION") or graph.VERSION_POR_DEFECTO

    def _texto_error_conectar(e: Exception) -> str:
        from bot import graph

        if isinstance(e, graph.GraphError) and e.code == 190:
            return "Facebook no aceptó el inicio de sesión (el token o el código no valen o caducaron). Vuelve a pulsar «Conectar con Facebook»."
        return _explicar_error_graph(e)

    def _cargar_paginas(intento: dict, token_usuario: str) -> None:
        """Token de usuario → de larga duración → sus Páginas. Lo que salga (Páginas o error) queda en el intento."""
        from bot import graph

        secretos = config.cargar_secretos()
        try:
            largo = graph.token_largo(secretos.get("META_APP_ID") or "", secretos.get("META_APP_SECRET") or "",
                                      token_usuario, _version())
            intento["paginas"] = graph.paginas_del_usuario(largo, _version())
        except Exception as e:  # noqa: BLE001 — se explica a la persona, nunca un 500
            intento["error"] = _texto_error_conectar(e)

    def _intento_de(request: Request, s: str) -> dict | None:
        _vigentes()
        intento = conectando.get(s or "")
        return intento if intento and intento["usuario"] == request.state.usuario.id else None

    @app.get("/conexion/facebook")
    def conectar_facebook(request: Request, conn=Depends(conexion)):
        from bot import graph

        solo_admin(request)
        secretos = config.cargar_secretos()
        if not (secretos.get("META_APP_ID") and secretos.get("META_APP_SECRET")):
            return ver_conexion_(request, conn, codigo=400, error="Falta configurar la app de Meta (App ID y clave "
                                 "secreta). Lo hace soporte una sola vez, abajo en «Otras formas».")
        uri = uri_vuelta(request)
        s = _nuevo_intento(request.state.usuario.id, uri)
        return RedirectResponse(graph.url_dialogo(secretos.get("META_APP_ID") or "", uri, s, _version()), status_code=303)

    @app.get("/conexion/facebook/vuelta", response_class=HTMLResponse)
    def vuelta_facebook(state: str = "", code: str = "", error: str = ""):
        """Pública (la cookie no llega desde facebook.com). Sin un `state` vigente no hace nada."""
        from bot import graph

        _vigentes()
        intento = conectando.get(state)
        if not intento or intento["usado"]:
            return HTMLResponse("Este enlace ya no vale. Vuelve al panel y pulsa otra vez «Conectar con Facebook».",
                                status_code=400)
        intento["usado"] = True
        secretos = config.cargar_secretos()
        if error or not code:
            intento["error"] = ("Has cancelado el inicio de sesión o no diste los permisos. Para conectar la Página "
                                "hay que aceptarlos todos.")
        else:
            try:
                corto = graph.token_por_codigo(secretos.get("META_APP_ID") or "", secretos.get("META_APP_SECRET") or "",
                                               intento["uri"], code, _version())
                _cargar_paginas(intento, corto)
            except Exception as e:  # noqa: BLE001
                intento["error"] = _texto_error_conectar(e)
        destino = f"/conexion/facebook/elegir?s={state}"
        # Navegación desde una página del propio panel: así sí va la cookie de sesión (SameSite=strict).
        return HTMLResponse(
            f'<!doctype html><html lang="es"><head><meta charset="utf-8"><meta http-equiv="refresh" content="0;url={destino}">'
            f'<title>Volviendo al panel…</title></head><body><p>Volviendo al panel… '
            f'<a href="{destino}">Continuar</a></p></body></html>')

    @app.post("/conexion/token-usuario", response_class=HTMLResponse)
    def token_usuario(request: Request, token: str = Form(""), conn=Depends(conexion)):
        solo_admin(request)
        token = "".join(token.split())
        if not token:
            return ver_conexion_(request, conn, codigo=400, error="Pega el token de usuario.")
        s = _nuevo_intento(request.state.usuario.id)
        intento = conectando[s]
        intento["usado"] = True
        _cargar_paginas(intento, token)
        return RedirectResponse(f"/conexion/facebook/elegir?s={s}", status_code=303)

    @app.get("/conexion/facebook/elegir", response_class=HTMLResponse)
    def elegir_pagina(request: Request, s: str = "", conn=Depends(conexion)):
        solo_admin(request)
        intento = _intento_de(request, s)
        if intento is None:
            return ver_conexion_(request, conn, codigo=400, error="Pasó demasiado tiempo. Pulsa otra vez «Conectar "
                                 "con Facebook».")
        if intento["error"]:
            conectando.pop(s, None)
            return ver_conexion_(request, conn, codigo=400, error=intento["error"])
        if not intento["paginas"]:
            conectando.pop(s, None)
            return ver_conexion_(request, conn, codigo=400, error=(
                "Facebook no devolvió ninguna Página. Entra con el usuario personal que administra la Página (no "
                "cambies a la Página) y, al dar permisos, deja marcada la Página. Si es de creador, ese usuario "
                "necesita «acceso a Facebook con control total» (Página › Configuración › Acceso a la Página)."))
        paginas = [{k: v for k, v in p.items() if k != "token"} for p in intento["paginas"]]
        return ver_conexion_(request, conn, elegir=paginas, elegir_s=s)

    @app.post("/conexion/facebook/usar", response_class=HTMLResponse)
    def usar_pagina(request: Request, s: str = Form(""), page_id: str = Form(""), conn=Depends(conexion)):
        from bot import graph

        solo_admin(request)
        intento = _intento_de(request, s)
        elegida = next((p for p in (intento or {}).get("paginas") or [] if p["id"] == page_id), None)
        if elegida is None:
            return ver_conexion_(request, conn, codigo=400, error="Pasó demasiado tiempo o esa Página no estaba en "
                                 "la lista. Pulsa otra vez «Conectar con Facebook».")
        conectando.pop(s, None)
        cambios = {"META_PAGE_ID": elegida["id"], "META_PAGE_TOKEN": elegida["token"]}
        if not config.cargar_secretos().get("META_VERIFY_TOKEN"):
            cambios["META_VERIFY_TOKEN"] = secrets.token_urlsafe(24)
        config.guardar_secretos(cambios)
        _evento(conn, "conexion_guardada", f"Página elegida con «Conectar con Facebook»: {elegida['id']}")
        bueno, texto = comprobar_token_(conn)
        if not bueno:
            return ver_conexion_(request, conn, codigo=400, error=f"Guardada, pero el token no funciona: {texto}")
        try:
            respuesta = graph.desde_entorno().suscribir_pagina()
            suscrita = not (isinstance(respuesta, dict) and respuesta.get("success") is False)
            aviso_suscripcion = "" if suscrita else "Meta no confirmó la suscripción"
        except Exception as e:  # noqa: BLE001
            suscrita, aviso_suscripcion = False, _explicar_error_graph(e)
        if suscrita:
            _evento(conn, "webhook_suscrito", "Página suscrita al webhook (comentarios y mensajes)")
        else:
            _evento(conn, "webhook_error", "no se pudo suscribir la Página: " + aviso_suscripcion)
        resultado = f"Conectada: «{elegida['nombre']}». "
        resultado += ("Ya recibe los comentarios y los mensajes." if suscrita else
                      f"Pero no se pudo suscribir al webhook ({aviso_suscripcion}). Pulsa «Suscribir la Página al webhook».")
        if elegida["faltan"]:
            resultado += (" Ojo: a tu usuario le faltan permisos en la Página (" + ", ".join(elegida["faltan"]) +
                          "): dale «control total» en Configuración › Acceso a la Página.")
        modo = (conn.execute("SELECT modo FROM estado_bot WHERE id = 1").fetchone() or [""])[0]
        if modo == "token_invalido":
            config.guardar(conn, "orden_pausa", False)
            Freno(conn).reanudar_manual(ahora())
            resultado += " El bot estaba parado por el token y ya sigue trabajando."
        if not suscrita:
            return ver_conexion_(request, conn, codigo=400, error=resultado)
        return ver_conexion_(request, conn, resultado=resultado)

    # ------------------------------------------------------------ textos

    @app.get("/textos", response_class=HTMLResponse)
    def ver_textos(request: Request, error: str = "", conn=Depends(conexion)):
        landing = config.leer(conn, "landing") or "https://tu-landing.com"
        utm = config.leer(conn, "utm")
        palabra = (config.leer(conn, "palabras_clave") or [textos.PALABRA_DE_FABRICA])[0]
        grupos = {}
        for tipo, titulo in TIPOS_TEXTO.items():
            filas = []
            for t in conn.execute("SELECT * FROM textos WHERE tipo = ? ORDER BY id", (tipo,)):
                medio = "comentario" if tipo in textos.PUBLICOS else "dm"
                url = textos.landing_con_utm(landing, utm, post_id="123456789_987654321", medio=medio)
                try:
                    vista = textos.rellenar(t["contenido"], nombre="María", landing=url, palabra=palabra)
                except textos.SinLanding:
                    vista = "(falta el enlace de tu página en Ajustes)"
                aviso = "Este mensaje privado no lleva {landing}." if tipo == "dm" and "{landing}" not in t["contenido"] else None
                if textos.numero_en_publico(tipo, t["contenido"]):
                    aviso = "Parece llevar un número de teléfono: el bot nunca lo publicará en un comentario."
                filas.append({"t": t, "vista": vista, "aviso": aviso,
                              "vista_sin_nombre": textos.rellenar(t["contenido"], "", url, palabra)})
            grupos[tipo] = {"titulo": titulo, "filas": filas, "activos": sum(f["t"]["activo"] for f in filas),
                            "necesario": tipo in TEXTOS_NECESARIOS, "privado": tipo not in textos.PUBLICOS}
        return pagina(request, "textos.html", conn, grupos=grupos, error=error)

    def _numero_en_publico(tipo: str, contenido: str) -> bool:
        return textos.numero_en_publico(tipo, contenido)

    def _sin_cr(contenido: str) -> str:
        """El navegador manda cada salto de línea como CR+LF: se guarda solo LF (un CR tecleado sería Intro)."""
        return contenido.replace("\r\n", "\n").replace("\r", "\n").strip()

    def _dm_sin_landing(tipo: str, contenido: str, activo: bool) -> bool:
        """CONTRATOS §17, punto 2: con la computadora del perfil vinculada, un «Mensaje privado» activo tiene que
        llevar {landing} (sin él, el perfil no lo manda)."""
        from bot.perfil import vinculo

        return tipo == "dm" and activo and "{landing}" not in contenido and vinculo.vinculada()

    @app.post("/textos/nuevo")
    def nuevo_texto(tipo: str = Form(...), contenido: str = Form(...), conn=Depends(conexion)):
        if tipo in TIPOS_TEXTO and contenido.strip():
            if _numero_en_publico(tipo, contenido):  # D44
                return RedirectResponse(f"/textos?error=numero#grupo-{tipo}", status_code=303)
            if _dm_sin_landing(tipo, contenido, True):
                return RedirectResponse(f"/textos?error=landing#grupo-{tipo}", status_code=303)
            with conn:
                conn.execute("INSERT INTO textos (tipo, contenido) VALUES (?, ?)", (tipo, _sin_cr(contenido)))
        return RedirectResponse(f"/textos#grupo-{tipo}", status_code=303)

    @app.post("/textos/{texto_id}")
    def editar_texto(texto_id: int, contenido: str = Form(...), activo: str = Form("0"), conn=Depends(conexion)):
        fila = conn.execute("SELECT tipo FROM textos WHERE id = ?", (texto_id,)).fetchone()
        tipo = fila["tipo"] if fila else ""
        if not contenido.strip():
            return RedirectResponse(f"/textos?error=vacio#grupo-{tipo}" if tipo else "/textos?error=vacio",
                                    status_code=303)
        if contenido.strip():
            if _numero_en_publico(tipo, contenido):  # D44
                return RedirectResponse(f"/textos?error=numero#grupo-{tipo}", status_code=303)
            if _dm_sin_landing(tipo, contenido, activo == "1"):
                return RedirectResponse(f"/textos?error=landing#grupo-{tipo}", status_code=303)
            with conn:
                conn.execute("UPDATE textos SET contenido = ?, activo = ? WHERE id = ?",
                             (_sin_cr(contenido), 1 if activo == "1" else 0, texto_id))
        return RedirectResponse(f"/textos?hecho=guardado#grupo-{tipo}" if tipo else "/textos?hecho=guardado",
                                status_code=303)

    # ------------------------------------------------------------ ajustes

    def ver_ajustes_(request: Request, conn: sqlite3.Connection, cfg: dict, codigo: int = 200,
                     canal: Canal = PAGINA, **extra) -> HTMLResponse:
        landing = cfg.get("landing") or "https://tu-landing.com"
        try:
            ejemplo = textos.landing_con_utm(landing, cfg.get("utm") or {}, post_id="123456789_987654321", medio="dm")
        except (ValueError, TypeError):
            ejemplo = landing
        datos = {"error": None, "guardado": False, "aviso": None,
                 "ghl_clave": bool((config.cargar_secretos().get("GHL_TOKEN") or "").strip()), **extra}
        if canal is PERFIL:
            datos["calentamiento"] = calentamiento(conn, ahora())
        return pagina(request, "ajustes.html", conn, codigo=codigo, canal_forzado=canal, cfg=cfg, ejemplo_utm=ejemplo,
                      topes_perfil=config.OPCIONES["perfil_tope_diario_dm"], topes_riesgo=TOPES_PERFIL_RIESGO,
                      tope_recomendado_perfil=config.TOPES_DIA["perfil_tope_diario_dm"][1],
                      topes_dia_pagina=config.TOPES_DIA["tope_diario_dm"],
                      **datos)

    @app.get("/ajustes", response_class=HTMLResponse)
    def ver_ajustes(request: Request, conn=Depends(conexion)):
        # ?vista=pagina|perfil manda sobre la cookie (auditoría 7 dic: el paso «landing» del Perfil lleva aquí).
        canal = CANALES_PANEL.get(request.query_params.get("vista", "")) or canal_de(request)
        return ver_ajustes_(request, conn, config.leer_todo(conn), canal=canal)

    def compartidos_del_form(form, cfg: dict) -> dict:
        """Ajustes compartidos por la Página y el perfil (CONTRATOS §19): enlace, UTM, palabras clave, quién se salta y
        leads. Un campo que no viene en el formulario se queda como estaba."""
        utm = dict(cfg.get("utm") or {})
        utm["utm_source"] = str(form.get("utm_source", utm.get("utm_source", "facebook"))).strip() or "facebook"
        utm["utm_campaign"] = str(form.get("utm_campaign", utm.get("utm_campaign", ""))).strip()
        return {
            "landing": str(form.get("landing", cfg["landing"])).strip(),
            "utm": utm,
            "palabras_ofensivas": _lineas(str(form.get("palabras_ofensivas", "\n".join(cfg["palabras_ofensivas"])))),
            "cuentas_equipo": _lineas(str(form.get("cuentas_equipo", "\n".join(cfg["cuentas_equipo"])))),
            "emails_leads": _lineas(str(form.get("emails_leads", "\n".join(cfg["emails_leads"])))),
            "webhook_leads": str(form.get("webhook_leads", cfg["webhook_leads"])).strip(),
            "ghl_location_id": str(form.get("ghl_location_id", cfg["ghl_location_id"])).strip(),
            "palabras_clave": _lineas(str(form.get("palabras_clave", "\n".join(cfg["palabras_clave"])))),
        }

    def validar_compartidos(nuevos: dict) -> None:
        """Lanza ValueError con el texto para la persona si un ajuste compartido no vale."""
        if nuevos["landing"] and not re.match(r"^https?://[^\s/]+\.[^\s]+$", nuevos["landing"]):
            raise ValueError("el enlace de tu página tiene que ser completo, por ejemplo https://academia.com/clase.")
        for clave in ("utm_source", "utm_campaign"):
            if not RE_UTM.fullmatch(nuevos["utm"][clave]):
                raise ValueError(f"«{nuevos['utm'][clave]}» no vale para {clave}: solo letras, números, guion, guion "
                                 "bajo y punto (sin espacios), hasta 60.")
        for correo in nuevos["emails_leads"]:
            if not RE_EMAIL.match(correo):
                raise ValueError(f"«{correo}» no parece un correo válido (correos para los leads).")

    def clave_ghl_del_form(form, location: str) -> str | None:
        """La clave de GoHighLevel escrita (CONTRATOS §20): None = se queda la que hay; "" = quitarla. Nunca se enseña
        ni se devuelve en la página: si algo no vale, se pide otra vez. Lanza ValueError con el texto para la persona."""
        if form.get("ghl_quitar") == "1":
            return ""
        clave = str(form.get("ghl_token", "")).strip()
        if not clave:
            return None
        if clave.lower().startswith("bearer "):
            clave = clave[7:].strip()
        if not re.fullmatch(r"[A-Za-z0-9._\-]{10,500}", clave):
            raise ValueError("la clave de GoHighLevel no parece buena: cópiala entera, sin espacios (empieza por "
                             "«pit-»). Vuelve a pegarla.")
        if not location:
            raise ValueError("para conectar GoHighLevel pon también el Location ID. Vuelve a pegar la clave.")
        return clave

    def guardar_clave_ghl(clave: str | None) -> None:
        if clave is not None:
            config.guardar_secretos({"GHL_TOKEN": clave})

    def aviso_acortador(landing: str) -> str | None:
        host = (urlsplit(landing).hostname or "").lower() if landing else ""
        if host.removeprefix("www.") in ACORTADORES:
            return (f"Tu enlace usa un acortador ({host}). Meta suele marcar estos enlaces como sospechosos y puede "
                    "bloquear los mensajes: mejor pon el enlace completo de tu página.")
        return None

    @app.post("/ajustes/perfil", response_class=HTMLResponse)
    async def guardar_ajustes_perfil(request: Request, conn=Depends(conexion)):
        """Ajustes propios del perfil (P5). `perfil_publicaciones` y `perfil_bandeja` no se enseñan: los fijó el dueño
        («activadas» y «todos»). 750 y 1000 al día solo con «Entiendo el riesgo» (respuesta del dueño, 1 dic)."""
        form = await request.form()
        cfg = config.leer_todo(conn)
        desde = str(form.get("descanso_desde", "")).strip()
        hasta = str(form.get("descanso_hasta", "")).strip()
        escrito = {
            "perfil_tope_diario_dm": str(form.get("perfil_tope_diario_dm", cfg["perfil_tope_diario_dm"])).strip(),
            "perfil_desborde": form.get("perfil_desborde") == "1",
            "perfil_tope_diario_desborde": str(form.get("perfil_tope_diario_desborde",
                                                        cfg["perfil_tope_diario_desborde"])).strip(),
            "perfil_modo_prueba": form.get("perfil_modo_prueba") == "1",
            "perfil_usuarios_prueba": _lineas(str(form.get("perfil_usuarios_prueba",
                                                           "\n".join(cfg["perfil_usuarios_prueba"])))),
            "perfil_descanso": f"{desde}-{hasta}" if desde or hasta else cfg["perfil_descanso"],
            "perfil_zona": str(form.get("perfil_zona", cfg["perfil_zona"])).strip(),
            # §38: lo antiguo con palabra clave
            "perfil_antiguos": form.get("perfil_antiguos") == "1",
            "perfil_antiguos_dia": str(form.get("perfil_antiguos_dia", cfg["perfil_antiguos_dia"])).strip(),
            "perfil_palabras_antiguos": _lineas(str(form.get("perfil_palabras_antiguos",
                                                             "\n".join(cfg["perfil_palabras_antiguos"])))),
            **compartidos_del_form(form, cfg),
        }
        riesgo = form.get("entiendo_riesgo") == "1"
        try:
            try:
                tope = int(escrito["perfil_tope_diario_dm"])
            except ValueError:
                tope = -1
            if tope not in config.OPCIONES["perfil_tope_diario_dm"]:
                raise ValueError("elige uno de los botones del máximo de mensajes privados del perfil ("
                                 + ", ".join(map(str, config.OPCIONES["perfil_tope_diario_dm"])) + " al día).")
            # Solo al subir a 750 o 1000: si ya estaba elegido, guardar otros ajustes no vuelve a pedir la casilla.
            if tope in TOPES_PERFIL_RIESGO and tope != cfg["perfil_tope_diario_dm"] and not riesgo:
                raise ValueError(f"para subir el perfil a {tope} mensajes al día marca la casilla «Entiendo el riesgo». "
                                 "Con tantos mensajes a gente que no es tu amiga, Facebook puede bloquear los "
                                 "mensajes del perfil unos días.")
            try:
                desborde = int(escrito["perfil_tope_diario_desborde"] or 0)
            except ValueError:
                raise ValueError("«Máximo de respuestas de desborde al día» tiene que ser un número.") from None
            minimo, maximo = config.RANGOS["perfil_tope_diario_desborde"]
            if not minimo <= desborde <= maximo:
                raise ValueError(f"«Máximo de respuestas de desborde al día» tiene que estar entre {minimo} y {maximo}.")
            if not config._franja_valida(escrito["perfil_descanso"]):
                raise ValueError("el descanso diario necesita una hora de inicio y otra de fin distintas "
                                 "(por ejemplo, de 02:00 a 06:00).")
            if not config._zona_valida(escrito["perfil_zona"]):
                raise ValueError(f"«{escrito['perfil_zona']}» no es una zona horaria conocida. Escríbela como "
                                 "America/Denver o Europe/Madrid.")
            try:
                antiguos_dia = int(escrito["perfil_antiguos_dia"])
            except ValueError:
                raise ValueError("«Máximo de mensajes antiguos al día» tiene que ser un número.") from None
            minimo, maximo = config.RANGOS["perfil_antiguos_dia"]
            if not minimo <= antiguos_dia <= maximo:
                raise ValueError(f"«Máximo de mensajes antiguos al día» tiene que estar entre {minimo} y {maximo}.")
            if motivo := config._motivo_palabras(escrito["perfil_palabras_antiguos"]):
                raise ValueError(f"palabras para lo antiguo: {motivo[:1].lower()}{motivo[1:]}")
            nuevos = {**escrito, "perfil_tope_diario_dm": tope, "perfil_tope_diario_desborde": desborde,
                      "perfil_antiguos_dia": antiguos_dia}
            validar_compartidos(nuevos)
            for clave, valor in nuevos.items():
                config.validar(clave, valor)
            clave_ghl = clave_ghl_del_form(form, nuevos["ghl_location_id"])
        except (ValueError, config.ErrorConfig) as e:
            return ver_ajustes_(request, conn, {**cfg, **escrito}, codigo=400, canal=PERFIL, error=str(e))
        for clave, valor in nuevos.items():
            config.guardar(conn, clave, valor)
        guardar_clave_ghl(clave_ghl)
        if cfg["perfil_modo_prueba"] != nuevos["perfil_modo_prueba"]:
            with conn:
                _evento_canal(conn, PERFIL, "modo_prueba",
                              "modo de prueba del perfil " + ("puesto" if nuevos["perfil_modo_prueba"] else "quitado"))
        return ver_ajustes_(request, conn, config.leer_todo(conn), canal=PERFIL, guardado=True,
                            aviso=aviso_acortador(nuevos["landing"]))

    @app.post("/ajustes", response_class=HTMLResponse)
    async def guardar_ajustes(request: Request, conn=Depends(conexion)):
        form = await request.form()
        cfg = config.leer_todo(conn)
        # Lo que escribió la persona, tal cual: si algo no vale, se le vuelve a enseñar sin perder sus cambios.
        escrito = {
            **compartidos_del_form(form, cfg),
            "tope_diario_dm": form.get("tope_diario_dm", str(cfg["tope_diario_dm"])).strip(),
            "desborde": form.get("desborde") == "1",
            "tope_diario_desborde": form.get("tope_diario_desborde", str(cfg["tope_diario_desborde"])).strip(),
            "emails_alerta": _lineas(form.get("emails_alerta", "\n".join(cfg["emails_alerta"]))),
            "modo_prueba": form.get("modo_prueba") == "1",
            "usuarios_prueba": _lineas(form.get("usuarios_prueba", "\n".join(cfg["usuarios_prueba"]))),
            "me_gusta": form.get("me_gusta") == "1",
            "responder_respuestas": form.get("responder_respuestas") == "1",
            # «Que el bot no se frene» (CONTRATOS §12): descanso de noche de la Página.
            "descanso": cfg["descanso"],
        }
        if "descanso_desde" in form or "descanso_hasta" in form:
            desde_p = str(form.get("descanso_desde", "")).strip()
            hasta_p = str(form.get("descanso_hasta", "")).strip()
            escrito["descanso"] = f"{desde_p}-{hasta_p}" if desde_p or hasta_p else ""
        try:
            def numero(clave: str, que: str, nota: str = "") -> int:
                """Número entre el mínimo y el máximo de config.RANGOS (auditoría 26 nov: sin máximo, un número
                absurdo dejaba al bot sin atender)."""
                minimo, maximo = config.RANGOS[clave]
                try:
                    valor = int(escrito[clave] or 0)
                except ValueError:
                    raise ValueError(f"{que} tiene que ser un número{nota}.")
                if not minimo <= valor <= maximo:
                    raise ValueError(f"{que} tiene que estar entre {minimo} y {maximo}{nota}.")
                return valor

            nuevos = {**escrito,
                      "tope_diario_dm": numero("tope_diario_dm", "«Máximo de mensajes privados al día»"),
                      "tope_diario_desborde": numero("tope_diario_desborde",
                                                     "«Máximo de respuestas de desborde al día»")}
            validar_compartidos(nuevos)
            if nuevos["descanso"] and not config._franja_valida(nuevos["descanso"]):
                raise ValueError("el descanso de noche necesita las dos horas, «desde» y «hasta», y que no sean "
                                 "iguales (o las dos vacías: sin descanso).")
            for clave, valor in nuevos.items():
                config.validar(clave, valor)
            clave_ghl = clave_ghl_del_form(form, nuevos["ghl_location_id"])
        except (ValueError, config.ErrorConfig) as e:
            return ver_ajustes_(request, conn, {**cfg, **escrito}, codigo=400, error=str(e))
        for clave, valor in nuevos.items():
            config.guardar(conn, clave, valor)
        guardar_clave_ghl(clave_ghl)
        if cfg["modo_prueba"] != nuevos["modo_prueba"]:
            # Qué pasa con lo simulado al quitar el modo de prueba lo decide la fase 2 (estado `simulado`, final).
            with conn:
                conn.execute("INSERT INTO eventos (tipo, detalle, creado_en) VALUES ('modo_prueba', ?, ?)",
                             ("modo de prueba " + ("puesto" if nuevos["modo_prueba"] else "quitado"), iso(ahora())))
        return ver_ajustes_(request, conn, config.leer_todo(conn), guardado=True,
                            aviso=aviso_acortador(nuevos["landing"]))

    # ------------------------------------------------------------ correo de alertas

    def datos_correo(conn: sqlite3.Connection) -> dict:
        d = alertas.datos_smtp()
        otro = bool(d["SMTP_HOST"]) and d["SMTP_HOST"] != GMAIL["SMTP_HOST"]
        return {"correo": d["SMTP_USUARIO"] or "", "proveedor": "otro" if otro else "gmail",
                "servidor": d["SMTP_HOST"] if otro else "", "puerto": d["SMTP_PUERTO"] or "587",
                "clave_guardada": bool(d["SMTP_CONTRASENA"]), "configurado": alertas.correo_configurado(),
                "avisar_a": "\n".join(config.leer(conn, "emails_alerta"))}

    @app.get("/correo", response_class=HTMLResponse)
    def ver_correo(request: Request, conn=Depends(conexion)):
        return pagina(request, "correo.html", conn, f=datos_correo(conn), error=None, listo=None)

    @app.post("/correo", response_class=HTMLResponse)
    async def guardar_correo(request: Request, conn=Depends(conexion)):
        form = await request.form()
        f = {**datos_correo(conn), "correo": form.get("correo", "").strip(), "proveedor": form.get("proveedor", "gmail"),
             "servidor": form.get("servidor", "").strip(), "puerto": form.get("puerto", "587").strip(),
             "avisar_a": form.get("avisar_a", "")}
        clave = form.get("clave", "")
        actuales = alertas.datos_smtp()

        def fallo(texto: str) -> HTMLResponse:
            return pagina(request, "correo.html", conn, codigo=400, f=f, error=texto, listo=None, cambiar=True)

        # 27 nov (decisión del usuario, deshace D30): el cliente configura y cambia el correo él mismo, sin clave.
        if not RE_EMAIL.match(f["correo"]):
            return fallo("Escribe el correo completo, por ejemplo alertas.academia@gmail.com.")
        if f["proveedor"] == "gmail":
            clave = re.sub(r"\s+", "", clave)  # Google la enseña en grupos de 4 con espacios
            if clave and len(clave) != 16:
                return fallo("La contraseña de aplicación de Gmail tiene 16 letras. Cópiala otra vez desde Google.")
            servidor = GMAIL
        else:
            if not f["servidor"]:
                return fallo("Escribe el servidor de correo (te lo da tu proveedor, por ejemplo smtp.tuempresa.com).")
            if not (f["puerto"].isascii() and f["puerto"].isdigit()):
                return fallo("El puerto es un número (normalmente 587 o 465).")
            servidor = {"SMTP_HOST": f["servidor"], "SMTP_PUERTO": f["puerto"]}
        if not clave:
            if f["clave_guardada"] and f["correo"] == actuales["SMTP_USUARIO"]:
                clave = actuales["SMTP_CONTRASENA"]
            else:
                return fallo("Escribe la contraseña del correo.")
        avisar_a = _lineas(f["avisar_a"]) or [f["correo"]]
        malos = [x for x in avisar_a if not RE_EMAIL.match(x)]
        if malos:
            return fallo(f"Este correo para avisar no está bien escrito: {malos[0]}")

        datos = {**servidor, "SMTP_USUARIO": f["correo"], "SMTP_CONTRASENA": clave, "SMTP_REMITENTE": f["correo"]}
        problema = alertas.probar_correo(datos, avisar_a)
        if problema:
            return fallo(problema)  # no se guarda nada que no funcione
        try:
            config.guardar_secretos(datos)
        except ValueError:  # un salto de línea (también los raros, como U+2028) partiría el .env
            return fallo("La contraseña o el correo llevan un salto de línea: cópialos otra vez.")
        config.guardar(conn, "emails_alerta", avisar_a)
        alertas.correo_arreglado(conn, ahora())  # correo nuevo y probado: los avisos no esperan por fallos de antes
        return pagina(request, "correo.html", conn, f=datos_correo(conn), error=None, listo=", ".join(avisar_a))

    @app.post("/correo/probar", response_class=HTMLResponse)
    def probar_correo_guardado(request: Request, conn=Depends(conexion)):
        """Vuelve a mandar el correo de prueba con lo ya guardado (sin escribir la contraseña otra vez)."""
        f = datos_correo(conn)
        if not alertas.correo_configurado():
            return pagina(request, "correo.html", conn, codigo=400, f=f, error="Primero configura el correo.", listo=None)
        avisar_a = config.leer(conn, "emails_alerta") or [f["correo"]]
        problema = alertas.probar_correo(alertas.datos_smtp(), avisar_a)
        if problema:
            return pagina(request, "correo.html", conn, codigo=400, f=f, error=problema, listo=None, cambiar=True)
        return pagina(request, "correo.html", conn, f=f, error=None, listo=", ".join(avisar_a))

    # ------------------------------------------------------------ registro

    # §42: `comentado_en` (cuándo comentó la persona, si Facebook lo da) al final: las columnas de antes no se mueven.
    COLUMNAS_REGISTRO = ("id", "post_id", "nombre", "texto", "estado", "motivo", "intentos", "codigo_error",
                         "ultimo_error", "recibido_en", "actualizado_en", "comentado_en")

    def filas_registro(conn: sqlite3.Connection, estado: str | None, limite: int | None = 500,
                       buscar: str = "", canal: Canal = PAGINA) -> list:
        """Filas del Registro (comentarios) del canal, lo más reciente arriba. `buscar`: en el nombre, el comentario
        o el id."""
        sql = (f"SELECT {', '.join('c.' + k for k in COLUMNAS_REGISTRO)}, c.user_id, c.dm_en, p.enlace AS enlace, "
               "c.plataforma FROM comentarios c LEFT JOIN publicaciones p ON p.id = c.post_id")
        params: list = []
        filtro_buscar = ""
        if buscar:
            filtro_buscar = " AND (c.nombre LIKE ? ESCAPE '\\' OR c.texto LIKE ? ESCAPE '\\' OR c.id = ? OR c.user_id = ?)"
            patron = "%" + buscar.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
            params_buscar = [patron, patron, buscar, buscar]
        else:
            params_buscar = []
        params.append(canal.plataforma)
        if estado == PENDIENTES:  # quien aún no ha recibido su mensaje, en el orden en que llegó
            sql += f" WHERE c.plataforma = ? AND c.estado IN {SIN_MENSAJE}{filtro_buscar} ORDER BY c.recibido_en ASC"
            params += params_buscar
        elif estado == ATENDER:  # a quien el bot no pudo escribir: lo más reciente arriba
            # Los mismos 7 días que cuenta Inicio («N personas necesitan atención (últimos 7 días)»).
            sql += (f" WHERE c.plataforma = ? AND {SQL_ATENDER_UNO} AND c.recibido_en >= ?{filtro_buscar} "
                    "ORDER BY c.recibido_en DESC")
            params.append((ahora() - timedelta(days=7)).isoformat(timespec="seconds"))
            params += params_buscar
        else:
            sql += " WHERE c.plataforma = ?"
            if estado:
                sql += " AND c.estado = ?"
                params.append(estado)
            sql += filtro_buscar + " ORDER BY c.recibido_en DESC"
            params += params_buscar
        if limite:
            sql += f" LIMIT {int(limite)}"
        return conn.execute(sql, params).fetchall()

    @app.get("/registro", response_class=HTMLResponse)
    def registro(request: Request, estado: str | None = None, buscar: str = "", conn=Depends(conexion)):
        canal = canal_de(request)
        buscar = buscar.strip()[:100]
        cuentas = {e: n for e, n in conn.execute("SELECT estado, COUNT(*) FROM comentarios WHERE plataforma = ? "
                                                 "GROUP BY estado", (canal.plataforma,))}
        # Todos los estados de CONTRATOS §2, en orden, aunque aún no haya ninguno (y los raros que hubiera, al final).
        estados = [(e, cuentas.get(e, 0)) for e in ESTADOS_COMENTARIO] + \
                  [(e, n) for e, n in sorted(cuentas.items()) if e not in ESTADOS_COMENTARIO]
        cfg = config.leer_todo(conn)
        modo = (conn.execute("SELECT modo FROM estado_bot WHERE id = ?", (canal.fila_estado,)).fetchone() or [""])[0]
        bot = "El perfil" if canal is PERFIL else "El bot"
        parados = MODOS_ESPERA_PERFIL if canal is PERFIL else MODOS_PARADO
        espera = (f"{bot} está en pausa: seguirá cuando pulses «Reanudar»."
                  if cfg[clave_canal(canal, "orden_pausa")] or modo == "pausado" else
                  f"{bot} está apagado: seguirá cuando lo enciendas." if cfg[clave_canal(canal, "apagado")] else
                  f"{bot} está parado o esperando: seguirá cuando vuelva a trabajar." if modo in parados else
                  f"{bot} está en su descanso diario: seguirá al acabar." if modo == "descansando" else "")
        q = request.query_params
        return pagina(request, "registro.html", conn,
                      filas=filas_registro(conn, estado or None, buscar=buscar, canal=canal),
                      estados=estados, filtro=estado or "", buscar=buscar, espera_bot=espera,
                      hecho=q.get("hecho", ""), fallo=q.get("fallo", ""))

    @app.post("/registro/{comment_id}/reintentar")
    def reintentar_comentario(comment_id: str, conn=Depends(conexion)):
        """Solo para «fallido» (CONTRATOS, decisiones tras la fase 1): lo hace el núcleo, procesar.reintentar. Si ya
        tenía el mensaje privado, solo se rehace la respuesta pública: el DM nunca se manda dos veces."""
        from bot import procesar

        fila = conn.execute("SELECT estado, motivo FROM comentarios WHERE id = ?", (comment_id,)).fetchone()
        if not fila:
            return Response("Ese comentario no existe.", status_code=404, media_type="text/plain; charset=utf-8")
        if fila["estado"] == "saltado" and fila["motivo"] == "lote_sospechoso":  # §44.5 a: soltarlo de la cuarentena
            if not procesar.reintentar(conn, comment_id, ahora()):
                return RedirectResponse("/registro?fallo=no-se-pudo", status_code=303)
            return RedirectResponse("/registro?hecho=reintentar", status_code=303)
        if fila["estado"] != "fallido":
            return RedirectResponse("/registro?fallo=no-fallido", status_code=303)
        try:
            hecho = procesar.reintentar(conn, comment_id, ahora())
        except (AttributeError, NotImplementedError):
            log.warning("procesar.reintentar aún no está disponible")
            return RedirectResponse("/registro?estado=fallido&fallo=no-disponible", status_code=303)
        if hecho is False:
            if dm_en_el_aire(conn, comment_id):  # perfil: reenviarlo podría ser un DM doble (procesar.reintentar)
                return RedirectResponse("/registro?estado=fallido&fallo=dm-incierto", status_code=303)
            return RedirectResponse("/registro?estado=fallido&fallo=no-se-pudo", status_code=303)
        return RedirectResponse("/registro?estado=fallido&hecho=reintentar", status_code=303)

    def dm_en_el_aire(conn: sqlite3.Connection, comment_id: str) -> bool:
        """¿Es un fallido de un canal donde reenviar el DM no es seguro (el perfil), con el DM sin confirmar? Lo mismo
        que decide `procesar.reintentar`: ese no se reintenta y el panel dice «míralo en el chat»."""
        from bot import procesar
        from bot.canal import de_plataforma

        c = conn.execute("SELECT estado, motivo, dm_en, plataforma FROM comentarios WHERE id = ?",
                         (comment_id,)).fetchone()
        return bool(c) and c["estado"] == "fallido" and not de_plataforma(c["plataforma"]).reintento_dm_seguro \
            and not c["dm_en"] and c["motivo"] == procesar.DM_INCIERTO

    @app.get("/registro.csv")
    def registro_csv(request: Request, estado: str | None = None, buscar: str = "", conn=Depends(conexion)):
        salida = io.StringIO()
        w = csv.writer(salida, quoting=csv.QUOTE_ALL)  # #31: el «;» no parte celdas
        w.writerow(COLUMNAS_REGISTRO)
        for f in filas_registro(conn, estado or None, limite=None, buscar=buscar.strip()[:100],
                                canal=canal_de(request)):
            w.writerow([_celda(f[k]) for k in COLUMNAS_REGISTRO])
        return Response("\ufeff" + salida.getvalue(), media_type="text/csv; charset=utf-8",
                        headers={"Content-Disposition": 'attachment; filename="registro-bot.csv"'})

    # ------------------------------------------------------------ leads (§17, D38–D39)

    def filas_leads(conn: sqlite3.Connection, filtro: str, limite: int | None = 1000,
                    canal: Canal = PAGINA) -> list[sqlite3.Row]:
        """`limite`: la página enseña los 1000 últimos; el archivo para Excel los lleva todos (limite=None). Solo los
        leads del canal. Una publicación del perfil sin enlace guardado no se inventa (su id lleva «perfil:»)."""
        donde = {"sin_hablar": " AND l.hablado_en IS NULL", "hablados": " AND l.hablado_en IS NOT NULL"}.get(filtro, "")
        return conn.execute(
            "SELECT l.*, COALESCE(p.enlace, CASE WHEN l.post_id IS NOT NULL AND l.post_id NOT LIKE 'perfil:%' "
            "THEN 'https://www.facebook.com/' || l.post_id END) AS publicacion_url FROM leads l "
            "LEFT JOIN publicaciones p ON p.id = l.post_id WHERE l.plataforma = ?" + donde +
            " ORDER BY l.creado_en DESC" + (f" LIMIT {int(limite)}" if limite else ""), (canal.plataforma,)).fetchall()

    @app.get("/leads", response_class=HTMLResponse)
    def ver_leads(request: Request, filtro: str = "", conn=Depends(conexion)):
        from bot import conversacion, leads

        canal = canal_de(request)
        plat = (canal.plataforma,)
        cuentas = {k: conn.execute(sql, plat).fetchone()[0] for k, sql in (
            ("todos", "SELECT COUNT(*) FROM leads WHERE plataforma = ?"),
            ("sin_hablar", "SELECT COUNT(*) FROM leads WHERE plataforma = ? AND hablado_en IS NULL"),
            ("hablados", "SELECT COUNT(*) FROM leads WHERE plataforma = ? AND hablado_en IS NOT NULL"))}
        personas = conn.execute(
            "SELECT k.*, (SELECT MAX(m.creado_en) FROM mensajes m WHERE m.user_id = k.user_id AND m.de = 'persona') "
            "AS ultimo_mensaje FROM contactos k WHERE k.plataforma = ? AND k.humano = 1 AND k.telefono IS NULL "
            "ORDER BY ultimo_mensaje DESC", plat).fetchall()
        etapas = {e: n for e, n in conn.execute("SELECT etapa, COUNT(*) FROM contactos WHERE plataforma = ? "
                                                "GROUP BY etapa", plat)}
        return pagina(request, "leads.html", conn, filas=filas_leads(conn, filtro, canal=canal), filtro=filtro,
                      cuentas=cuentas,
                      personas=personas, etapas=etapas, NOMBRES_ETAPA=conversacion.ETAPAS,
                      legible=leads.telefono_legible, webhook=leads.hay_sistema(conn))

    @app.post("/leads/{lead_id}/hablado")
    def lead_hablado(lead_id: int, vendedor: str = Form(""), conn=Depends(conexion)):
        from bot import leads

        leads.marcar_hablado(conn, lead_id, vendedor, ahora())
        return RedirectResponse("/leads?hecho=hablado", status_code=303)

    @app.post("/leads/persona/{user_id}/devolver")
    def devolver_al_bot(user_id: str, conn=Depends(conexion)):
        """La persona que pasó a manos del equipo vuelve a recibir respuestas automáticas."""
        with conn:
            cur = conn.execute("UPDATE contactos SET humano = 0, humano_motivo = NULL, respuestas_auto = 0 "
                               "WHERE user_id = ?", (user_id,))
        if not cur.rowcount:
            raise HTTPException(status_code=404, detail="Esa persona no existe")
        return RedirectResponse("/leads?hecho=devuelta", status_code=303)

    @app.post("/leads/persona/{user_id}/atendida")
    def persona_atendida(user_id: str, conn=Depends(conexion)):
        """El equipo ya le contestó: sale de la lista (el bot sigue sin contestarle)."""
        with conn:
            cur = conn.execute("UPDATE contactos SET humano_motivo = NULL, humano = 2 WHERE user_id = ?", (user_id,))
        if not cur.rowcount:
            raise HTTPException(status_code=404, detail="Esa persona no existe")
        return RedirectResponse("/leads?hecho=atendida", status_code=303)

    @app.get("/leads.csv")
    def leads_csv(request: Request, filtro: str = "", conn=Depends(conexion)):
        salida = io.StringIO()
        w = csv.writer(salida, quoting=csv.QUOTE_ALL)  # #31: el «;» no parte celdas
        campos = ("creado_en", "usuario", "user_id", "telefono", "publicacion_url", "hablado_en", "vendedor")
        w.writerow(["fecha", "nombre_facebook", "id_facebook", "telefono", "publicacion", "ya_hablado", "vendedor"])
        for f in filas_leads(conn, filtro, limite=None, canal=canal_de(request)):
            w.writerow([_celda(f[k]) for k in campos])
        return Response("\ufeff" + salida.getvalue(), media_type="text/csv; charset=utf-8",
                        headers={"Content-Disposition": 'attachment; filename="leads-bot.csv"'})

    # ------------------------------------------------------------ publicaciones

    @app.get("/publicaciones", response_class=HTMLResponse)
    def publicaciones(request: Request, conn=Depends(conexion)):
        canal = canal_de(request)
        filas = conn.execute(
            "SELECT p.*, COUNT(c.id) AS comentarios, "
            "COALESCE(SUM(c.estado = 'completado'), 0) AS completados, "
            "COALESCE(SUM(c.estado IN ('completado_alt', 'completado_error')), 0) AS alternativos, "
            "COALESCE(SUM(c.estado = 'completado_desborde'), 0) AS desbordes, "
            "COALESCE(SUM(c.estado = 'fallido'), 0) AS fallidos, "
            "COALESCE(SUM(c.estado IN ('pendiente', 'reintentar', 'dm_enviado')), 0) AS en_cola "
            "FROM publicaciones p LEFT JOIN comentarios c ON c.post_id = p.id WHERE p.plataforma = ? "
            "GROUP BY p.id ORDER BY p.primera_vez DESC, p.id DESC LIMIT 500", (canal.plataforma,)
        ).fetchall()
        return pagina(request, "publicaciones.html", conn, filas=filas,
                      hecho=request.query_params.get("hecho", ""))

    @app.post("/publicaciones/{post_id}/activa")
    def publicacion_activa(request: Request, post_id: str, activa: str = Form("1"), vista: str = Form(""),
                           conn=Depends(conexion)):
        """Interruptor: con la publicación desactivada, el bot no atiende sus comentarios nuevos. Solo sobre las
        publicaciones del canal elegido (las del perfil llevan «perfil:» y nacen desactivadas)."""
        k = canal_pedido(request, vista)
        with conn:
            n = conn.execute("UPDATE publicaciones SET activa = ? WHERE id = ? AND plataforma = ?",
                             (1 if activa == "1" else 0, post_id, k.plataforma)).rowcount
        if not n:
            return Response("Esa publicación no existe.", status_code=404, media_type="text/plain; charset=utf-8")
        return RedirectResponse("/publicaciones?hecho=" + ("activada" if activa == "1" else "desactivada"),
                                status_code=303)

    # ------------------------------------------------------------ usuarios (PLAN-PANEL-ADMIN A1)

    def solo_admin(request: Request) -> usuarios.Usuario:
        u = request.state.usuario  # el middleware ya comprobó que es Dueño o Soporte (RUTAS_ADMIN)
        assert u.es_admin
        return u

    def ver_usuarios_(request: Request, conn: sqlite3.Connection, codigo: int = 200, **datos) -> HTMLResponse:
        return pagina(request, "usuarios.html", conn, codigo=codigo, lista=usuarios.todos(conn), roles=usuarios.ROLES,
                      yo=request.state.usuario, min_clave=usuarios.MIN_CLAVE,
                      **{"error": None, "hecho": request.query_params.get("hecho", ""), **datos})

    @app.get("/usuarios", response_class=HTMLResponse)
    def ver_usuarios(request: Request, conn=Depends(conexion)):
        solo_admin(request)
        return ver_usuarios_(request, conn)

    @app.post("/usuarios/nuevo", response_class=HTMLResponse)
    def usuario_nuevo(request: Request, nombre: str = Form(""), rol: str = Form(""), clave: str = Form(""),
                      conn=Depends(conexion)):
        solo_admin(request)
        try:
            u = usuarios.crear(conn, nombre, rol, clave, ahora())
        except usuarios.ErrorUsuario as e:
            return ver_usuarios_(request, conn, codigo=400, error=str(e), escrito={"nombre": nombre, "rol": rol})
        return RedirectResponse(f"/usuarios?hecho=creado-{u.id}", status_code=303)

    # Antes que /usuarios/{uid}, que si no se quedaría con esta ruta.
    @app.post("/usuarios/cerrar-sesiones")
    def cerrar_sesiones(request: Request):
        """Solo el dueño: cambia la clave de las sesiones (PANEL_SESION), así se cierra el panel en todos los
        navegadores, de todos los usuarios (p. ej. si se pierde un portátil con el panel abierto). Las contraseñas no
        cambian. El dueño sigue dentro en este navegador: se le da una sesión nueva."""
        yo = solo_admin(request)
        if yo.rol != "dueno":
            return Response("Solo el dueño de la cuenta puede cerrar todas las sesiones.", status_code=403,
                            media_type="text/plain; charset=utf-8")
        config.guardar_secretos({"PANEL_SESION": secrets.token_hex(32)})
        return abrir_sesion(RedirectResponse("/usuarios?hecho=sesiones", status_code=303), yo)

    @app.post("/usuarios/{uid}", response_class=HTMLResponse)
    def usuario_cambiar(request: Request, uid: int, rol: str = Form(""), clave: str = Form(""), conn=Depends(conexion)):
        solo_admin(request)
        try:
            usuarios.cambiar(conn, uid, rol=rol or None, clave=clave or None)
        except usuarios.ErrorUsuario as e:
            return ver_usuarios_(request, conn, codigo=400, error=str(e))
        return RedirectResponse(f"/usuarios?hecho=cambiado-{uid}", status_code=303)

    @app.post("/usuarios/{uid}/baja", response_class=HTMLResponse)
    def usuario_baja(request: Request, uid: int, conn=Depends(conexion)):
        yo = solo_admin(request)
        try:
            usuarios.dar_de_baja(conn, uid, yo.id)
        except usuarios.ErrorUsuario as e:
            return ver_usuarios_(request, conn, codigo=400, error=str(e))
        return RedirectResponse(f"/usuarios?hecho=baja-{uid}", status_code=303)

    # ------------------------------------------------------------ administración (PLAN-PANEL-ADMIN A3)

    def _filtros(request: Request) -> dict:
        q = request.query_params
        try:
            dias = min(max(int(q.get("dias", "7")), 1), 180)
        except ValueError:
            dias = 7
        return {"origen": q.get("origen", "") if q.get("origen", "") in ("", "panel", "bot") else "",
                "nivel": q.get("nivel", "") if q.get("nivel", "") in admin.NIVELES else "",
                "quien": q.get("quien", "")[:40], "buscar": q.get("buscar", "")[:100], "dias": dias}

    @app.get("/admin", response_class=HTMLResponse)
    def ver_admin(request: Request, ver: str = "linea", conn=Depends(conexion)):
        solo_admin(request)
        ver = ver if ver in admin.PESTANAS else "linea"
        momento, f = ahora(), _filtros(request)
        datos: dict = {"ver": ver, "pestanas": admin.PESTANAS, "f": f, "niveles": admin.NIVELES,
                       "tono_nivel": admin.TONO_NIVEL, "salud": admin.salud(conn, momento), "nombres_rol": usuarios.ROLES}
        if ver == "linea":
            datos.update(filas=admin.linea(conn, momento, **f), quienes=admin.quienes(conn))
        elif ver == "errores":
            datos.update(de_eventos=admin.errores_de_eventos(conn, momento, f["dias"]),
                         de_logs=admin.errores_de_logs(admin.carpeta_logs(), momento, f["dias"]),
                         finales=admin.finales_de_errores(admin.carpeta_logs()))
        elif ver == "meta":
            datos.update(avisos=admin.avisos_meta(conn, momento, max(f["dias"], 30)))
        elif ver == "accesos":
            datos.update(accesos=admin.accesos(conn, momento, max(f["dias"], 30)), lista=usuarios.todos(conn),
                         roles=usuarios.ROLES)
        elif ver == "salud":
            datos.update(central=telemetria.estado(conn), central_error=None, central_hecho=request.query_params.get("central"))
        return pagina(request, "admin.html", conn, **datos)

    # ------------------------------------------------------------ servidor central de soporte (A4)

    def _salud_con(request: Request, conn: sqlite3.Connection, codigo: int = 200, **extra) -> HTMLResponse:
        momento = ahora()
        datos = {"ver": "salud", "pestanas": admin.PESTANAS, "f": _filtros(request), "niveles": admin.NIVELES,
                 "tono_nivel": admin.TONO_NIVEL, "salud": admin.salud(conn, momento), "nombres_rol": usuarios.ROLES,
                 "central": telemetria.estado(conn), "central_error": None, "central_hecho": None, **extra}
        return pagina(request, "admin.html", conn, codigo=codigo, **datos)

    @app.post("/admin/central/conectar", response_class=HTMLResponse)
    def central_conectar(request: Request, url: str = Form(""), codigo: str = Form(""), clave_soporte: str = Form(""),
                         conn=Depends(conexion)):
        """Solo soporte (pide su clave): da de alta esta instalación en el servidor central con un código de un solo
        uso. Desde entonces el panel le manda los eventos, la auditoría, un latido y el resumen diario."""
        solo_admin(request)
        if not config.clave_soporte_correcta(clave_soporte):
            return RedirectResponse("/admin?ver=salud&central=clave", status_code=303)
        try:
            telemetria.conectar(conn, url, codigo, ahora())
        except telemetria.ErrorCentral as e:
            return _salud_con(request, conn, codigo=400, central_error=str(e))
        telemetria.enviar_si_toca(conn, ahora())  # el primer latido ya, para verla en el panel central
        return _salud_con(request, conn, central_hecho="conectada")

    @app.post("/admin/central/desconectar")
    def central_desconectar(request: Request, clave_soporte: str = Form(""), conn=Depends(conexion)):
        solo_admin(request)
        if not config.clave_soporte_correcta(clave_soporte):
            return RedirectResponse("/admin?ver=salud&central=clave", status_code=303)
        telemetria.desconectar(conn)
        return RedirectResponse("/admin?ver=salud&central=desconectada", status_code=303)

    @app.post("/admin/central/interruptor")
    def central_interruptor(request: Request, activar: str = Form("1"), clave_soporte: str = Form(""),
                            conn=Depends(conexion)):
        solo_admin(request)
        if not config.clave_soporte_correcta(clave_soporte):
            return RedirectResponse("/admin?ver=salud&central=clave", status_code=303)
        config.guardar(conn, "telemetria", activar == "1")
        return RedirectResponse("/admin?ver=salud&central=" + ("encendido" if activar == "1" else "apagado"),
                                status_code=303)

    # ------------------------------------------------------------ computadora del perfil (fases P2 y P5-B)
    # Todo /admin/perfil* es solo para Dueño y Soporte (RUTAS_ADMIN en el middleware y solo_admin en cada ruta).
    # «Actualizar» y subir el zip, solo Soporte. Los POST pasan por la comprobación de Origin del middleware.

    def _perfil_computadora(request: Request, conn: sqlite3.Connection, codigo: str | None = None,
                            status: int = 200, **extra) -> HTMLResponse:
        from bot.perfil import computadora, trabajos, vinculo

        momento = ahora()
        trabajos.cerrar_vencidos(conn, trabajos.PANEL, momento)
        yo = request.state.usuario
        return pagina(request, "perfil_computadora.html", conn, codigo=status, codigo_vinculo=codigo,
                      vinculada=vinculo.vinculada(), pc=computadora.ficha(conn, momento),
                      estado_pc=computadora.etiqueta(conn, momento), latido=computadora.ultimo_latido(conn),
                      codigo_vigente=vinculo.codigo_vigente(conn, momento), encargos=trabajos.ultimos_del_panel(conn),
                      es_soporte=yo.rol == "soporte", zip_nuevo=api_perfil.zip_guardado() if yo.rol == "soporte" else None,
                      max_zip_mb=api_perfil.MAX_ZIP // (1024 * 1024), hecho=request.query_params.get("hecho", ""),
                      **{"error_zip": None, **extra})

    def _solo_soporte(request: Request) -> Response | None:
        if solo_admin(request).rol != "soporte":
            return Response("Solo Soporte puede actualizar la computadora del perfil.", status_code=403,
                            media_type="text/plain; charset=utf-8")
        return None

    @app.get("/admin/perfil", response_class=HTMLResponse)
    def perfil_computadora(request: Request, conn=Depends(conexion)):
        solo_admin(request)
        return _perfil_computadora(request, conn)

    @app.post("/admin/perfil/vincular", response_class=HTMLResponse)
    def perfil_vincular(request: Request, conn=Depends(conexion)):
        """Solo Dueño y Soporte: un código de un solo uso (30 min) para el instalador de la computadora."""
        from bot.perfil import vinculo

        solo_admin(request)
        return _perfil_computadora(request, conn, codigo=vinculo.nuevo_codigo(conn, ahora()))

    @app.post("/admin/perfil/desvincular")
    def perfil_desvincular(request: Request, conn=Depends(conexion)):
        from bot.perfil import vinculo

        solo_admin(request)
        vinculo.desvincular(conn, ahora())
        return RedirectResponse("/admin/perfil?hecho=desvinculada", status_code=303)

    def _encargar(request: Request, conn: sqlite3.Connection, tipo: str, hecho: str) -> RedirectResponse:
        """Encarga un trabajo de control a la computadora. Uno a la vez por tipo: pulsar dos veces no encarga dos."""
        from bot.perfil import trabajos, vinculo

        solo_admin(request)
        if not vinculo.vinculada():
            return RedirectResponse("/admin/perfil?hecho=sin_vincular", status_code=303)
        tid = trabajos.encargar_del_panel(conn, tipo, {}, ahora())
        return RedirectResponse(f"/admin/perfil?hecho={hecho if tid else hecho + '_ya'}", status_code=303)

    @app.post("/admin/perfil/abrir-sesion")
    def perfil_abrir_sesion(request: Request, conn=Depends(conexion)):
        """Abre en la computadora la ventana de Chrome para entrar en Facebook (trabajo `abrir_sesion`)."""
        return _encargar(request, conn, "abrir_sesion", "abrir")

    @app.post("/admin/perfil/ya-entre")
    def perfil_ya_entre(request: Request, conn=Depends(conexion)):
        """«Ya entré»: cierra esa ventana y el bot vuelve a usar Chrome (trabajo `cerrar_sesion`)."""
        r = _encargar(request, conn, "cerrar_sesion", "entre")
        # Auditoría 7 dic: «Ya entré» prometía que el bot seguía y el perfil se quedaba parado hasta 15 min. Si estaba
        # parado esperando a una persona (sesión cerrada o una ventana de Facebook), sigue ya; si al comprobar la
        # sesión Facebook aún pide algo, se para otra vez sin escribir a nadie. El freno de Facebook no se toca.
        from bot.perfil import freno as freno_perfil
        from bot.perfil import vinculo

        modo = conn.execute("SELECT modo FROM estado_bot WHERE id = ?", (PERFIL.fila_estado,)).fetchone()
        if vinculo.vinculada() and modo and modo[0] in freno_perfil.MODOS_PERSONA:
            freno_perfil.reanudar(conn, ahora())
        return r

    @app.post("/admin/perfil/actualizacion", response_class=HTMLResponse)
    async def perfil_subir_zip(request: Request):
        """Solo Soporte: sube el zip de la versión nueva del agente. Se guarda en la carpeta de datos con su SHA-256.
        Hasta 50 MB y solo .zip. No se cambia mientras hay una actualización en curso."""
        from starlette.concurrency import run_in_threadpool

        from bot.perfil import trabajos

        if (no := _solo_soporte(request)) is not None:
            return no
        largo = request.headers.get("content-length") or ""
        if not largo.isdigit() or int(largo) > api_perfil.MAX_ZIP + 1024 * 1024:
            return RedirectResponse("/admin/perfil?hecho=zip_grande", status_code=303)
        conn = db.conectar(hilos=True)
        try:
            trabajos.cerrar_vencidos(conn, ("actualizar",), ahora())
            if api_perfil.zip_en_uso(conn):  # también «hecho» hace poco: el agente puede seguir bajándolo
                return RedirectResponse("/admin/perfil?hecho=actualizar_ya", status_code=303)
            try:
                async with request.form(max_files=1, max_fields=5) as formulario:
                    archivo = formulario.get("zip")
                    if archivo is None or isinstance(archivo, str) or not archivo.filename:
                        raise api_perfil.ZipNoValido("Elige el archivo .zip de la versión nueva.")
                    await run_in_threadpool(api_perfil.guardar_zip, archivo.file, archivo.filename, ahora(),
                                            lambda: api_perfil.zip_en_uso(conn))
            except api_perfil.ZipNoValido as e:
                return _perfil_computadora(request, conn, status=400, error_zip=str(e))
            except Exception as e:  # noqa: BLE001 — formulario mal formado (multipart roto, demasiados campos…)
                log.warning("Zip de actualización rechazado: %s", type(e).__name__)
                return _perfil_computadora(request, conn, status=400, error_zip="No se pudo leer el archivo enviado.")
        finally:
            conn.close()
        return RedirectResponse("/admin/perfil?hecho=zip_subido", status_code=303)

    @app.post("/admin/perfil/actualizar")
    def perfil_actualizar(request: Request, conn=Depends(conexion)):
        """Solo Soporte: trabajo `actualizar` con la URL del zip subido y su SHA-256 (DISENO-PERFIL.md §6.6)."""
        from bot.perfil import vinculo

        if (no := _solo_soporte(request)) is not None:
            return no
        if not vinculo.vinculada():
            return RedirectResponse("/admin/perfil?hecho=sin_vincular", status_code=303)
        try:
            tid = api_perfil.encargar_actualizacion(conn, ahora())
        except FileNotFoundError:
            return RedirectResponse("/admin/perfil?hecho=sin_zip", status_code=303)
        return RedirectResponse(f"/admin/perfil?hecho={'actualizar' if tid else 'actualizar_ya'}", status_code=303)

    @app.get("/admin/perfil/avisos", response_class=HTMLResponse)
    def perfil_avisos(request: Request, conn=Depends(conexion)):
        """Administración → «Avisos de Facebook (perfil)», con la captura borrosa que sube la computadora."""
        solo_admin(request)
        momento, f = ahora(), _filtros(request)
        return pagina(request, "admin.html", conn, ver="perfil", pestanas=admin.PESTANAS, f=f, niveles=admin.NIVELES,
                      tono_nivel=admin.TONO_NIVEL, salud=admin.salud(conn, momento), nombres_rol=usuarios.ROLES,
                      avisos_perfil=admin.avisos_perfil(conn, momento, max(f["dias"], 30)))

    @app.get("/admin/perfil/captura/{eid}")
    def perfil_captura(request: Request, eid: int, conn=Depends(conexion)):
        """La captura borrosa de un aviso del perfil. Se pide por el id del evento (nunca por una ruta) y solo se
        sirve si está dentro de la carpeta de capturas del perfil."""
        solo_admin(request)
        ruta = admin.ruta_captura_perfil(conn, eid)
        if ruta is None:
            return Response("No hay captura.", status_code=404, media_type="text/plain; charset=utf-8")
        from fastapi.responses import FileResponse

        return FileResponse(ruta, media_type="image/png", content_disposition_type="inline",
                            filename=f"aviso-perfil-{eid}.png")

    @app.get("/admin/linea.csv")
    def admin_csv(request: Request, conn=Depends(conexion)):
        solo_admin(request)
        salida = io.StringIO()
        w = csv.writer(salida, quoting=csv.QUOTE_ALL)  # #31: el «;» no parte celdas
        w.writerow(["cuando", "origen", "quien", "rol", "que", "nivel", "detalle", "cambios", "ip"])
        for r in admin.linea(conn, ahora(), **_filtros(request)):
            w.writerow([_celda(x) for x in (r["cuando"], r["origen"], r["quien"], r["rol"], r["que"], r["nivel"],
                                            r["detalle"], " | ".join(f"{k}: {a} → {b}" for k, a, b in r["cambios"]),
                                            r["ip"])])
        return Response("\ufeff" + salida.getvalue(), media_type="text/csv; charset=utf-8",
                        headers={"Content-Disposition": 'attachment; filename="administracion.csv"'})

    return app


def _informar_a_soporte(conn) -> None:
    """A4: lo nuevo, al servidor central (si la instalación está conectada). Nunca para el vigilante."""
    try:
        telemetria.enviar_si_toca(conn, ahora())
    except Exception:
        log.exception("Fallo al informar al servidor de soporte")


def _vigilante() -> None:
    """Hilo del panel: cada minuto revisa latido del bot, cola grande y resumen diario (§8)."""
    import threading

    from bot import alertas

    def bucle():
        while True:
            try:  # nada puede parar este hilo: sin él no sale ningún correo de aviso (y nadie lo notaría)
                conn = db.conectar()
                try:
                    alertas.vigilar_una_vez(conn, ahora())
                    _informar_a_soporte(conn)
                finally:
                    conn.close()
            except Exception:
                log.exception("Fallo en el vigilante de alertas del panel")
            threading.Event().wait(60)

    threading.Thread(target=bucle, name="vigilante", daemon=True).start()


def direccion() -> tuple[str, int]:
    """(host, puerto) donde escucha la web: PANEL_HOST / PANEL_PUERTO del entorno o del .env (por defecto
    127.0.0.1:8766, detrás de Caddy)."""
    host = _ajuste_web("PANEL_HOST") or HOST
    try:
        puerto = int(_ajuste_web("PANEL_PUERTO") or PUERTO)
    except ValueError:
        puerto = PUERTO
    return host, config.sin_puerto_de_tiktok(puerto, PUERTO)


def arrancar(host: str | None = None, puerto: int | None = None) -> None:
    import uvicorn

    global HOST, PUERTO
    por_defecto = direccion()
    HOST, PUERTO = host or por_defecto[0], puerto or por_defecto[1]
    db.preparar().close()
    _vigilante()
    # proxy_headers=False: la IP real de quien entra la saca el panel de X-Forwarded-For, y solo si llega de Caddy.
    uvicorn.run(crear_app(), host=HOST, port=PUERTO, log_level="warning", proxy_headers=False)
