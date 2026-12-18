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
import re
import secrets
import threading
import time
import zipfile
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
CLAVE_BASE_ID = "base_id"  # telemetria: id aleatorio y fijo de esta base (CONTRATOS §15.4)


def base_id(conn) -> str:
    """Id de esta base de datos: se crea la primera vez (al azar) y ya no cambia. Va en cada trabajo para que el agente
    ligue su diario a esta base: si la base se cambia por otra, el agente no confunde sus ids con los de la vieja."""
    fila = conn.execute("SELECT valor FROM telemetria WHERE clave = ?", (CLAVE_BASE_ID,)).fetchone()
    if fila and fila[0]:
        return fila[0]
    with db.junto(conn, inmediata=True):
        conn.execute("INSERT OR IGNORE INTO telemetria (clave, valor) VALUES (?, ?)",
                     (CLAVE_BASE_ID, secrets.token_hex(16)))
    return conn.execute("SELECT valor FROM telemetria WHERE clave = ?", (CLAVE_BASE_ID,)).fetchone()[0]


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
# La base va en otro hilo (asyncio.to_thread): con SQLite ocupado espera hasta 10 s y no debe congelar el panel.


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
    def canjear():
        conn = db.conectar(hilos=True)
        try:
            return vinculo.canjear(conn, codigo, trabajos.ahora(), datos)
        finally:
            conn.close()

    token = await asyncio.to_thread(canjear)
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

    def guardar():
        conn = db.conectar(hilos=True)
        try:
            ahora = trabajos.ahora()
            guardado = computadora.guardar_latido(conn, datos, ahora)
            return {"version_minima": computadora.version_minima(conn),
                    "actualizar": computadora.es_vieja(conn, guardado["version"]),
                    "cuenta_id": config.leer(conn, "perfil_cuenta_id"), "hora": iso(ahora)}
        finally:
            conn.close()

    return JSONResponse(await asyncio.to_thread(guardar))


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

    def siguiente():
        conn = db.conectar(hilos=True)
        try:
            # Agente más viejo que la versión mínima: solo se le da el trabajo de actualizarse (§6.6).
            solo = ("actualizar",) if computadora.es_vieja(conn, _version_agente(request, conn)) else None
            t = trabajos.entregar_siguiente(conn, trabajos.ahora(), solo)
            if t is not None:
                t["base_id"] = base_id(conn)
            return t
        finally:
            conn.close()

    while True:
        t = await asyncio.to_thread(siguiente)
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
    def guardar():
        conn = db.conectar(hilos=True)
        try:
            return trabajos.guardar_resultado(conn, tid, limpio, trabajos.ahora())
        finally:
            conn.close()

    que = await asyncio.to_thread(guardar)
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
    def guardar() -> bool:
        conn = db.conectar(hilos=True)
        try:
            t = trabajos.leer(conn, tid)
            if t is None:
                return False
            carpeta = config.carpeta_datos(crear=True) / "capturas" / "perfil"
            carpeta.mkdir(parents=True, exist_ok=True, mode=0o700)
            ruta = carpeta / f"trabajo-{int(tid)}.png"
            fd = os.open(ruta, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "wb") as f:
                f.write(png)
            with db.junto(conn):
                conn.execute("INSERT INTO eventos (tipo, detalle, captura, creado_en, plataforma) VALUES "
                             "('perfil_captura', ?, ?, ?, 'facebook_perfil')",
                             (f"captura borrosa del trabajo {int(tid)} ({t['tipo']})", str(ruta),
                              iso(trabajos.ahora())))
            return True
        finally:
            conn.close()

    if not await asyncio.to_thread(guardar):
        return _error(404, "no_existe")
    return JSONResponse({"guardada": True})


def ruta_zip() -> Path:
    return config.carpeta_datos().joinpath(*ARCHIVO_ZIP)


def sha256_de(ruta: Path) -> str:
    resumen = hashlib.sha256()
    with ruta.open("rb") as f:
        for trozo in iter(lambda: f.read(1024 * 1024), b""):
            resumen.update(trozo)
    return resumen.hexdigest()


def encargar_actualizacion(conn, ahora) -> int | None:
    """Soporte pidió actualizar la computadora: trabajo `actualizar` con la URL del zip en este mismo panel y su
    SHA-256 (lo usa `bot/agente/actualizar.py`). El zip tiene que estar en `<datos>/actualizacion/agente.zip`.
    None si ya hay una actualización en curso (no se encargan dos)."""
    ruta = ruta_zip()
    if not ruta.is_file():
        raise FileNotFoundError(f"Falta el zip de la versión nueva en {ruta}")
    return trabajos.encargar_del_panel(conn, "actualizar", {"url": URL_ACTUALIZACION, "sha256": sha256_de(ruta)},
                                       ahora, trabajos.PLAZO_LECTURA)


# ---------------------------------------------------------------- zip de la versión nueva (lo sube Soporte)

MAX_ZIP = 50 * 1024 * 1024
MAX_ENTRADAS_ZIP = 20_000
ARCHIVO_DATOS_ZIP = "agente.json"


class ZipNoValido(ValueError):
    """El archivo subido no vale como versión nueva (el texto se enseña en el panel)."""


def nombre_saneado(nombre: str | None) -> str:
    """Solo el nombre final, con letras, números, punto, guion y guion bajo (para enseñarlo, nunca como ruta)."""
    base = re.split(r"[\\/]", nombre or "")[-1]
    limpio = re.sub(r"[^A-Za-z0-9._-]", "_", base).strip("._")[:80]
    return limpio or "agente.zip"


def _comprobar_zip(ruta: Path) -> None:
    try:
        with zipfile.ZipFile(ruta) as z:
            nombres = z.namelist()
    except (zipfile.BadZipFile, OSError, ValueError) as e:
        raise ZipNoValido("El archivo no es un .zip válido.") from e
    if not nombres:
        raise ZipNoValido("El .zip está vacío.")
    if len(nombres) > MAX_ENTRADAS_ZIP:
        raise ZipNoValido("El .zip tiene demasiados archivos.")
    for n in nombres:
        partes = n.replace("\\", "/").split("/")
        if n.startswith(("/", "\\")) or ".." in partes or re.match(r"^[A-Za-z]:", n):
            raise ZipNoValido("El .zip tiene rutas no permitidas.")


def zip_en_uso(conn) -> bool:
    """¿Puede el agente estar bajando el zip? Un `actualizar` pendiente o entregado, o «hecho» hace poco: «hecho»
    solo dice que la descarga se lanzó en segundo plano (la misma ventana en la que se sirve el zip)."""
    return conn.execute("SELECT 1 FROM trabajos_perfil WHERE tipo = 'actualizar' AND estado IN "
                        "('pendiente', 'entregado', 'hecho') AND creado_en > ? LIMIT 1",
                        (iso(trabajos.ahora() - trabajos.PLAZO_LECTURA * 12),)).fetchone() is not None


def guardar_zip(fuente, nombre: str | None, momento, en_uso=None) -> dict:
    """Guarda el zip que sube Soporte en `<datos>/actualizacion/agente.zip` (nunca en el código) y apunta su nombre,
    tamaño y SHA-256. Lanza ZipNoValido (y no toca el zip anterior) si no es .zip, pasa de MAX_ZIP, está mal o
    `en_uso()` dice, justo antes de cambiarlo, que el agente puede estar bajando el anterior."""
    if not (nombre or "").lower().endswith(".zip"):
        raise ZipNoValido("Solo se admite un archivo .zip.")
    destino = ruta_zip()
    destino.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    tmp = destino.with_name(f".subiendo-{secrets.token_hex(8)}.zip")
    resumen, total = hashlib.sha256(), 0
    try:
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as f:
            for trozo in iter(lambda: fuente.read(1024 * 1024), b""):
                total += len(trozo)
                if total > MAX_ZIP:
                    raise ZipNoValido(f"El .zip pasa de {MAX_ZIP // (1024 * 1024)} MB.")
                resumen.update(trozo)
                f.write(trozo)
        _comprobar_zip(tmp)
        if en_uso is not None and en_uso():  # revisión P5, D5: se pidió actualizar mientras subía
            raise ZipNoValido("Mientras tanto se pidió una actualización: espera a que termine y vuelve a subirlo.")
        os.replace(tmp, destino)
    finally:
        tmp.unlink(missing_ok=True)
    datos = {"nombre": nombre_saneado(nombre), "tam": total, "sha256": resumen.hexdigest(), "subido_en": iso(momento)}
    archivo = destino.with_name(ARCHIVO_DATOS_ZIP)
    archivo.write_text(json.dumps(datos), encoding="utf-8")
    return datos


def zip_guardado() -> dict | None:
    """El zip que hay ahora para actualizar: {nombre, tam, sha256, subido_en}, o None."""
    ruta = ruta_zip()
    if not ruta.is_file():
        return None
    try:
        datos = json.loads(ruta.with_name(ARCHIVO_DATOS_ZIP).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        datos = {}
    if not isinstance(datos, dict):
        datos = {}
    sha = sha256_de(ruta)
    if datos.get("sha256") != sha:  # puesto a mano en la carpeta: se enseña lo que hay de verdad
        datos = {"nombre": "agente.zip", "subido_en": None}
    return {"nombre": str(datos.get("nombre") or "agente.zip")[:80], "tam": ruta.stat().st_size, "sha256": sha,
            "subido_en": datos.get("subido_en")}


@router.get("/actualizacion")
@_con_rechazo
async def actualizacion(request: Request):
    """El zip de la versión nueva, solo mientras hay un trabajo `actualizar` en curso."""
    _comprobar(request)

    def mirar() -> bool:
        conn = db.conectar(hilos=True)
        try:
            return zip_en_uso(conn)
        finally:
            conn.close()

    en_curso = await asyncio.to_thread(mirar)
    ruta = ruta_zip()
    if not en_curso or not ruta.is_file():
        return _error(404, "sin_actualizacion")
    return FileResponse(ruta, media_type="application/zip", filename="agente.zip",
                        headers={"X-SHA256": sha256_de(ruta)})
