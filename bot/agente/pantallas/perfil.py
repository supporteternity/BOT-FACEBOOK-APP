"""Perfiles, biografía y notificaciones (adaptado de `perfil.py` de TikTok; DISENO-PERFIL.md §3.1 y §3.2).

- `numero_de(alias)`: de un alias (`/ana.lopez`) al número de la persona, leyendo su perfil. Solo mira.
- `publicaciones(cuenta_id)`: ids de las publicaciones y reels de la biografía del perfil.
- `notificaciones()`: publicaciones que salen en «X comentó tu publicación». Solo sirven de señal (se agrupan).
"""

from __future__ import annotations

import logging
import re

from bot.agente.pantallas import NoDisponible
from bot.agente.pantallas.comun import Contexto, normalizar
from bot.agente.selectores import (
    NO_DISPONIBLE,
    RE_ENLACE_POST,
    RE_USER_ID_PERFIL,
    URL_NOTIFICACIONES,
    sel,
    url_perfil,
    url_reels,
)

log = logging.getLogger("bot.agente.pantallas.perfil")

DESPLAZAMIENTOS = 4  # veces que se baja por la biografía para que cargue más
RE_COMENTO = re.compile(r"coment|comment", re.IGNORECASE)

_ENLACES = """(s) => Array.from(document.querySelectorAll(s)).map(a => ({href: a.href, texto: a.innerText || ''}))"""


def numero_de(ctx: Contexto, alias: str) -> str:
    """Número de la persona del alias. NoDisponible si el perfil no existe; ErrorPantalla si no se puede leer."""
    alias = alias.strip().lstrip("@")
    if not re.fullmatch(r"[A-Za-z0-9.\-_]{1,80}", alias):
        raise NoDisponible(f"Alias no válido: {alias[:40]!r}")
    ctx.ir(url_perfil(alias))
    html = ctx.pagina.content()
    if any(f in normalizar(ctx.pagina.locator("body").inner_text()).casefold() for f in NO_DISPONIBLE):
        raise NoDisponible(f"El perfil {alias} no está disponible")
    numeros = [n for n in RE_USER_ID_PERFIL.findall(html) if n != ctx.cuenta_id]
    if not numeros:
        raise ctx.error(f"No se pudo leer el número de {alias} en su perfil")
    return numeros[0]


def _ids(enlaces: list[dict]) -> list[dict]:
    salida, vistos = [], set()
    for e in enlaces:
        m = RE_ENLACE_POST.search(e.get("href") or "")
        if not m:
            continue
        pid = next(g for g in m.groups() if g)
        if pid in vistos:
            continue
        vistos.add(pid)
        href = e.get("href") or ""
        url = re.sub(r"[?&](comment_id|reply_comment_id)=\d+", "", href) if "fbid=" in href else href.split("?")[0]
        salida.append({"id": pid, "url": url, "tipo": "reel" if "/reel/" in href else "publicacion"})
    return salida


def publicaciones(ctx: Contexto, cuenta_id: str, reels: bool = True, maximo: int = 30) -> list[dict]:
    paginas = [url_perfil(cuenta_id)] + ([url_reels(cuenta_id)] if reels else [])
    todas: list[dict] = []
    vistos: set[str] = set()
    for url in paginas:
        ctx.ir(url)
        ctx.aparece(ctx.loc(sel("publicacion_enlace")), ctx.elemento_ms)
        for _ in range(DESPLAZAMIENTOS):
            ctx.pagina.mouse.wheel(0, 2_000)
            ctx.pagina.wait_for_timeout(600)
            ctx.revisar()
        for p in _ids(ctx.pagina.evaluate(_ENLACES, sel("publicacion_enlace").css)):
            if p["id"] not in vistos:
                vistos.add(p["id"])
                todas.append(p)
    return todas[:maximo]


def notificaciones(ctx: Contexto, maximo: int = 50) -> list[dict]:
    ctx.ir(URL_NOTIFICACIONES)
    ctx.aparece(ctx.loc(sel("notificacion")), ctx.elemento_ms)
    ctx.revisar()
    enlaces = [e for e in ctx.pagina.evaluate(_ENLACES, sel("notificacion").css) if RE_COMENTO.search(e["texto"])]
    return [{"id": p["id"], "url": p["url"]} for p in _ids(enlaces)][:maximo]
