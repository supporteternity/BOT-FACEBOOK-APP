"""API `/api/perfil/*` para el agente de la computadora del perfil (DISENO-PERFIL.md §2.7; CONTRATOS.md §9).

Vive en el proceso `web` (`panel/app.py` monta `router`). Sin login del panel ni comprobación de Origin, como
`/webhook`: la protege su propio token (`Authorization: Bearer`). Todo lo que manda el agente es dato no fiable.
El token nunca se escribe en un log.
"""

from __future__ import annotations

import asyncio
import functools
import hashlib
import ipaddress
import json
import logging
import os
import threading
import time
from collections import deque
from pathlib import Path

from fastapi import APIRouter, Request
from fastapi.responses import FileResponse, JSONResponse, Response

from bot import config, db
from bot.perfil import PROTOCOLO, computadora, trabajos, vinculo
from bot.ritmo import iso

log = logging.getLogger("bot.perfil.api")

router = APIRouter(prefix="/api/perfil")

MAX_CUERPO = 2 * 1024 * 1024
MAX_ESPERA_S = 25
PASO_SONDEO_S = 1.0
# Límites por IP: (peticiones, ventana en segundos).
LIMITE_ALTA = (10, 15 * 60)
LIMITE_API = (600, 10 * 60)
MAX_IPS = 2000
PROXIES_CONFIABLES = {"127.0.0.1", "::1"}
PNG = b"\x89PNG\r\n\x1a\n"
ARCHIVO_ZIP = ("actualizacion", "agente.zip")
URL_ACTUALIZACION = "/api/perfil/actualizacion"


class _Limite:
    """Ventana deslizante por IP, en memoria (el panel es un solo proceso)."""

    def __init__(self, maximo: int, ventana: float):
        self.maximo, self.ventana = maximo, ventana
        self.veces: dict[str, deque] = {}
        self.cerrojo = threading.Lock()

    def permitido(self, ip: str) -> bool:
        ahora = time.monotonic()
        with self.cerrojo:
            if len(self.veces) > MAX_IPS:
                self.veces = {k: v for k, v in self.veces.items() if v and ahora - v[-1] < self.ventana}
            cola = self.veces.setdefault(ip, deque())
            while cola and ahora - cola[0] >= self.ventana:
                cola.popleft()
            if len(cola) >= self.maximo:
                return False
            cola.append(ahora)
            return True

    def vaciar(self) -> None:
        with self.cerrojo:
            self.veces.clear()


limite_alta = _Limite(*LIMITE_ALTA)
limite_api = _Limite(*LIMITE_API)


def _ip(request: Request) -> str:
    directa = request.client.host if request.client else "desconocida"
    if directa not in PROXIES_CONFIABLES:
        return directa
    for trozo in reversed((request.headers.get("x-forwarded-for") or "").split(",")):
        try:
            ip = str(ipaddress.ip_address(trozo.strip()))
        except ValueError:
            return directa
        if ip not in PROXIES_CONFIABLES:
            return ip
    return directa


def _error(codigo: int, que: str) -> JSONResponse:
    cabeceras = {"WWW-Authenticate": "Bearer"} if codigo == 401 else None
    return JSONResponse({"error": que}, status_code=codigo, headers=cabeceras)


class _Rechazo(Exception):
    def __init__(self, respuesta: Response):
        self.respuesta = respuesta


async def _cuerpo(request: Request) -> bytes:
    largo = request.headers.get("content-length")
    if largo and (not largo.isdigit() or int(largo) > MAX_CUERPO):
        raise _Rechazo(_error(413, "demasiado_grande"))
    trozos, total = [], 0
    async for trozo in request.stream():
        total += len(trozo)
        if total > MAX_CUERPO:
            raise _Rechazo(_error(413, "demasiado_grande"))
        trozos.append(trozo)
    return b"".join(trozos)


async def _json(request: Request) -> dict:
    try:
        datos = json.loads(await _cuerpo(request) or b"{}")
    except ValueError:
        raise _Rechazo(_error(400, "json")) from None
    if not isinstance(datos, dict):
        raise _Rechazo(_error(400, "json"))
    protocolo = datos.get("protocolo")
    if protocolo is not None and protocolo != PROTOCOLO:
        raise _Rechazo(_error(400, "protocolo"))
    return datos


def _comprobar(request: Request) -> None:
    """Límite por IP, protocolo de la cabecera y token. Lanza _Rechazo."""
    if not limite_api.permitido(_ip(request)):
        raise _Rechazo(_error(429, "demasiadas_peticiones"))
    cabecera = request.headers.get("x-perfil-protocolo")
    if cabecera is not None and cabecera.strip() != str(PROTOCOLO):
        raise _Rechazo(_error(400, "protocolo"))
    autorizacion = request.headers.get("authorization") or ""
    tipo, _, token = autorizacion.partition(" ")
    if tipo.lower() != "bearer" or not vinculo.token_valido(token.strip()):
        raise _Rechazo(_error(401, "token"))


def _con_rechazo(funcion):
    @functools.wraps(funcion)
    async def envoltura(*args, **kwargs):
        try:
            return await funcion(*args, **kwargs)
        except _Rechazo as r:
            return r.respuesta
    return envoltura


# ---------------------------------------------------------------- llamadas


@router.post("/alta")
@_con_rechazo
async def alta(request: Request):
    """Código de vinculación → token (solo se devuelve aquí; en el VPS queda su resumen)."""
    if not limite_alta.permitido(_ip(request)):
        return _error(429, "demasiados_intentos")
    datos = await _json(request)
    codigo = datos.get("codigo")
    if not isinstance(codigo, str) or not 4 <= len(codigo) <= 64:
        return _error(400, "codigo")
    conn = db.conectar(hilos=True)
    try:
        token = vinculo.canjear(conn, codigo, trabajos.ahora(), datos)
    finally:
        conn.close()
    if token is None:
        log.warning("Alta de la computadora del perfil rechazada: código no válido, caducado o ya usado")
        return _error(401, "codigo")
    log.info("Computadora del perfil vinculada")
    return JSONResponse({"token": token})


@router.post("/latido")
@_con_rechazo
async def latido(request: Request):
    _comprobar(request)
    datos = await _json(request)
    if not isinstance(datos.get("version"), str) and request.headers.get("x-perfil-version"):
        datos["version"] = request.headers.get("x-perfil-version")
    conn = db.conectar(hilos=True)
    try:
        ahora = trabajos.ahora()
        guardado = computadora.guardar_latido(conn, datos, ahora)
        return JSONResponse({"version_minima": computadora.version_minima(conn),
                             "actualizar": computadora.es_vieja(conn, guardado["version"]),
                             "cuenta_id": config.leer(conn, "perfil_cuenta_id"), "hora": iso(ahora)})
    finally:
        conn.close()


def _version_agente(request: Request, conn) -> str | None:
    cabecera = request.headers.get("x-perfil-version")
    if cabecera:
        return cabecera[:30]
    lat = computadora.ultimo_latido(conn)
    return lat.get("version") if lat else None


@router.get("/trabajo")
@_con_rechazo
async def trabajo(request: Request, espera: int = 0):
    """Sondeo largo: el siguiente trabajo, o 204 tras `espera` segundos (0–25)."""
    _comprobar(request)
    espera = max(0, min(int(espera), MAX_ESPERA_S))
    fin = time.monotonic() + espera
    while True:
        conn = db.conectar(hilos=True)
        try:
            # Agente más viejo que la versión mínima: solo se le da el trabajo de actualizarse (§6.6).
            solo = ("actualizar",) if computadora.es_vieja(conn, _version_agente(request, conn)) else None
            t = trabajos.entregar_siguiente(conn, trabajos.ahora(), solo)
        finally:
            conn.close()
        if t is not None:
            log.info("Trabajo %s (%s) entregado a la computadora", t["id"], t["tipo"])
            return JSONResponse(t)
        if time.monotonic() >= fin:
            return Response(status_code=204)
        await asyncio.sleep(min(PASO_SONDEO_S, max(0.0, fin - time.monotonic())))


@router.post("/trabajo/{tid}")
@_con_rechazo
async def resultado(request: Request, tid: int):
    """Resultado de un trabajo. Idempotente: repetirlo no cambia nada; tarde, se guarda sin cambiar nada."""
    _comprobar(request)
    datos = await _json(request)
    limpio = trabajos.validar_resultado(datos.get("resultado"))
    if limpio is None:
        return _error(400, "resultado")
    conn = db.conectar(hilos=True)
    try:
        que = trabajos.guardar_resultado(conn, tid, limpio, trabajos.ahora())
    finally:
        conn.close()
    if que == "no_existe":
        return _error(404, "no_existe")
    if que in ("no_entregado", "conflicto"):
        log.warning("Resultado del trabajo %s rechazado: %s", tid, que)
        return _error(409, que)
    if que == "tarde":
        log.warning("Resultado tardío del trabajo %s: se guarda y no cambia nada", tid)
    return JSONResponse({"estado": que})


@router.post("/trabajo/{tid}/captura")
@_con_rechazo
async def captura(request: Request, tid: int):
    """Solo la copia borrosa de la captura de un aviso (la nítida se queda en la computadora)."""
    _comprobar(request)
    png = await _cuerpo(request)
    if not png.startswith(PNG):
        return _error(400, "png")
    conn = db.conectar(hilos=True)
    try:
        t = trabajos.leer(conn, tid)
        if t is None:
            return _error(404, "no_existe")
        carpeta = config.carpeta_datos(crear=True) / "capturas" / "perfil"
        carpeta.mkdir(parents=True, exist_ok=True, mode=0o700)
        ruta = carpeta / f"trabajo-{int(tid)}.png"
        fd = os.open(ruta, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "wb") as f:
            f.write(png)
        with db.junto(conn):
            conn.execute("INSERT INTO eventos (tipo, detalle, captura, creado_en, plataforma) VALUES "
                         "('perfil_captura', ?, ?, ?, 'facebook_perfil')",
                         (f"captura borrosa del trabajo {int(tid)} ({t['tipo']})", str(ruta), iso(trabajos.ahora())))
    finally:
        conn.close()
    return JSONResponse({"guardada": True})


def ruta_zip() -> Path:
    return config.carpeta_datos().joinpath(*ARCHIVO_ZIP)


def sha256_de(ruta: Path) -> str:
    resumen = hashlib.sha256()
    with ruta.open("rb") as f:
        for trozo in iter(lambda: f.read(1024 * 1024), b""):
            resumen.update(trozo)
    return resumen.hexdigest()


def encargar_actualizacion(conn, ahora) -> int:
    """Soporte pidió actualizar la computadora: trabajo `actualizar` con la URL del zip en este mismo panel y su
    SHA-256 (lo usa `bot/agente/actualizar.py`). El zip tiene que estar en `<datos>/actualizacion/agente.zip`."""
    ruta = ruta_zip()
    if not ruta.is_file():
        raise FileNotFoundError(f"Falta el zip de la versión nueva en {ruta}")
    return trabajos.crear(conn, "actualizar", {"url": URL_ACTUALIZACION, "sha256": sha256_de(ruta)}, ahora,
                          trabajos.PLAZO_LECTURA)


@router.get("/actualizacion")
@_con_rechazo
async def actualizacion(request: Request):
    """El zip de la versión nueva, solo mientras hay un trabajo `actualizar` en curso."""
    _comprobar(request)
    conn = db.conectar(hilos=True)
    try:
        en_curso = conn.execute("SELECT 1 FROM trabajos_perfil WHERE tipo = 'actualizar' AND estado IN "
                                "('pendiente', 'entregado', 'hecho') AND creado_en > ? LIMIT 1",
                                (iso(trabajos.ahora() - trabajos.PLAZO_LECTURA * 12),)).fetchone()
    finally:
        conn.close()
    ruta = ruta_zip()
    if not en_curso or not ruta.is_file():
        return _error(404, "sin_actualizacion")
    return FileResponse(ruta, media_type="application/zip", filename="agente.zip",
                        headers={"X-SHA256": sha256_de(ruta)})
