"""`python -m bot tunel`: la Página sin VPS (decisión del usuario, 1 dic). Proceso de larga vida que:

1. Abre la puerta pública (`bot.publico`) en 127.0.0.1:8767 (PUBLICO_PUERTO): solo el webhook y las páginas legales.
2. Lanza `cloudflared` hacia ella:
   - Túnel rápido (por defecto, sin cuenta): `cloudflared tunnel --no-autoupdate --url http://127.0.0.1:8767`. La
     dirección `https://<algo>.trycloudflare.com` sale en lo que imprime cloudflared y cambia en cada arranque.
   - Túnel fijo (si hay CLOUDFLARE_TUNEL_TOKEN en el .env): `cloudflared tunnel --no-autoupdate run`, con el token en
     la variable de entorno TUNNEL_TOKEN (nunca en la línea de órdenes ni en los logs). La dirección es
     `https://<PUBLICO_DOMINIO>`.
3. Cada vez que la dirección cambia, avisa a Meta (POST /{app-id}/subscriptions, con META_APP_ID, META_APP_SECRET y
   META_VERIFY_TOKEN) y vuelve a suscribir la Página (Meta la quita tras 1 h de avisos fallidos). Lo mismo, aunque la
   dirección no cambie, cuando cloudflared vuelve a conectar tras perder la conexión o tras relanzarlo (como mucho
   una vez cada 5 min) y, por si acaso, cada 6 h. Si falla, lo apunta y lo reintenta con esperas crecientes. Nunca
   toca la cola ni los mensajes.
4. Si cloudflared muere, lo vuelve a lanzar con esperas crecientes (hasta 5 min). Si no encuentra cloudflared o la
   Página no está conectada, no falla: lo dice en el log y vuelve a mirar cada pocos minutos.

Estado en la tabla `telemetria` (lo lee el panel, Conexión, y la alerta `alertas.revisar_tunel`): `tunel_latido`,
`tunel_url`, `tunel_url_desde`, `tunel_sin_url_desde`, `tunel_modo`, `tunel_aviso`, `tunel_meta_url`,
`tunel_meta_en`, `tunel_meta_error` y `tunel_meta_desde` (desde cuándo se intenta darle a Meta la dirección
actual, con META_APP_ID puesto: el plazo de la alerta cuenta desde ahí). Log propio: logs/tunel.log.
"""

from __future__ import annotations

import logging
import os
import re
import shutil
import socket
import subprocess
import threading
import time
from collections import deque
from datetime import UTC, datetime
from pathlib import Path

import httpx

from bot import config, db, publico
from bot.ritmo import iso

log = logging.getLogger("bot.tunel")

VAR_BINARIO = "BOT_FB_CLOUDFLARED"
# La dirección del túnel rápido. «api.trycloudflare.com» sale en los errores de cloudflared: no es la del túnel.
RE_URL_RAPIDA = re.compile(r"https://(?!api\.)[a-z0-9]+(?:-[a-z0-9]+)*\.trycloudflare\.com\b")
RE_CONECTADO = re.compile(r"Registered tunnel connection", re.IGNORECASE)
# cloudflared perdió (al menos una) conexión con Cloudflare. Si después vuelve «Registered…», es una reconexión.
RE_PERDIDA = re.compile(r"Unregistered tunnel connection|Connection terminated|Serve tunnel error|"
                        r"failed to serve tunnel connection|Retrying connection in|Lost connection", re.IGNORECASE)

ESPERA_URL = 60.0  # segundos para que cloudflared diga la dirección del túnel rápido
ESPERA_CONEXION = 20.0  # sin la línea «Registered tunnel connection», se da por conectado pasado este tiempo
ESPERA_SIN_NADA = 180.0  # sin cloudflared o sin Página: se vuelve a mirar cada 3 min
ESPERAS_REINICIO = (5.0, 15.0, 30.0, 60.0, 120.0, 300.0)  # cloudflared se cae: hasta 5 min entre intentos
ESPERAS_META = (10.0, 30.0, 60.0, 120.0, 300.0)  # Meta no acepta la dirección (aún no la ve): hasta 5 min
CADA_RESUSCRIBIR = 6 * 3600.0  # aunque todo vaya bien, se vuelve a suscribir cada 6 h (no hace daño)
MIN_RESUSCRIBIR = 300.0  # tras una reconexión: como mucho una suscripción cada 5 min (cloudflared que va y viene)
ESTABLE = 300.0  # cloudflared que aguantó 5 min: la siguiente caída vuelve a empezar por la espera corta
CADA_LATIDO = 60.0
PASO = 2.0

# Claves de `telemetria`.
LATIDO, URL, URL_DESDE, SIN_URL_DESDE = "tunel_latido", "tunel_url", "tunel_url_desde", "tunel_sin_url_desde"
MODO, AVISO = "tunel_modo", "tunel_aviso"
META_URL, META_EN, META_ERROR = "tunel_meta_url", "tunel_meta_en", "tunel_meta_error"
META_DESDE = "tunel_meta_desde"
CLAVES = (LATIDO, URL, URL_DESDE, SIN_URL_DESDE, MODO, AVISO, META_URL, META_EN, META_ERROR, META_DESDE)


# ---------------------------------------------------------------- dónde está cloudflared y cómo se lanza


def _ejecutable(ruta: Path) -> bool:
    return ruta.is_file() and (os.name == "nt" or os.access(ruta, os.X_OK))


def ruta_cloudflared() -> Path | None:
    """El programa cloudflared, en este orden: BOT_FB_CLOUDFLARED; <carpeta de datos>/bin/cloudflared(.exe) (lo
    descarga el instalador); el PATH. None si no está en ningún sitio."""
    propia = os.environ.get(VAR_BINARIO)
    if propia and _ejecutable(Path(propia)):
        return Path(propia)
    nombre = "cloudflared.exe" if os.name == "nt" else "cloudflared"
    descargado = config.carpeta_datos() / "bin" / nombre
    if _ejecutable(descargado):
        return descargado
    en_path = shutil.which("cloudflared")
    return Path(en_path) if en_path else None


def token_tunel() -> str:
    """CLOUDFLARE_TUNEL_TOKEN del .env (o del entorno): solo con un túnel fijo."""
    return (os.environ.get("CLOUDFLARE_TUNEL_TOKEN") or config.cargar_secretos().get("CLOUDFLARE_TUNEL_TOKEN")
            or "").strip()


def orden(binario: Path, puerto: int, fijo: bool) -> list[str]:
    """La línea de órdenes de cloudflared. Nunca lleva el token (va en TUNNEL_TOKEN)."""
    if fijo:
        return [str(binario), "tunnel", "--no-autoupdate", "run"]
    return [str(binario), "tunnel", "--no-autoupdate", "--url", f"http://{publico.HOST}:{puerto}"]


def entorno(token: str | None) -> dict[str, str]:
    """El entorno de cloudflared: el de este proceso, sin un TUNNEL_TOKEN heredado, y con el token del túnel fijo."""
    env = {k: v for k, v in os.environ.items() if k != "TUNNEL_TOKEN"}
    if token:
        env["TUNNEL_TOKEN"] = token
    return env


def pagina_conectada() -> bool:
    secretos = config.cargar_secretos()
    return bool(secretos.get("META_PAGE_ID") and secretos.get("META_PAGE_TOKEN"))


# ---------------------------------------------------------------- estado en `telemetria`


def leer_estado(conn) -> dict[str, str]:
    """Lo que se sabe del túnel (claves de CLAVES que existan)."""
    marcas = ",".join("?" * len(CLAVES))
    return {f[0]: f[1] for f in conn.execute(f"SELECT clave, valor FROM telemetria WHERE clave IN ({marcas})",
                                             CLAVES)}


def _poner(cambios: dict[str, str | None]) -> None:
    """Escribe en `telemetria` (None = borrar). Con su propia conexión, corta: la base la comparten varios procesos."""
    try:
        conn = db.conectar()
        try:
            with conn:
                for clave, valor in cambios.items():
                    if valor is None:
                        conn.execute("DELETE FROM telemetria WHERE clave = ?", (clave,))
                    else:
                        conn.execute("INSERT INTO telemetria (clave, valor) VALUES (?, ?) ON CONFLICT(clave) DO "
                                     "UPDATE SET valor = excluded.valor", (clave, valor))
        finally:
            conn.close()
    except Exception:
        log.exception("No se pudo apuntar el estado del túnel en la base")


def _evento(tipo: str, detalle: str) -> None:
    try:
        conn = db.conectar()
        try:
            with conn:
                conn.execute("INSERT INTO eventos (tipo, detalle, creado_en) VALUES (?, ?, ?)",
                             (tipo, detalle[:500], iso(datetime.now(UTC))))
        finally:
            conn.close()
    except Exception:
        log.exception("No se pudo apuntar el evento %s", tipo)


# ---------------------------------------------------------------- el proceso cloudflared


class Cloudflared:
    """cloudflared en marcha. Un hilo lee todo lo que imprime (si no, se bloquearía) y busca la dirección del túnel
    rápido y la línea de «conectado». Se guardan las últimas líneas, sin el token, para el log si se cae."""

    def __init__(self, orden_: list[str], env: dict[str, str], secreto: str | None = None):
        self._secreto = secreto
        extra = {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}
        self.proceso = subprocess.Popen(orden_, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                        stderr=subprocess.STDOUT, env=env, text=True, encoding="utf-8",
                                        errors="replace", bufsize=1, **extra)
        self.url: str | None = None
        self.conectado = False
        self.reconexiones = 0  # veces que volvió a conectar tras perder la conexión
        self._perdida = False
        self.ultimas: deque[str] = deque(maxlen=20)
        self._hilo = threading.Thread(target=self._leer, name="cloudflared-salida", daemon=True)
        self._hilo.start()

    def limpio(self, linea: str) -> str:
        linea = linea.rstrip()[:500]
        return linea.replace(self._secreto, "***") if self._secreto else linea

    def _leer(self) -> None:
        try:
            for linea in self.proceso.stdout:
                linea = self.limpio(linea)
                self.ultimas.append(linea)
                if self.url is None and (m := RE_URL_RAPIDA.search(linea)):
                    self.url = m.group(0)
                if RE_PERDIDA.search(linea):
                    self._perdida = True
                elif RE_CONECTADO.search(linea):
                    if self._perdida:
                        self.reconexiones += 1
                        self._perdida = False
                    self.conectado = True
        except (OSError, ValueError):
            pass

    def vivo(self) -> bool:
        return self.proceso.poll() is None

    def codigo(self) -> int | None:
        return self.proceso.poll()

    def parar(self, espera: float = 10.0) -> None:
        if self.vivo():
            self.proceso.terminate()
            try:
                self.proceso.wait(espera)
            except subprocess.TimeoutExpired:
                self.proceso.kill()
                self.proceso.wait(espera)
        self._hilo.join(2)


# ---------------------------------------------------------------- la puerta pública (uvicorn en un hilo)


class Puerta:
    """`bot.publico` en 127.0.0.1:<puerto>, en un hilo. Abrir el puerto es también el candado: un segundo
    «tunel» no puede abrirlo y no llega a lanzar otro cloudflared."""

    def __init__(self, puerto: int):
        self.puerto = puerto
        self._servidor = None
        self._hilo: threading.Thread | None = None

    def abrir(self, espera: float = 15.0) -> None:
        import uvicorn

        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            sock.bind((publico.HOST, self.puerto))
            sock.listen(128)
        except OSError:
            sock.close()
            raise
        self.puerto = sock.getsockname()[1]
        cfg = uvicorn.Config(publico.crear_app(), log_level="warning", access_log=False, proxy_headers=False)
        self._servidor = uvicorn.Server(cfg)
        self._hilo = threading.Thread(target=self._servidor.run, kwargs={"sockets": [sock]}, name="puerta",
                                      daemon=True)
        self._hilo.start()
        limite = time.monotonic() + espera
        while not self._servidor.started and self._hilo.is_alive() and time.monotonic() < limite:
            time.sleep(0.05)
        if not self._servidor.started:
            raise OSError(f"la puerta pública no arrancó en {publico.HOST}:{self.puerto}")

    def viva(self) -> bool:
        return self._hilo is not None and self._hilo.is_alive()

    def responde(self) -> bool:
        try:
            # Sin el proxy del sistema (trust_env=False): 127.0.0.1 es esta computadora.
            r = httpx.get(f"http://{publico.HOST}:{self.puerto}/salud", timeout=5.0, trust_env=False)
        except httpx.HTTPError:
            return False
        return r.status_code == 200

    def cerrar(self) -> None:
        if self._servidor is not None:
            self._servidor.should_exit = True
        if self._hilo is not None:
            self._hilo.join(10)


# ---------------------------------------------------------------- el bucle


def _explicar(e: Exception) -> str:
    from bot import graph

    if isinstance(e, graph.GraphError):
        return f"Meta dijo que no ({e.codigo}): {e.mensaje}"[:300]
    if isinstance(e, graph.ErrorRed):
        return f"sin respuesta de Meta: {e.mensaje}"[:300]
    return f"{type(e).__name__}: {e}"[:300]


class Tunel:
    """El estado del túnel. `paso()` hace una vuelta sin esperar y devuelve cuántos segundos esperar hasta la
    siguiente (así los tests lo llevan paso a paso)."""

    def __init__(self, puerta, lanzar=Cloudflared, transport: httpx.BaseTransport | None = None, reloj=time.monotonic):
        self.puerta = puerta
        self._lanzar = lanzar
        self._transport = transport
        self._reloj = reloj
        self.cf = None
        self.url: str | None = None
        self.fijo = False
        self._lanzado_en = 0.0
        self._fallos = 0
        self._proximo_arranque = 0.0
        self._fallos_meta = 0
        self._proximo_meta = 0.0
        self.meta_url: str | None = None  # la dirección que Meta ya tiene (en este arranque)
        self._suscrito_en: float | None = None  # última suscripción buena (reloj de este proceso)
        self._resuscribir = False  # cloudflared volvió a conectar: toca suscribir otra vez
        self._reconexiones_vistas = 0
        self._meta_desde_puesto = False
        self._ultimo_latido: float | None = None
        self._aviso: str | None = None
        self._dicho_sin_app = False
        _poner({URL: None, URL_DESDE: None, SIN_URL_DESDE: iso(datetime.now(UTC))})

    # ---- estado

    def _avisar(self, texto: str | None, nivel: int = logging.WARNING) -> None:
        """Lo que impide tener túnel, una vez por cambio (no en cada vuelta)."""
        if texto != self._aviso:
            self._aviso = texto
            if texto:
                log.log(nivel, texto)
            _poner({AVISO: texto})

    def _latido(self, ahora: float) -> None:
        if self._ultimo_latido is None or ahora - self._ultimo_latido >= CADA_LATIDO:
            self._ultimo_latido = ahora
            _poner({LATIDO: iso(datetime.now(UTC))})

    def _poner_url(self, url: str | None) -> None:
        self.url = url
        self._meta_desde_puesto = False
        momento = iso(datetime.now(UTC))
        if url:
            _poner({URL: url, URL_DESDE: momento, SIN_URL_DESDE: None, META_DESDE: None})
        else:
            _poner({URL: None, URL_DESDE: None, SIN_URL_DESDE: momento, META_DESDE: None})

    # ---- cloudflared

    def _motivo_para_no_arrancar(self) -> str | None:
        if not pagina_conectada():
            return ("La Página no está conectada (falta el Page ID o el token en Conexión): el túnel no se abre. "
                    f"Se vuelve a mirar cada {int(ESPERA_SIN_NADA // 60)} min.")
        if ruta_cloudflared() is None:
            return (f"No se encuentra cloudflared (ni en {VAR_BINARIO}, ni en la carpeta bin de los datos, ni en el "
                    f"PATH): la Página no recibe comentarios. Se vuelve a mirar cada {int(ESPERA_SIN_NADA // 60)} min.")
        if token_tunel() and not publico.dominio_fijo():
            return ("Hay un túnel fijo (CLOUDFLARE_TUNEL_TOKEN) pero falta su dominio (PUBLICO_DOMINIO en el .env): "
                    "sin él no se sabe la dirección para Meta.")
        return None

    def _arrancar(self, ahora: float) -> None:
        token = token_tunel()
        self.fijo = bool(token)
        binario = ruta_cloudflared()
        try:
            self.cf = self._lanzar(orden(binario, self.puerta.puerto, self.fijo), entorno(token), token or None)
        except OSError as e:
            log.error("No se pudo lanzar cloudflared (%s): %s", binario, type(e).__name__)
            self.cf = None
            self._programar_reinicio(ahora)
            return
        self._lanzado_en = ahora
        self._reconexiones_vistas = 0
        _poner({MODO: "fijo" if self.fijo else "rapido"})
        log.info("cloudflared lanzado (túnel %s) hacia %s:%s", "fijo" if self.fijo else "rápido", publico.HOST,
                 self.puerta.puerto)

    def _programar_reinicio(self, ahora: float) -> None:
        self._fallos += 1
        espera = ESPERAS_REINICIO[min(self._fallos, len(ESPERAS_REINICIO)) - 1]
        self._proximo_arranque = ahora + espera
        log.info("Se vuelve a lanzar cloudflared en %s s", int(espera))

    def _caido(self, ahora: float, motivo: str) -> None:
        cf, self.cf = self.cf, None
        if cf is not None:
            cf.parar()
            ultimas = " | ".join(list(cf.ultimas)[-5:])
            log.warning("%s (código %s). Últimas líneas: %s", motivo, cf.codigo(), ultimas or "(nada)")
        if ahora - self._lanzado_en >= ESTABLE:
            self._fallos = 0
        if self.meta_url:  # al volver (aunque sea la misma dirección, túnel fijo), se suscribe otra vez
            self._resuscribir = True
        if self.url:
            self._poner_url(None)
        self._programar_reinicio(ahora)

    # ---- Meta

    def _toca_meta(self, ahora: float) -> str | None:
        """Qué toca con Meta: «nueva» (dirección que Meta aún no tiene), «renovar» (misma dirección, tras una
        reconexión o cada 6 h) o nada. Siempre respetando la espera de reintento."""
        if not self.url or ahora < self._proximo_meta:
            return None
        if self.meta_url != self.url or self._suscrito_en is None:
            return "nueva"
        hace = ahora - self._suscrito_en
        if (self._resuscribir and hace >= MIN_RESUSCRIBIR) or hace >= CADA_RESUSCRIBIR:
            return "renovar"
        return None

    def _avisar_meta(self, ahora: float) -> None:
        from bot import graph

        que = self._toca_meta(ahora)
        if que is None:
            return
        secretos = config.cargar_secretos()
        app_id, app_secret = secretos.get("META_APP_ID"), secretos.get("META_APP_SECRET")
        verify = secretos.get("META_VERIFY_TOKEN")
        if not (app_id and app_secret and verify):
            if not self._dicho_sin_app:
                self._dicho_sin_app = True
                log.warning("Falta META_APP_ID, META_APP_SECRET o META_VERIFY_TOKEN: el bot no puede decirle a Meta "
                            "la dirección nueva del túnel (%s/webhook). Ponla a mano en la app de Meta o completa "
                            "Conexión.", self.url)
            if self._meta_desde_puesto:
                self._meta_desde_puesto = False
                _poner({META_DESDE: None})
            self._proximo_meta = ahora + ESPERA_SIN_NADA
            return
        self._dicho_sin_app = False
        if que == "nueva" and not self._meta_desde_puesto:  # el plazo de la alerta cuenta desde el primer intento
            self._meta_desde_puesto = True
            _poner({META_DESDE: iso(datetime.now(UTC))})
        if not self.puerta.responde():  # Meta comprueba la dirección con un GET al webhook: tiene que contestar ya
            log.warning("La puerta pública no responde todavía: se espera para avisar a Meta")
            self._fallo_meta(ahora, "la puerta pública del bot no responde")
            return
        callback = f"{self.url}/webhook"
        try:
            graph.suscribir_app(app_id, app_secret, callback, verify,
                                secretos.get("GRAPH_VERSION") or graph.VERSION_POR_DEFECTO, transport=self._transport)
        except Exception as e:  # noqa: BLE001 — GraphError, ErrorRed, SinSecretos…: se apunta y se reintenta
            self._fallo_meta(ahora, _explicar(e))
            return
        self.meta_url, self._fallos_meta = self.url, 0
        self._suscrito_en, self._resuscribir = ahora, False
        self._meta_desde_puesto = False
        _poner({META_URL: self.url, META_EN: iso(datetime.now(UTC)), META_ERROR: None, META_DESDE: None})
        if que == "nueva":
            log.info("Meta ya tiene la dirección del webhook: %s", callback)
            _evento("webhook_suscrito", f"Meta tiene la dirección nueva del túnel: {callback}")
        else:
            log.info("Suscripción a Meta renovada (misma dirección): %s", callback)
        # Tras 1 h de avisos fallidos Meta quita la suscripción de la Página: se vuelve a suscribir (no hace daño).
        try:
            g = graph.desde_entorno(transport=self._transport)
            try:
                g.suscribir_pagina()
            finally:
                g.cerrar()
        except Exception as e:  # noqa: BLE001
            texto = _explicar(e)
            log.warning("No se pudo volver a suscribir la Página al webhook: %s", texto)
            _evento("webhook_error", "no se pudo volver a suscribir la Página tras cambiar el túnel: " + texto)

    def _fallo_meta(self, ahora: float, texto: str) -> None:
        self._fallos_meta += 1
        espera = ESPERAS_META[min(self._fallos_meta, len(ESPERAS_META)) - 1]
        self._proximo_meta = ahora + espera
        log.warning("No se pudo avisar a Meta de la dirección del túnel (intento %s; otra vez en %s s): %s",
                    self._fallos_meta, int(espera), texto)
        _poner({META_ERROR: texto})

    # ---- una vuelta

    def paso(self) -> float:
        ahora = self._reloj()
        self._latido(ahora)
        if self.cf is not None and not self.cf.vivo():
            self._caido(ahora, "cloudflared se ha parado")
        if self.cf is not None and (vistas := getattr(self.cf, "reconexiones", 0)) > self._reconexiones_vistas:
            self._reconexiones_vistas = vistas
            log.info("cloudflared volvió a conectar tras perder la conexión")
            if self.meta_url:
                self._resuscribir = True
        if self.cf is None:
            if ahora < self._proximo_arranque:
                return min(PASO, self._proximo_arranque - ahora)
            motivo = self._motivo_para_no_arrancar()
            if motivo:
                self._avisar(motivo)
                if not pagina_conectada():  # sin Página no hay túnel que esperar: la alerta no cuenta este rato
                    _poner({SIN_URL_DESDE: iso(datetime.now(UTC))})
                self._proximo_arranque = ahora + ESPERA_SIN_NADA
                return PASO
            self._avisar(None)
            self._arrancar(ahora)
            if self.cf is None:
                return PASO
        if self.url is None:
            listo = self.cf.conectado or ahora - self._lanzado_en >= ESPERA_CONEXION
            url = f"https://{publico.dominio_fijo()}" if self.fijo else self.cf.url
            if url and listo:
                self._poner_url(url)
                log.info("Túnel listo: %s", url)
            elif ahora - self._lanzado_en >= ESPERA_URL:
                self._caido(ahora, f"cloudflared no dio la dirección del túnel en {int(ESPERA_URL)} s")
                return PASO
        self._avisar_meta(ahora)
        return PASO

    def bucle(self, parar: threading.Event) -> bool:
        """False si se murió la puerta pública: sin ella el webhook no llega, así que `tunel` sale con error y su
        supervisor (tarea de Windows, launchd o systemd) lo vuelve a abrir entero."""
        while not parar.is_set():
            if not getattr(self.puerta, "viva", lambda: True)():
                log.error("La puerta pública (%s:%s) se ha parado: se cierra el túnel para volver a empezar",
                          publico.HOST, self.puerta.puerto)
                return False
            try:
                espera = self.paso()
            except Exception:
                log.exception("Fallo en el bucle del túnel")
                espera = 30.0
            parar.wait(max(0.1, espera))
        return True

    def cerrar(self) -> None:
        if self.cf is not None:
            self.cf.parar()
            self.cf = None
        self._poner_url(None)


def main() -> int:  # pragma: no cover — lo prueban tests/test_tunel.py por partes
    """La orden `python -m bot tunel`. SIGTERM o Ctrl+C: cierra cloudflared y la puerta, y sale."""
    import signal
    import sys

    from bot import registro

    registro.configurar(config.carpeta_datos(crear=True) / "logs", nombre="tunel.log")
    db.preparar().close()
    puerta = Puerta(publico.puerto())
    try:
        puerta.abrir()
    except OSError as e:
        print(f"No se pudo abrir la puerta pública en {publico.HOST}:{puerta.puerto}: {e}. ¿Ya hay otro «tunel» "
              "en marcha?", file=sys.stderr)
        log.error("No se pudo abrir la puerta pública en %s:%s (%s): ¿otro «tunel» en marcha?", publico.HOST,
                  puerta.puerto, type(e).__name__)
        return 3
    log.info("Puerta pública abierta en http://%s:%s", publico.HOST, puerta.puerto)
    parar = threading.Event()

    def senal(numero, _marco):
        log.info("Señal %s: parando el túnel", numero)
        parar.set()

    signal.signal(signal.SIGTERM, senal)
    signal.signal(signal.SIGINT, senal)
    tunel = Tunel(puerta)
    codigo = 0
    try:
        if not tunel.bucle(parar):
            codigo = 1
    except KeyboardInterrupt:
        log.info("Túnel parado a mano")
    finally:
        tunel.cerrar()
        puerta.cerrar()
    return codigo
