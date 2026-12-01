"""Cliente HTTP del agente para la API del VPS (`/api/perfil/*`, DISENO-PERFIL.md §2.7).

- HTTPS con `Authorization: Bearer <token>`. Cada petición lleva el protocolo y la versión del agente
  (cabeceras `X-Perfil-Protocolo` y `X-Perfil-Version`, y también dentro de cada cuerpo JSON).
- El token nunca sale en un log ni en un mensaje de error.
- Errores: `SinAutorizacion` (401/403: token malo o desvinculado), `VpsCaido` (sin conexión, tiempo agotado o 5xx),
  `RespuestaRara` (otra cosa inesperada). Ninguno toca Facebook: solo dicen qué hacer con el VPS.
"""

from __future__ import annotations

import logging
from typing import Any

import httpx

from bot.agente import PROTOCOLO, VERSION
from bot.agente.trabajos import Trabajo, TrabajoInvalido

log = logging.getLogger("bot.agente.cliente")

ESPERA_SONDEO_S = 25  # sondeo largo: el VPS contesta con un trabajo o con 204 pasado este tiempo
MAX_CAPTURA = 2 * 1024 * 1024  # el VPS no acepta cuerpos de más de 2 MB


def _es_local(url: str) -> bool:
    """¿127.0.0.1, localhost o ::1?"""
    import ipaddress
    from urllib.parse import urlsplit

    host = (urlsplit(url).hostname or "").lower()
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


class ErrorVps(Exception):
    pass


class SinAutorizacion(ErrorVps):
    """401/403: el token no vale (desvinculado o vinculado a otra computadora). Hay que volver a vincular."""


class VpsCaido(ErrorVps):
    """No se llega al VPS (sin internet, VPS apagado, Caddy caído) o contesta 5xx."""


class RespuestaRara(ErrorVps):
    """El VPS contestó algo que el agente no entiende (otro protocolo, JSON roto…)."""


class Cliente:
    def __init__(self, url: str, token: str, transport: httpx.BaseTransport | None = None,
                 espera_sondeo_s: float = ESPERA_SONDEO_S, timeout_s: float = 20.0):
        url = (url or "").strip().rstrip("/")
        if not url.startswith(("https://", "http://127.0.0.1", "http://localhost")):
            # Solo HTTPS (Caddy). http solo para pruebas en la propia computadora.
            raise ValueError("La dirección del panel tiene que empezar por https://")
        self.url = url
        self._token = token or ""
        self.espera_sondeo_s = espera_sondeo_s
        self._http = httpx.Client(
            base_url=url, transport=transport, follow_redirects=False,
            # El panel en esta computadora (modo «todo»): sin el proxy del sistema (la petición lleva el token).
            trust_env=not _es_local(url),
            timeout=httpx.Timeout(timeout_s, connect=10.0),
            headers={"X-Perfil-Protocolo": str(PROTOCOLO), "X-Perfil-Version": VERSION,
                     "User-Agent": f"bot-facebook-agente/{VERSION}"},
        )

    def __repr__(self) -> str:  # nunca el token
        return f"Cliente({self.url!r})"

    def cerrar(self) -> None:
        self._http.close()

    # ------------------------------------------------------------ llamada común

    def _llamar(self, metodo: str, ruta: str, *, json: dict | None = None, params: dict | None = None,
                contenido: bytes | None = None, tipo: str | None = None, timeout: float | None = None,
                autorizado: bool = True) -> httpx.Response:
        cabeceras = {}
        if autorizado:
            cabeceras["Authorization"] = f"Bearer {self._token}"
        if tipo:
            cabeceras["Content-Type"] = tipo
        if json is not None:
            json = {"protocolo": PROTOCOLO, "version": VERSION, **json}
        try:
            r = self._http.request(metodo, ruta, json=json, params=params, content=contenido, headers=cabeceras,
                                   timeout=timeout if timeout is not None else httpx.USE_CLIENT_DEFAULT)
        except httpx.HTTPError as e:
            raise VpsCaido(f"No se llega al VPS ({type(e).__name__})") from None
        if r.status_code in (401, 403):
            raise SinAutorizacion(f"El VPS no acepta el token ({r.status_code}): hay que volver a vincular")
        if r.status_code >= 500 or r.status_code == 429:
            raise VpsCaido(f"El VPS contestó {r.status_code}")
        return r

    @staticmethod
    def _json(r: httpx.Response) -> Any:
        try:
            return r.json()
        except ValueError:
            raise RespuestaRara(f"El VPS contestó {r.status_code} sin JSON") from None

    # ------------------------------------------------------------ API

    def alta(self, codigo: str, datos: dict | None = None) -> str:
        """Código de vinculación → token (no se escribe en ningún log). Lo usa el instalador."""
        r = self._llamar("POST", "/api/perfil/alta", json={"codigo": codigo, **(datos or {})}, autorizado=False)
        if r.status_code != 200:
            raise RespuestaRara(f"El VPS no aceptó el código de vinculación ({r.status_code})")
        token = (self._json(r) or {}).get("token")
        if not isinstance(token, str) or len(token) < 32:
            raise RespuestaRara("El VPS no devolvió un token válido")
        self._token = token
        return token

    def latido(self, datos: dict) -> dict:
        r = self._llamar("POST", "/api/perfil/latido", json=datos)
        if r.status_code == 204:
            return {}
        if r.status_code != 200:
            raise RespuestaRara(f"Latido: el VPS contestó {r.status_code}")
        cuerpo = self._json(r)
        return cuerpo if isinstance(cuerpo, dict) else {}

    def pedir_trabajo(self) -> Trabajo | None:
        """Sondeo largo. None = no hay trabajo (204). TrabajoInvalido si el VPS manda algo que no es un trabajo."""
        r = self._llamar("GET", "/api/perfil/trabajo", params={"espera": int(self.espera_sondeo_s)},
                         timeout=self.espera_sondeo_s + 15)
        if r.status_code == 204:
            return None
        if r.status_code != 200:
            raise RespuestaRara(f"Trabajo: el VPS contestó {r.status_code}")
        return Trabajo.desde_json(self._json(r))

    def entregar(self, tid: int, resultado: dict) -> bool:
        """Manda el resultado. True = el VPS lo tiene (200/204, o 404/409/410: ya no lo quiere). Repetirlo no hace
        nada en el VPS (idempotente), así que ante la duda se vuelve a mandar."""
        r = self._llamar("POST", f"/api/perfil/trabajo/{int(tid)}", json={"resultado": resultado})
        if r.status_code in (200, 201, 204):
            return True
        if r.status_code in (404, 409, 410):
            log.warning("El VPS no quiere el resultado del trabajo %s (%s): se da por entregado", tid, r.status_code)
            return True
        if r.status_code in (400, 413):
            # El VPS nunca va a aceptar este resultado (demasiado grande o mal formado): repetirlo bloquearía al agente
            # para siempre (revisión final, D3). Se da por entregado; el VPS lo verá caducar: si era un envío, queda
            # incierto (nunca se repite); si era una lectura, la próxima lectura trae lo mismo.
            log.error("El VPS rechazó el resultado del trabajo %s (%s): no se vuelve a mandar", tid, r.status_code)
            return True
        raise RespuestaRara(f"Resultado del trabajo {tid}: el VPS contestó {r.status_code}")

    def subir_captura(self, tid: int, png: bytes) -> bool:
        """Solo la copia BORROSA de la captura de un aviso (la nítida se queda en la computadora)."""
        if len(png) > MAX_CAPTURA:
            log.warning("Captura del trabajo %s demasiado grande (%s bytes): no se sube", tid, len(png))
            return False
        r = self._llamar("POST", f"/api/perfil/trabajo/{int(tid)}/captura", contenido=png, tipo="image/png")
        return r.status_code in (200, 201, 204)


__all__ = ["Cliente", "ErrorVps", "RespuestaRara", "SinAutorizacion", "TrabajoInvalido", "VpsCaido"]
