"""Esta instalación informa al servidor central de soporte (copiado del bot de TikTok; PLAN-PANEL-ADMIN A4).

Lo llama el hilo vigilante del panel cada minuto (el panel sigue vivo aunque el bot esté parado). En vez de una cola
aparte, se lleva un cursor por tabla en `telemetria` (último `eventos.id` y `auditoria.id` enviados): sin internet
el cursor no avanza y se reenvía después; el servidor descarta los repetidos (instalación + origen + id_local).

Qué sale: los eventos del bot, la auditoría del panel, un latido cada 5 minutos y el resumen diario. Antes de salir se
quitan los teléfonos y los @usuario de quien comenta pasan a un código (`@#` + 8 caracteres). Nunca salen mensajes,
comentarios, contraseñas, cookies ni capturas.

Se activa desde Administración › Salud con la dirección del servidor y un código de alta de un solo uso. La clave que
devuelve el servidor se guarda en el `.env` (nunca en la base ni en git). Interruptor `telemetria` en la config.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import sqlite3
import urllib.error
import urllib.request
import uuid
from datetime import datetime, time, timedelta
from urllib.parse import urlsplit

import bot
from bot import alertas, config, db
from bot.ritmo import ZONA, iso
from panel import admin

log = logging.getLogger("bot.telemetria")

LOTE = 200  # eventos por tabla en cada envío
CADA_LATIDO = timedelta(minutes=5)
HORA_RESUMEN = time(9, 0)  # como el correo de resumen (hora de Utah)
TIEMPO = 15  # segundos de espera por petición
PRODUCTO = "facebook"  # para distinguir en el central las instalaciones de Facebook de las de TikTok
_USUARIO = re.compile(r"@([\w.]+)")


class ErrorCentral(RuntimeError):
    """Algo falló al hablar con el servidor central; el texto es para quien lo ve en el panel."""


# ---------------------------------------------------------------- estado (tabla telemetria)


def _leer(conn: sqlite3.Connection, clave: str, defecto: str | None = None) -> str | None:
    fila = conn.execute("SELECT valor FROM telemetria WHERE clave = ?", (clave,)).fetchone()
    return fila[0] if fila else defecto


def _guardar(conn: sqlite3.Connection, valores: dict[str, str | None]) -> None:
    with db.junto(conn):
        for clave, valor in valores.items():
            if valor is None:
                conn.execute("DELETE FROM telemetria WHERE clave = ?", (clave,))
            else:
                conn.execute("INSERT INTO telemetria (clave, valor) VALUES (?, ?) "
                             "ON CONFLICT(clave) DO UPDATE SET valor = excluded.valor", (clave, str(valor)))


def _datos_conexion() -> tuple[str, str, str] | None:
    s = config.cargar_secretos()
    url, clave, instalacion = s.get("CENTRAL_URL"), s.get("CENTRAL_CLAVE"), s.get("INSTALACION_ID")
    return (url.rstrip("/"), clave, instalacion) if url and clave and instalacion else None


def estado(conn: sqlite3.Connection) -> dict:
    """Para Administración › Salud."""
    datos = _datos_conexion()
    pendientes = 0
    if datos:
        pendientes = (conn.execute("SELECT COUNT(*) FROM eventos WHERE id > ?", (int(_leer(conn, "eventos", "0")),))
                      .fetchone()[0]
                      + conn.execute("SELECT COUNT(*) FROM auditoria WHERE id > ?",
                                     (int(_leer(conn, "auditoria", "0")),)).fetchone()[0])
    return {"conectada": datos is not None, "activa": bool(config.leer(conn, "telemetria")),
            "url": datos[0] if datos else None, "instalacion": datos[2] if datos else None,
            "ultimo_ok": _leer(conn, "ultimo_ok"), "ultimo_error": _leer(conn, "ultimo_error"),
            "ultimo_rechazo": _leer(conn, "ultimo_rechazo"), "pendientes": pendientes}


# ---------------------------------------------------------------- HTTP


def motivo_url(url: str) -> str | None:
    """Solo https:// (los datos salen del ordenador). http:// únicamente para un servidor en este mismo ordenador."""
    try:
        partes = urlsplit(url.strip())
    except ValueError:
        partes = None
    if not partes or not partes.hostname:
        return "la dirección del servidor de soporte tiene que empezar por https://"
    if partes.scheme == "https":
        return None
    if partes.scheme == "http" and partes.hostname in ("127.0.0.1", "localhost", "::1"):
        return None
    return "la dirección del servidor de soporte tiene que empezar por https://"


def _post(url: str, cuerpo: dict, cabeceras: dict[str, str] | None = None) -> tuple[int, dict]:
    datos = json.dumps(cuerpo, ensure_ascii=False).encode()
    peticion = urllib.request.Request(url, data=datos, method="POST", headers={
        "Content-Type": "application/json", "User-Agent": f"bot-facebook/{bot.__version__}", **(cabeceras or {})})
    try:
        with urllib.request.urlopen(peticion, timeout=TIEMPO) as r:  # noqa: S310 — https (o local) comprobado antes
            return r.status, json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read() or b"{}")
        except ValueError:
            return e.code, {}
    except (urllib.error.URLError, OSError, ValueError) as e:
        raise ErrorCentral(f"no se pudo conectar con el servidor de soporte ({getattr(e, 'reason', e)})") from e


def conectar(conn: sqlite3.Connection, url: str, codigo: str, ahora: datetime) -> None:
    """Da de alta esta instalación con el código de un solo uso del panel central. Guarda la clave en el `.env`."""
    url = url.strip().rstrip("/")
    if motivo := motivo_url(url):
        raise ErrorCentral(motivo)
    instalacion = config.cargar_secretos().get("INSTALACION_ID") or str(uuid.uuid4())
    pagina = config.cargar_secretos().get("META_PAGE_ID")
    import platform

    codigo_http, respuesta = _post(f"{url}/api/v1/registro", {
        "codigo": codigo.strip(), "instalacion_id": instalacion,
        "nombre": f"Página {pagina}" if pagina else "sin Página", "producto": PRODUCTO,
        "version": bot.__version__, "sistema": f"{platform.system()} {platform.release()}"})
    if codigo_http != 200 or not respuesta.get("clave"):
        raise ErrorCentral("el servidor de soporte no aceptó el código de alta (¿está mal escrito, caducado o ya "
                           f"usado?). Respuesta: {codigo_http}")
    config.guardar_secretos({"CENTRAL_URL": url, "CENTRAL_CLAVE": respuesta["clave"], "INSTALACION_ID": instalacion})
    _guardar(conn, {"conectada_en": iso(ahora), "ultimo_error": None})
    log.info("Instalación conectada al servidor de soporte (%s)", url)


def desconectar(conn: sqlite3.Connection) -> None:
    config.guardar_secretos({"CENTRAL_URL": "", "CENTRAL_CLAVE": ""})
    _guardar(conn, {"ultimo_error": None})


# ---------------------------------------------------------------- qué se envía


def anonimo(texto: str | None, cuenta: str) -> str:
    """Sin teléfonos y con los @usuario de quien comenta cambiados por un código estable (la cuenta propia se ve)."""
    propia = cuenta.strip().lstrip("@").lower()

    def cambiar(m: re.Match) -> str:
        nombre = m.group(1).rstrip(".").lower()
        if nombre == propia:
            return m.group(0)
        return "@#" + hashlib.sha256(nombre.encode()).hexdigest()[:8]
    return _USUARIO.sub(cambiar, alertas.sin_telefonos(texto or ""))


def _anon_datos(valor, cuenta: str):
    if isinstance(valor, str):
        return anonimo(valor, cuenta)
    if isinstance(valor, list):
        return [_anon_datos(v, cuenta) for v in valor]
    if isinstance(valor, dict):
        return {k: _anon_datos(v, cuenta) for k, v in valor.items()}
    return valor


def _datos_evento(e: sqlite3.Row) -> dict:
    return {"nombre": admin.nombre_evento(e["tipo"]), "con_captura": bool(e["captura"])}


def _del_bot(conn: sqlite3.Connection, desde: int, cuenta: str) -> list[dict]:
    return [{"origen": "bot", "id_local": e["id"], "tipo": e["tipo"], "nivel": admin.nivel_evento(e["tipo"]),
             "detalle": anonimo(e["detalle"], cuenta)[:1000], "creado_en": e["creado_en"], "datos": _datos_evento(e)}
            for e in conn.execute("SELECT * FROM eventos WHERE id > ? ORDER BY id LIMIT ?", (desde, LOTE))]


def _del_panel(conn: sqlite3.Connection, desde: int, cuenta: str) -> list[dict]:
    filas = []
    for a in conn.execute("SELECT * FROM auditoria WHERE id > ? ORDER BY id LIMIT ?", (desde, LOTE)):
        try:
            cambios = json.loads(a["cambios"]) if a["cambios"] else {}
        except ValueError:
            cambios = {}
        filas.append({
            "origen": "panel", "id_local": a["id"], "tipo": a["accion"],
            "nivel": "aviso" if admin._PANEL_AVISO.match(a["accion"]) else "info",
            "detalle": anonimo(admin._datos_legibles(a["datos"]), cuenta)[:1000], "creado_en": a["creado_en"],
            "datos": {"usuario": a["usuario"], "rol": a["rol"], "ruta": anonimo(a["ruta"], cuenta),
                      "objeto": anonimo(a["objeto"], cuenta) if a["objeto"] else None,
                      "cambios": _anon_datos(cambios, cuenta)}})
    return filas


def _latido(conn: sqlite3.Connection, ahora: datetime) -> dict:
    s = admin.salud(conn, ahora)
    return {"origen": "latido", "id_local": int(ahora.timestamp() // 60), "tipo": "latido", "nivel": "info",
            "detalle": s["mensaje"][:300], "creado_en": iso(ahora),
            "datos": {"modo": s["modo"], "mensaje": s["mensaje"][:300], "ultimo_latido_bot": s["latido"],
                      "sin_latido_bot": s["sin_latido"], "frenado_hasta": s["frenado_hasta"],
                      "nivel_ritmo": s["nivel_ritmo"], "cola": s["cola"], "dm_24h": s["dm_24h"],
                      "acciones_24h": s["acciones_24h"], "errores_24h": s["errores_24h"],
                      "modo_prueba": bool(config.leer(conn, "modo_prueba")), "version": s["version"],
                      "esquema": s["esquema"], "sistema": s["sistema"], "disco": s["disco"],
                      "poco_disco": s["poco_disco"]}}


def _resumen(conn: sqlite3.Connection, ahora: datetime, cuenta: str) -> dict | None:
    local = ahora.astimezone(ZONA)
    dia = local.date().isoformat()
    if local.time() < HORA_RESUMEN or _leer(conn, "resumen_dia") == dia:
        return None
    asunto, cuerpo = alertas.texto_resumen(conn, ahora)
    return {"origen": "resumen", "id_local": int(local.date().strftime("%Y%m%d")), "tipo": "resumen", "nivel": "info",
            "detalle": anonimo(asunto, cuenta), "creado_en": iso(ahora), "datos": {"texto": anonimo(cuerpo, cuenta)}}


# ---------------------------------------------------------------- envío


def enviar_si_toca(conn: sqlite3.Connection, ahora: datetime) -> dict | None:
    """Manda lo nuevo. None si no hay nada que mandar (sin conectar, apagado o nada nuevo); si no, {ok, error}."""
    datos = _datos_conexion()
    if not datos or not config.leer(conn, "telemetria"):
        return None
    url, clave, instalacion = datos
    cuenta = ""  # en Facebook no hay @cuenta propia que dejar a la vista
    cur_eventos, cur_auditoria = int(_leer(conn, "eventos", "0")), int(_leer(conn, "auditoria", "0"))
    lote = _del_bot(conn, cur_eventos, cuenta) + _del_panel(conn, cur_auditoria, cuenta)
    ultimo_latido = _leer(conn, "ultimo_latido")
    if not ultimo_latido or ahora - datetime.fromisoformat(ultimo_latido) >= CADA_LATIDO:
        lote.append(_latido(conn, ahora))
    resumen = _resumen(conn, ahora, cuenta)
    if resumen:
        lote.append(resumen)
    if not lote:
        return None
    try:
        codigo, respuesta = _post(f"{url}/api/v1/eventos", {"enviado_en": iso(ahora), "eventos": lote},
                                  {"Authorization": f"Bearer {clave}", "X-Instalacion": instalacion})
        if codigo == 401:
            raise ErrorCentral("el servidor de soporte no acepta la clave de esta instalación: hay que volver a "
                               "conectarla con un código de alta nuevo")
        if codigo != 200:
            raise ErrorCentral(f"el servidor de soporte respondió {codigo}")
    except ErrorCentral as e:
        _guardar(conn, {"ultimo_error": f"{iso(ahora)} {e}"[:500]})
        log.warning("No se pudo informar al servidor de soporte: %s", e)
        return {"ok": False, "error": str(e)}
    nuevos: dict[str, str | None] = {"ultimo_ok": iso(ahora), "ultimo_error": None}
    # El servidor puede no aceptar algunos eventos del lote (`rechazados`): el envío sigue siendo bueno y el cursor
    # avanza (reenviarlos daría lo mismo). Se apunta «fecha n» para verlo en Salud; un envío limpio no lo borra.
    try:
        rechazados = int(respuesta.get("rechazados") or 0) if isinstance(respuesta, dict) else 0
    except (TypeError, ValueError):
        rechazados = 0
    if rechazados > 0:
        nuevos["ultimo_rechazo"] = f"{iso(ahora)} {rechazados}"
        log.warning("El servidor de soporte no aceptó %s eventos del lote", rechazados)
    for e in lote:
        if e["origen"] == "bot":
            nuevos["eventos"] = str(max(int(nuevos.get("eventos") or 0), e["id_local"]))
        elif e["origen"] == "panel":
            nuevos["auditoria"] = str(max(int(nuevos.get("auditoria") or 0), e["id_local"]))
        elif e["origen"] == "latido":
            nuevos["ultimo_latido"] = iso(ahora)
        elif e["origen"] == "resumen":
            nuevos["resumen_dia"] = ahora.astimezone(ZONA).date().isoformat()
    _guardar(conn, nuevos)
    return {"ok": True, "error": None, "enviados": len(lote), "respuesta": respuesta}
