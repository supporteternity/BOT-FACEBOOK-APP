"""Vinculación de la computadora del perfil (DISENO-PERFIL.md §2.7; CONTRATOS.md §9.1).

1. En el panel (Dueño o Soporte): «Vincular» da un código de un solo uso que vale 30 min. Se guarda solo su resumen
   (pbkdf2) en la tabla `telemetria`. Pedir otro anula el anterior.
2. El instalador de la computadora manda el código a `POST /api/perfil/alta` y recibe un token de 32 bytes.
3. En el VPS solo queda el resumen del token (`PERFIL_AGENTE_TOKEN=sha256$…` en el `.env`). El token es aleatorio y
   se comprueba en cada petición: SHA-256 basta (pbkdf2 costaría ~0,1 s de CPU por petición).
4. Una sola computadora: un alta nueva sustituye el token. «Desvincular» lo borra y el token viejo deja de valer.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import re
import secrets
import sqlite3
from datetime import datetime, timedelta

from bot import config, db
from bot.ritmo import _fecha, iso

CLAVE_TOKEN = "PERFIL_AGENTE_TOKEN"
CLAVE_CODIGO = "perfil_codigo"
CLAVE_VINCULADO = "perfil_vinculado_en"
VIGENCIA_CODIGO = timedelta(minutes=30)
ALFABETO = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"  # sin 0/O ni 1/I: se dicta por teléfono sin errores
LARGO_CODIGO = 12


def _telemetria(conn: sqlite3.Connection, clave: str) -> str | None:
    fila = conn.execute("SELECT valor FROM telemetria WHERE clave = ?", (clave,)).fetchone()
    return fila[0] if fila else None


def _poner(conn: sqlite3.Connection, clave: str, valor: str | None) -> None:
    if valor is None:
        conn.execute("DELETE FROM telemetria WHERE clave = ?", (clave,))
    else:
        conn.execute("INSERT INTO telemetria (clave, valor) VALUES (?, ?) ON CONFLICT(clave) DO UPDATE SET "
                     "valor = excluded.valor", (clave, valor))


def normalizar_codigo(texto: str | None) -> str:
    return re.sub(r"[\s\-]", "", texto or "").upper()


def nuevo_codigo(conn: sqlite3.Connection, ahora: datetime) -> str:
    """Código de un solo uso (se enseña una vez y no se guarda). Anula el anterior."""
    codigo = "".join(secrets.choice(ALFABETO) for _ in range(LARGO_CODIGO))
    with db.junto(conn, inmediata=True):
        _poner(conn, CLAVE_CODIGO, json.dumps({"resumen": config.resumen_clave(codigo),
                                               "vence": iso(ahora + VIGENCIA_CODIGO)}))
        conn.execute("INSERT INTO eventos (tipo, detalle, creado_en, plataforma) VALUES ('perfil_codigo', ?, ?, "
                     "'facebook_perfil')", ("código de vinculación de la computadora del perfil pedido", iso(ahora)))
    return codigo[:4] + "-" + codigo[4:8] + "-" + codigo[8:]


def codigo_vigente(conn: sqlite3.Connection, ahora: datetime) -> bool:
    datos = _telemetria(conn, CLAVE_CODIGO)
    return bool(datos) and ahora < _fecha(json.loads(datos)["vence"])


def resumen_token(token: str) -> str:
    return "sha256$" + hashlib.sha256(token.encode("utf-8", "surrogatepass")).hexdigest()


def canjear(conn: sqlite3.Connection, codigo: str, ahora: datetime, datos: dict | None = None) -> str | None:
    """Código → token nuevo (y el anterior deja de valer). None si el código no vale, caducó o ya se usó. Todo bajo el
    candado de escritura de la base: dos altas a la vez no pueden usar el mismo código."""
    codigo = normalizar_codigo(codigo)
    if not re.fullmatch(r"[A-Z0-9]{4,64}", codigo):
        return None
    token = secrets.token_urlsafe(32)
    with db.junto(conn, inmediata=True):
        guardado = _telemetria(conn, CLAVE_CODIGO)
        if not guardado:
            return None
        g = json.loads(guardado)
        if ahora >= _fecha(g["vence"]) or not config.clave_coincide(codigo, g["resumen"]):
            return None
        # El .env se escribe con la base bloqueada: si falla, el código sigue valiendo (rollback).
        config.guardar_secretos({CLAVE_TOKEN: resumen_token(token)})
        _poner(conn, CLAVE_CODIGO, None)
        if _telemetria(conn, CLAVE_VINCULADO) is None:  # la primera vez: lo comentado antes no entra nunca
            _poner(conn, CLAVE_VINCULADO, iso(ahora))
        _poner(conn, "perfil_agente", None)  # lo de la computadora anterior ya no vale
        _poner(conn, "perfil_pc_caida_desde", None)
        sistema = str((datos or {}).get("sistema") or "")[:40]
        conn.execute("INSERT INTO eventos (tipo, detalle, creado_en, plataforma) VALUES ('perfil_vinculado', ?, ?, "
                     "'facebook_perfil')", (f"computadora del perfil vinculada ({sistema or 'sistema desconocido'})",
                                            iso(ahora)))
    return token


def token_valido(token: str | None) -> bool:
    guardado = config.cargar_secretos().get(CLAVE_TOKEN) or ""
    if not token or not guardado.startswith("sha256$"):
        return False
    return hmac.compare_digest(resumen_token(token).encode(), guardado.encode())


def vinculada() -> bool:
    return (config.cargar_secretos().get(CLAVE_TOKEN) or "").startswith("sha256$")


def vinculado_en(conn: sqlite3.Connection) -> datetime | None:
    v = _telemetria(conn, CLAVE_VINCULADO)
    return _fecha(v) if v else None


def desvincular(conn: sqlite3.Connection, ahora: datetime) -> None:
    """Borra el token: el de la computadora deja de valer al momento. El código pendiente, también."""
    config.guardar_secretos({CLAVE_TOKEN: ""})
    with db.junto(conn, inmediata=True):
        _poner(conn, CLAVE_CODIGO, None)
        _poner(conn, "perfil_agente", None)
        conn.execute("INSERT INTO eventos (tipo, detalle, creado_en, plataforma) VALUES ('perfil_desvinculado', ?, ?, "
                     "'facebook_perfil')", ("computadora del perfil desvinculada desde el panel", iso(ahora)))
