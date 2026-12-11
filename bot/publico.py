"""Puerta pública: lo único que el túnel de Cloudflare deja ver desde internet (sin VPS, decisión del usuario, 1 dic).

Es una web aparte del panel, en 127.0.0.1:8767 (PUBLICO_PUERTO), y solo tiene:
- /webhook: el de Meta, el mismo de `bot.webhook` (firma, tamaño máximo y verificación, tal cual).
- /privacidad, /terminos y /borrado-datos: las páginas legales del panel (Meta las pide), sin usuario ni cookies.
- /salud: {"ok": true}, sin datos internos.
- /estaticos: el estilo, la fuente y el logo de esas páginas (archivos públicos de la marca).
Todo lo demás (el panel, /entrar, /admin, /api/perfil/*, las descargas…) da 404: aquí no existe.

Solo atiende peticiones dirigidas a un túnel rápido (*.trycloudflare.com), al dominio fijo (PUBLICO_DOMINIO) o a este
ordenador. Lleva las mismas cabeceras de seguridad que el panel. El panel sigue en 127.0.0.1:8766 y nunca pasa por el
túnel.
"""

from __future__ import annotations

import os
import secrets
from urllib.parse import urlsplit

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, Response
from fastapi.staticfiles import StaticFiles

from bot import config, webhook

HOST = "127.0.0.1"  # siempre: lo de fuera llega por cloudflared, que corre en esta misma computadora
SUFIJO_TUNEL_RAPIDO = ".trycloudflare.com"
NOMBRES_LOCALES = {"127.0.0.1", "localhost", "::1"}


def _ajuste(clave: str) -> str:
    """Del entorno o, si no, del .env de la carpeta de datos."""
    return (os.environ.get(clave) or config.cargar_secretos().get(clave) or "").strip()


def puerto() -> int:
    """PUBLICO_PUERTO (entorno o .env) o 8767."""
    try:
        valor = int(_ajuste("PUBLICO_PUERTO") or config.PUBLICO_PUERTO_POR_DEFECTO)
    except ValueError:
        return config.PUBLICO_PUERTO_POR_DEFECTO
    if not 0 < valor < 65536:
        return config.PUBLICO_PUERTO_POR_DEFECTO
    return config.sin_puerto_de_tiktok(valor, config.PUBLICO_PUERTO_POR_DEFECTO)


def dominio_fijo() -> str:
    """PUBLICO_DOMINIO (el nombre del túnel fijo), sin «https://», puerto ni barra. Vacío si no hay."""
    valor = _ajuste("PUBLICO_DOMINIO").lower()
    try:
        return (urlsplit(valor if "//" in valor else "//" + valor).hostname or "").rstrip(".")
    except ValueError:
        return ""


def _nombre_host(host: str) -> str | None:
    try:
        nombre = urlsplit(f"//{host}").hostname
    except ValueError:
        return None
    return nombre.rstrip(".") if nombre else None


def host_permitido(host: str, dominio: str | None = None) -> bool:
    """¿La cabecera Host es un túnel rápido de Cloudflare, el dominio fijo o este ordenador?"""
    nombre = _nombre_host(host or "")
    if not nombre:
        return False
    if nombre in NOMBRES_LOCALES:
        return True
    if nombre.endswith(SUFIJO_TUNEL_RAPIDO) and len(nombre) > len(SUFIJO_TUNEL_RAPIDO) \
            and "." not in nombre[:-len(SUFIJO_TUNEL_RAPIDO)]:
        return True
    dominio = dominio_fijo() if dominio is None else dominio
    return bool(dominio) and nombre == dominio


def crear_app() -> FastAPI:
    # Las plantillas y la política de contenidos son las del panel (mismas páginas legales, misma marca).
    from panel.app import AQUI, DIAS_REGISTROS, FECHA_TEXTOS_LEGALES, _csp, plantillas

    app = FastAPI(title="Bot Facebook (puerta pública)", docs_url=None, redoc_url=None, openapi_url=None,
                  redirect_slashes=False)
    app.mount("/estaticos", StaticFiles(directory=str(AQUI / "estaticos")), name="estaticos")
    app.include_router(webhook.router)

    def datos_legales(seccion: str) -> dict:
        secretos = config.cargar_secretos()
        return {"nombre_legal": (secretos.get("NOMBRE_LEGAL") or "SALVAJE").strip(),
                "contacto": (secretos.get("CONTACTO_EMAIL") or "").strip(), "dominio": dominio_fijo(),
                "dias_registros": DIAS_REGISTROS, "actualizado": FECHA_TEXTOS_LEGALES, "seccion": seccion}

    @app.get("/privacidad", response_class=HTMLResponse)
    def privacidad(request: Request):
        return plantillas.TemplateResponse(request, "privacidad.html", datos_legales("privacidad"))

    @app.get("/terminos", response_class=HTMLResponse)
    def terminos(request: Request):
        return plantillas.TemplateResponse(request, "terminos.html", datos_legales("terminos"))

    @app.get("/borrado-datos", response_class=HTMLResponse)
    def borrado_datos(request: Request):
        return plantillas.TemplateResponse(request, "borrado_datos.html", datos_legales("borrado"))

    @app.get("/salud")
    def salud():
        """Solo dice que la puerta responde (la usa el propio túnel antes de avisar a Meta)."""
        return {"ok": True}

    @app.middleware("http")
    async def solo_su_direccion(request: Request, siguiente):
        if not host_permitido(request.headers.get("host", "")):
            return Response("Dirección no permitida", status_code=400, media_type="text/plain; charset=utf-8")
        return await siguiente(request)

    @app.middleware("http")
    async def cabeceras_seguridad(request: Request, siguiente):
        """Por fuera de todo: también los 400 y 404 las llevan. Nunca pone cookies."""
        nonce = secrets.token_urlsafe(16)
        request.state.csp_nonce = nonce
        respuesta = await siguiente(request)
        h = respuesta.headers
        h.setdefault("Content-Security-Policy", _csp(nonce))
        h.setdefault("X-Frame-Options", "DENY")
        h.setdefault("X-Content-Type-Options", "nosniff")
        h.setdefault("Referrer-Policy", "same-origin")
        h.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=(), payment=()")
        h.setdefault("Strict-Transport-Security", "max-age=31536000")  # desde fuera, siempre por el HTTPS del túnel
        if not request.url.path.startswith("/estaticos"):
            h.setdefault("Cache-Control", "no-store")
        return respuesta

    return app
