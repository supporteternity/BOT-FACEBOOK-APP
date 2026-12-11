"""La computadora del perfil vista desde el VPS (DISENO-PERFIL.md §6.3, §6.5 y §6.6; CONTRATOS.md §9.2 y §9.5).

- `guardar_latido`: lo que manda el agente cada minuto, validado y recortado (dato no fiable). Va a `telemetria`
  (`perfil_agente`) y a `estado_bot.ultimo_latido` de la fila 2. Nunca cambia el modo: eso lo decide el proceso
  `perfil`.
- `estado`: `sin_vincular` · `desconectada` (sin latido 3 min) · `sin_internet` · `actualizar` · `conectada`.
- `vigilar`: sin latido 15 min → correo (`alertas.enviar_alerta`, uno por caída: decisión del usuario, 11 dic). Si vuelve tras más de
  30 min caída → correo «ya volvió».
"""

from __future__ import annotations

import json
import logging
import re
import sqlite3
from datetime import datetime, timedelta

from bot import alertas, config, db, redaccion
from bot.freno import Alerta
from bot.perfil import VERSION_MINIMA_AGENTE, version_tupla, vinculo
from bot.ritmo import _fecha, iso

log = logging.getLogger("bot.perfil.computadora")

CLAVE = "perfil_agente"
CLAVE_CAIDA = "perfil_pc_caida_desde"
SIN_LATIDO = timedelta(minutes=3)
ALERTA_TRAS = timedelta(minutes=15)
AVISAR_VUELTA_TRAS = timedelta(minutes=30)
MODO_DE = {"sin_vincular": "sin_computadora", "desconectada": "computadora_desconectada",
           "sin_internet": "sin_internet_pc", "actualizar": "actualizar_computadora", "conectada": "activo"}
ETIQUETA = {"sin_vincular": "Sin computadora vinculada", "desconectada": "Sin computadora (no da señales)",
            "sin_internet": "La computadora no tiene internet", "actualizar": "Hay que actualizar la computadora",
            "conectada": "Computadora conectada"}
RE_ALIAS = re.compile(r"[A-Za-z0-9.\-_]{1,100}")  # como `remoto.RE_ALIAS`
ASUNTO_CAIDA = "La computadora del perfil no responde"


def version_minima(conn: sqlite3.Connection) -> str:
    ajuste = config.leer(conn, "perfil_version_minima_agente")
    if ajuste and (version_tupla(ajuste) or ()) > (version_tupla(VERSION_MINIMA_AGENTE) or ()):
        return ajuste
    return VERSION_MINIMA_AGENTE


def es_vieja(conn: sqlite3.Connection, version: str | None) -> bool:
    """¿Esa versión del agente es más vieja que la mínima? Sin versión legible, sí."""
    v = version_tupla(version)
    return v is None or v < (version_tupla(version_minima(conn)) or ())


def _texto(valor, largo: int = 100) -> str | None:
    return valor[:largo] if isinstance(valor, str) and valor else None


def _numero(valor, minimo: float = 0, maximo: float = 1e9) -> float | int | None:
    if isinstance(valor, bool) or not isinstance(valor, int | float):
        return None
    return valor if minimo <= valor <= maximo else None


def _imprimible(valor, largo: int) -> str | None:
    """Texto corto sin caracteres de control (se enseña en el panel)."""
    texto = _texto(valor, largo)
    return texto if texto and texto.isprintable() else None


def limpiar_latido(cuerpo: dict) -> dict:
    """Solo los campos conocidos, con su tipo y un tamaño máximo."""
    cuenta = cuerpo.get("cuenta")
    alias = cuerpo.get("cuenta_alias")
    trabajo = cuerpo.get("trabajo_en_curso")
    return {
        "version": _texto(cuerpo.get("version"), 30),
        "protocolo": _numero(cuerpo.get("protocolo"), 0, 1000),
        "sistema": _texto(cuerpo.get("sistema"), 80),
        "python": _texto(cuerpo.get("python"), 30),
        "chrome": _imprimible(cuerpo.get("chrome"), 40),
        "disco_libre_gb": _numero(cuerpo.get("disco_libre_gb"), 0, 1e6),
        "cuenta": cuenta if isinstance(cuenta, str) and cuenta.isdigit() and len(cuenta) <= 30 else None,
        "cuenta_alias": alias if isinstance(alias, str) and RE_ALIAS.fullmatch(alias) else None,
        "trabajo_en_curso": trabajo if isinstance(trabajo, int) and not isinstance(trabajo, bool) else None,
        "internet": cuerpo.get("internet") if isinstance(cuerpo.get("internet"), bool) else None,
        "ventana_sesion": cuerpo.get("ventana_sesion") is True,
        "cuelgues_24h": _numero(cuerpo.get("cuelgues_24h"), 0, 10_000),
    }


def guardar_latido(conn: sqlite3.Connection, cuerpo: dict, ahora: datetime) -> dict:
    datos = {**limpiar_latido(cuerpo), "recibido_en": iso(ahora)}
    with db.junto(conn, inmediata=True):
        conn.execute("INSERT INTO telemetria (clave, valor) VALUES (?, ?) ON CONFLICT(clave) DO UPDATE SET "
                     "valor = excluded.valor", (CLAVE, json.dumps(datos)))
        conn.execute("UPDATE estado_bot SET ultimo_latido = ? WHERE id = 2", (iso(ahora),))
    return datos


def ultimo_latido(conn: sqlite3.Connection) -> dict | None:
    fila = conn.execute("SELECT valor FROM telemetria WHERE clave = ?", (CLAVE,)).fetchone()
    try:
        return json.loads(fila[0]) if fila else None
    except ValueError:
        return None


def estado(conn: sqlite3.Connection, ahora: datetime) -> str:
    if not vinculo.vinculada():
        return "sin_vincular"
    lat = ultimo_latido(conn)
    if not lat or ahora - _fecha(lat["recibido_en"]) > SIN_LATIDO:
        return "desconectada"
    if lat.get("internet") is False:
        return "sin_internet"
    if es_vieja(conn, lat.get("version")):
        return "actualizar"
    return "conectada"


def etiqueta(conn: sqlite3.Connection, ahora: datetime) -> str:
    return ETIQUETA[estado(conn, ahora)]


def _telemetria(conn: sqlite3.Connection, clave: str) -> str | None:
    fila = conn.execute("SELECT valor FROM telemetria WHERE clave = ?", (clave,)).fetchone()
    return fila[0] if fila else None


def _poner(conn: sqlite3.Connection, clave: str, valor: str | None) -> None:
    with db.junto(conn):
        if valor is None:
            conn.execute("DELETE FROM telemetria WHERE clave = ?", (clave,))
        else:
            conn.execute("INSERT INTO telemetria (clave, valor) VALUES (?, ?) ON CONFLICT(clave) DO UPDATE SET "
                         "valor = excluded.valor", (clave, valor))


def vigilar(conn: sqlite3.Connection, ahora: datetime) -> bool:
    """Correo si la computadora lleva 15 min sin latido, y «ya volvió» si estuvo caída más de 30 min. Con el perfil
    apagado desde el panel, nada. Devuelve True si mandó un correo."""
    if not vinculo.vinculada() or config.leer(conn, "perfil_apagado"):
        _poner(conn, CLAVE_CAIDA, None)
        return False
    lat = ultimo_latido(conn)
    if lat:
        desde = _fecha(lat["recibido_en"])
    else:  # nunca dio latido desde que se vinculó
        desde = vinculo.vinculado_en(conn) or ahora
    caida = _telemetria(conn, CLAVE_CAIDA)
    if ahora - desde > SIN_LATIDO:
        if caida is None:
            _poner(conn, CLAVE_CAIDA, iso(desde))
        if ahora - desde < ALERTA_TRAS:
            return False
        asunto = redaccion.asunto(redaccion.TE_NECESITA, ASUNTO_CAIDA)
        if alertas.avisado_desde(conn, f"perfil_computadora|{asunto}", desde):
            return False  # uno por caída: ya se avisó de esta
        hace = redaccion.duracion((ahora - desde).total_seconds())
        return _alerta(conn, Alerta(
            "perfil_computadora", asunto,
            f"La computadora del perfil lleva {hace} sin dar señales. Mientras tanto el perfil no atiende comentarios "
            "ni lee los chats. La Página sigue con normalidad.\n\n"
            "Qué hay que hacer: comprueba que la computadora del bot está encendida y con internet. Si lo está, "
            "reiníciala. Los comentarios no se pierden: se leen al volver."), ahora)
    if caida is not None:
        _poner(conn, CLAVE_CAIDA, None)
        fuera = desde - _fecha(caida)
        if fuera > AVISAR_VUELTA_TRAS:
            return _alerta(conn, Alerta(
                "perfil_computadora", redaccion.asunto(redaccion.TODO_BIEN, "La computadora del perfil ya volvió"),
                f"La computadora del perfil volvió a dar señales tras {redaccion.duracion(fuera.total_seconds())}. "
                "El perfil sigue solo con los comentarios que se juntaron."), ahora)
    return False


def _alerta(conn: sqlite3.Connection, alerta: Alerta, ahora: datetime) -> bool:
    from bot.perfil import freno

    return freno.alertar(conn, alerta, ahora)


# ---------------------------------------------------------------- página «Computadora del perfil» (fase P5)


def _gb(valor) -> str | None:
    if valor is None:
        return None
    return f"{valor:.1f} GB libres".replace(".", ",")


def ficha(conn: sqlite3.Connection, ahora: datetime) -> dict:
    """Lo que enseña la página: cada dato del último latido, o None si no llegó (la página pone «—»)."""
    lat = ultimo_latido(conn) or {}
    que = estado(conn, ahora)
    version = lat.get("version")
    cuenta = lat.get("cuenta")
    esperada = config.leer(conn, "perfil_cuenta_id") or None
    return {
        "vinculada": que != "sin_vincular", "estado": que, "etiqueta": ETIQUETA[que],
        "conectada": que == "conectada", "recibido_en": lat.get("recibido_en"),
        "version": version, "version_minima": version_minima(conn),
        "vieja": bool(lat) and es_vieja(conn, version),
        "sistema": lat.get("sistema"), "chrome": lat.get("chrome"), "python": lat.get("python"),
        "disco": _gb(lat.get("disco_libre_gb")), "poco_disco": lat.get("disco_libre_gb") is not None and lat["disco_libre_gb"] < 2,
        "cuenta": cuenta, "cuenta_alias": lat.get("cuenta_alias"),
        "otra_cuenta": bool(cuenta and esperada and cuenta != esperada),
        "internet": lat.get("internet"), "ventana_sesion": bool(lat.get("ventana_sesion")),
        "cuelgues_24h": lat.get("cuelgues_24h"),
    }
