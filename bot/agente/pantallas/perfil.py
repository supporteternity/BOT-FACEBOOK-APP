"""Perfiles, biografía y notificaciones (adaptado de `perfil.py` de TikTok; DISENO-PERFIL.md §3.1 y §3.2).

- `numero_de(alias)`: de un alias (`/ana.lopez`) al número de la persona, leyendo su perfil. Solo mira.
- `publicaciones(cuenta_id)`: ids de las publicaciones y reels de la biografía del perfil.
- `notificaciones()`: publicaciones que salen en «X comentó tu publicación», con la firma del aviso. Solo sirven de
  señal (se agrupan): dicen qué publicación leer ya (CONTRATOS §30).
- `alias_de_cuenta(numero)`: el alias de la propia cuenta (facebook.com/<alias>), por la dirección a la que lleva
  Facebook al abrir `profile.php?id=<número>` (CONTRATOS §15.1). Solo mira.
"""

from __future__ import annotations

import logging
import math
import re
import time
from urllib.parse import parse_qs, urljoin, urlparse

from bot.agente.pantallas import NoDisponible
from bot.agente.pantallas.comun import Contexto, normalizar
from bot.agente.selectores import (
    NO_DISPONIBLE,
    RE_COMMENT_ID,
    RE_ENLACE_POST,
    RE_USER_ID_PERFIL,
    URL_NOTIFICACIONES,
    sel,
    url_perfil,
    url_reels,
)

log = logging.getLogger("bot.agente.pantallas.perfil")

DESPLAZAMIENTOS = 4  # veces que se baja por la biografía para que cargue más (con `maximo` = MAXIMO_BASE)
MAXIMO_BASE = 30
MAXIMO_PUBLICACIONES = 100  # CONTRATOS §40: tope de `maximo` por página
RE_COMENTO = re.compile(r"coment|comment", re.IGNORECASE)
RE_NOTIF_ID = re.compile(r"[?&]notif_id=(\d{1,30})")
RE_TUYA = re.compile(r"\b(?:your|tu|tus)\b", re.IGNORECASE)
# «Ana y 20 personas más comentaron», «Ana and 3 others commented», «Ana y Juan comentaron» (sin comprobar con el real).
RE_AGRUPADO = re.compile(r"\b(?:y|and)\b", re.IGNORECASE)

_ENLACES = """(s) => Array.from(document.querySelectorAll(s)).map(a => ({href: a.href, texto: a.innerText || ''}))"""
# Solo los de la propia página: fuera los de paneles (Notificaciones, Messenger), cabecera y menús, y los que llevan
# notif_id. Calibración del 11 dic: el panel de Notificaciones va en TODAS las páginas y trae reels de OTRAS cuentas.
_ENLACES_PROPIOS = """(s) => Array.from(document.querySelectorAll(s))
  .filter(a => !a.closest('[role="dialog"],[role="banner"],[role="navigation"],[role="complementary"]'))
  .filter(a => !/[?&]notif_id=/.test(a.href))
  .map(a => ({href: a.href, texto: a.innerText || ''}))"""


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


# Rutas de una sola parte que no son el alias de nadie (Facebook lleva aquí si algo va mal).
RUTAS_QUE_NO_SON_ALIAS = frozenset({"login", "login.php", "checkpoint", "home.php", "recover", "two_step_verification",
                                    "watch", "groups", "messages", "notifications", "marketplace", "reel", "help"})
ESPERA_ALIAS_MS = 3_000


def alias_de_url(url: str, numero: str) -> str | None:
    """Alias de la cuenta `numero` según la dirección de su perfil. "" = no tiene (sigue en profile.php?id=<número>);
    None = no se sabe (otra página: inicio de sesión, verificación, otro perfil…)."""
    try:
        u = urlparse(url or "")
    except ValueError:
        return None
    if u.scheme != "https" or u.hostname != "www.facebook.com":
        return None
    partes = [p for p in u.path.split("/") if p]
    if partes == ["profile.php"]:
        return "" if (parse_qs(u.query).get("id") or [None])[0] == numero else None
    if len(partes) == 3 and partes[0] == "people":  # /people/<nombre>/<número>: sin alias, se le ve por el número
        return "" if partes[2] == numero else None
    if len(partes) != 1 or partes[0].lower() in RUTAS_QUE_NO_SON_ALIAS or partes[0].isdigit():
        return None
    return partes[0] if re.fullmatch(r"[A-Za-z0-9.\-_]{1,80}", partes[0]) else None


def alias_de_cuenta(ctx: Contexto, numero: str) -> str | None:
    """Abre el perfil de la cuenta por su número y lee a qué dirección la lleva Facebook. "" = no tiene alias;
    None = no se pudo saber. Facebook puede llevar ahí después de cargar: se espera un poco a que cambie."""
    ctx.ir(url_perfil(numero))
    fin = time.monotonic() + ESPERA_ALIAS_MS / 1000
    while True:
        alias = alias_de_url(ctx.pagina.url, numero)
        if alias or time.monotonic() >= fin:
            break
        ctx.pagina.wait_for_timeout(250)
    ctx.revisar()
    if alias == "":
        alias = _alias_canonico(ctx, numero)
    if alias is None:
        log.warning("No se pudo saber el alias de la cuenta del perfil (dirección: %s)", ctx.pagina.url[:120])
    return alias


_CANONICAS = """() => Array.from(document.querySelectorAll('link[rel="canonical"][href], meta[property="og:url"][content]'))
  .map(e => e.getAttribute('href') || e.getAttribute('content'))"""


def _alias_canonico(ctx: Contexto, numero: str) -> str | None:
    """La dirección siguió en profile.php: "" solo si la dirección canónica de la página (si la hay) dice lo mismo.
    Si dice un alias, ese es el alias; si dice otra cosa, no se sabe (CONTRATOS §28, auditoría H3: un "" equivocado
    hacía que las respuestas propias con alias no se reconocieran y se publicara otra)."""
    try:
        canonicas = ctx.pagina.evaluate(_CANONICAS)
    except Exception:  # noqa: BLE001
        return None
    vistos = {alias_de_url(urljoin("https://www.facebook.com/", str(c)), numero) for c in canonicas or [] if c}
    if not vistos:
        return ""
    if len(vistos) == 1:
        return vistos.pop()
    return None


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


def _enlaces_propios(ctx: Contexto) -> list[dict]:
    return ctx.pagina.evaluate(_ENLACES_PROPIOS, sel("publicacion_enlace").css)


def bajadas(maximo: int) -> int:
    """Cuántas veces se baja como mucho por cada página (CONTRATOS §40): DESPLAZAMIENTOS con el `maximo` de siempre
    (30) y, por encima, en proporción (100 → 14). Nunca menos que antes."""
    return max(DESPLAZAMIENTOS, math.ceil(DESPLAZAMIENTOS * min(maximo, MAXIMO_PUBLICACIONES) / MAXIMO_BASE))


def publicaciones(ctx: Contexto, cuenta_id: str, reels: bool = True, maximo: int = MAXIMO_BASE) -> list[dict]:
    """Ids de la pestaña de reels y de la biografía, `maximo` (hasta 100) como mucho de CADA una (CONTRATOS §32).
    Antes se juntaban y se cortaba en `maximo`, con los reels al final: con la biografía llena, un reel nuevo no
    entraba. §40: se baja más cuanto mayor es `maximo`; las bajadas de más paran en cuanto ya hay `maximo`."""
    maximo = max(1, min(int(maximo), MAXIMO_PUBLICACIONES))
    paginas = ([url_reels(cuenta_id)] if reels else []) + [url_perfil(cuenta_id)]
    todas: list[dict] = []
    vistos: set[str] = set()
    for url in paginas:
        propias = 0
        ctx.ir(url)
        ctx.aparece(ctx.loc(sel("publicacion_enlace")), ctx.elemento_ms)
        for i in range(bajadas(maximo)):
            if i >= DESPLAZAMIENTOS and len(_ids(_enlaces_propios(ctx))) >= maximo:
                break  # las de siempre se hacen todas; las de más, solo mientras falten
            ctx.pagina.mouse.wheel(0, 2_000)
            ctx.pagina.wait_for_timeout(600)
            ctx.revisar()
        for p in _ids(_enlaces_propios(ctx)):
            if propias >= maximo:
                break
            if p["id"] not in vistos:
                vistos.add(p["id"])
                todas.append(p)
                propias += 1
    return todas


def _antes_de_la_cita(texto: str) -> str:
    """Lo que dice el aviso, sin el texto citado de la publicación («…reacted to your reel: "Comenta VENTAS"»): una
    leyenda que diga «comenta» no convierte un «me gusta» en un comentario (CONTRATOS §30)."""
    return re.split(r'[:"“«]', texto or "", maxsplit=1)[0]


def aviso_de_enlace(href: str) -> dict | None:
    """Plan 2.0 (contracts/agente-vps.md): `{post_id, url, comentario_id | None, agrupado}` del enlace de un aviso, o
    None si no lleva a una publicación. El `comment_id` ya no se tira: es el comentario nuevo. `agrupado` lo pone
    `notificaciones` por el texto del aviso (el enlace no lo dice)."""
    ids = _ids([{"href": href}])
    if not ids:
        return None
    cid = RE_COMMENT_ID.search(href or "")
    return {"post_id": ids[0]["id"], "url": ids[0]["url"], "comentario_id": cid.group(1) if cid else None,
            "agrupado": False}


def notificaciones(ctx: Contexto, maximo: int = 50) -> list[dict]:
    """Avisos «X comentó tu publicación», en el orden de la página. `firma` = su `notif_id` (Facebook lo cambia cuando
    llega algo nuevo al aviso agrupado; calibración 11 dic); `tuya` = el aviso habla de una publicación propia.
    Plan 2.0: además `post_id`, `comentario_id` (del enlace) y `agrupado` («X y 20 más comentaron»). `id` = `post_id`
    (lo de siempre). Uno por comentario; los que no traen comentario, uno por publicación."""
    ctx.ir(URL_NOTIFICACIONES)
    ctx.aparece(ctx.loc(sel("notificacion")), ctx.elemento_ms)
    ctx.revisar()
    salida, vistos = [], set()
    for e in ctx.pagina.evaluate(_ENLACES, sel("notificacion").css):
        aviso = _antes_de_la_cita(e.get("texto") or "")
        if not RE_COMENTO.search(aviso):
            continue
        a = aviso_de_enlace(e.get("href") or "")
        if a is None or (a["post_id"], a["comentario_id"]) in vistos:
            continue
        vistos.add((a["post_id"], a["comentario_id"]))
        firma = RE_NOTIF_ID.search(e.get("href") or "")
        a["agrupado"] = bool(RE_AGRUPADO.search(aviso))
        salida.append({"id": a["post_id"], **a, "firma": firma.group(1) if firma else "",
                       "tuya": bool(RE_TUYA.search(aviso))})
    return salida[:maximo]
