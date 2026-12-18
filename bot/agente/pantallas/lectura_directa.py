"""Lectura directa de comentarios, sin abrir el visor (Plan 2.0, C9; idea de CreatorHub `fetch_post_comments`).

Se pide con las cookies del Chrome del agente (`contexto.request`: misma sesión, misma IP), nunca desde el VPS:
- la página de la publicación (HTML, con los primeros comentarios en `<script type="application/json">`);
- reel: la consulta `FBUnifiedVideoFeedbackRightRailWithCommentPreloadingQuery` con el número del reel;
- post: las páginas siguientes con `commentsAfterCursor` (consulta de paginación de comentarios).
Los `doc_id` se sacan del propio HTML (`__d("<consulta>_facebookRelayOperation"…e.exports="<doc_id>")`) y se
recuerdan mientras dure el proceso.

Cualquier cosa rara (página que no es 200, sin `doc_id`, sin `fb_dtsg`, JSON raro, `errors`, 0 comentarios,
excepción) → `None`, y `comentarios.leer` lee con Chrome como antes (plan B).

SIN COMPROBAR con el Facebook real (no hay cuenta de prueba): el patrón del `doc_id`, los nombres de las variables
de las dos consultas y el valor de `commentsIntentToken` para «Más recientes» (research R-2). Se apuntan en la
fase 1 con la pestaña Red del Facebook real.
"""

from __future__ import annotations

import json
import logging
import re
from typing import Any

from bot.agente import vigilante
from bot.agente.pantallas.comentarios import comentario_de_nodo, id_reel, nodos_comentario

log = logging.getLogger("bot.agente.pantallas.lectura_directa")

GRAPHQL = "https://www.facebook.com/api/graphql/"
CONSULTA_REEL = "FBUnifiedVideoFeedbackRightRailWithCommentPreloadingQuery"
CONSULTA_POST = "CommentsListComponentsPaginationQuery"
# Valor de `commentsIntentToken` que pide «Más recientes». None = no se sabe todavía (research R-2): se lee la primera
# página entera y el filtro es «todos».
INTENT_RECIENTES: str | None = None
MAX_PAGINAS = 10  # páginas siguientes de un post como mucho por lectura

_DOC_IDS: dict[str, str] = {}  # consulta → doc_id descubierto (como gql_registry.py de CreatorHub)
_RE_JSON = re.compile(r'<script type="application/json"[^>]*>(.*?)</script>', re.DOTALL)
_RE_DTSG = re.compile(r'"DTSGInitialData",\[\],\{"token":"([^"]+)"')
_RE_LSD = re.compile(r'"LSD",\[\],\{"token":"([^"]+)"')
_RE_FEEDBACK = re.compile(r'"id":\s*"(ZmVlZGJhY2s6[A-Za-z0-9+/=_-]+)"')  # base64 de «feedback:…»


def _http(ctx):
    """El `APIRequestContext` del Chrome del agente (cookies de la sesión). Aparte para poder cortarlo en los tests."""
    return ctx.pagina.context.request


def comentarios_de_gql(cuerpo: Any) -> list[dict]:
    """Comentarios (formato de `leer`, §2.7) de una respuesta GraphQL ya convertida en JSON. Sin repetidos."""
    vistos: dict[str, dict] = {}
    for n in nodos_comentario(cuerpo):
        c = comentario_de_nodo(n)
        if c is not None:
            vistos.setdefault(c["id"], c)
    return list(vistos.values())


def _cuerpos(texto: str) -> list[Any]:
    """Facebook antepone `for (;;);` y a veces manda varios JSON, uno por línea. Lo que no es JSON se ignora."""
    salida = []
    for linea in texto.removeprefix("for (;;);").splitlines():
        try:
            salida.append(json.loads(linea))
        except ValueError:
            continue
    return salida


def _doc_id(html: str, consulta: str) -> str | None:
    if consulta not in _DOC_IDS:
        m = re.search(re.escape(consulta) + r'_facebookRelayOperation",\[\],\(function\([a-z,]*\)\{e\.exports="(\d+)"',
                      html)
        if m:
            _DOC_IDS[consulta] = m.group(1)
    return _DOC_IDS.get(consulta)


def _siguiente(cuerpos: list[Any]) -> str | None:
    """Cursor de la página siguiente de la lista de comentarios (None = no hay más)."""
    cursor = None
    pila = list(cuerpos)
    while pila:
        x = pila.pop()
        if isinstance(x, dict):
            info = x.get("page_info")
            if isinstance(info, dict) and isinstance(x.get("edges"), list) and nodos_comentario(x["edges"]):
                cursor = info.get("end_cursor") if info.get("has_next_page") else None
                if cursor:
                    return str(cursor)
            pila.extend(x.values())
        elif isinstance(x, list):
            pila.extend(x)
    return cursor


def _consulta(http, ctx, html: str, consulta: str, variables: dict) -> list[Any] | None:
    vigilante.latido()  # hasta 11 peticiones de `carga_ms` cada una: más que el límite del vigilante (3 min)
    doc = _doc_id(html, consulta)
    dtsg, lsd = _RE_DTSG.search(html), _RE_LSD.search(html)
    if not doc or not dtsg:
        log.info("Lectura directa: falta %s", "el doc_id de " + consulta if not doc else "fb_dtsg")
        return None
    if INTENT_RECIENTES:
        variables["commentsIntentToken"] = INTENT_RECIENTES
    form = {"av": ctx.cuenta_id, "__user": ctx.cuenta_id, "__a": "1", "fb_dtsg": dtsg.group(1),
            "lsd": lsd.group(1) if lsd else "", "fb_api_caller_class": "RelayModern",
            "fb_api_req_friendly_name": consulta, "variables": json.dumps(variables), "server_timestamps": "true",
            "doc_id": doc}
    r = http.post(GRAPHQL, form=form, headers={"x-fb-friendly-name": consulta, "x-fb-lsd": form["lsd"]},
                  timeout=ctx.carga_ms)
    if not r.ok:
        log.info("Lectura directa: %s contestó %s", consulta, r.status)
        return None
    cuerpos = _cuerpos(r.text())
    if not cuerpos or any(isinstance(c, dict) and c.get("errors") for c in cuerpos):
        log.info("Lectura directa: %s sin datos o con errores (¿doc_id caducado?)", consulta)
        _DOC_IDS.pop(consulta, None)
        return None
    return cuerpos


def leer_directo(ctx, url: str, conocidos: set[str]) -> dict | None:
    """Comentarios de la publicación sin abrir el visor, en el formato de `comentarios.leer`; None → plan B."""
    try:
        http = _http(ctx)
        vigilante.latido()
        r = http.get(url, timeout=ctx.carga_ms)
        if not r.ok:
            log.info("Lectura directa: la página contestó %s", r.status)
            return None
        html = r.text()
        cuerpos: list[Any] = []
        for trozo in _RE_JSON.findall(html):
            cuerpos.extend(_cuerpos(trozo))
        reel = id_reel(url)
        if reel:
            nuevos = _consulta(http, ctx, html, CONSULTA_REEL, {"videoID": reel})
            if nuevos is None:
                return None
            cuerpos.extend(nuevos)
            cursor = _siguiente(nuevos)
        else:
            cursor, paginas = _siguiente(cuerpos), 0
            feedback = _RE_FEEDBACK.search(html)
            while cursor and feedback and paginas < MAX_PAGINAS:
                nuevos = _consulta(http, ctx, html, CONSULTA_POST,
                                   {"commentsAfterCursor": cursor, "id": feedback.group(1)})
                if nuevos is None:
                    return None
                cuerpos.extend(nuevos)
                cursor, paginas = _siguiente(nuevos), paginas + 1
        cs = comentarios_de_gql(cuerpos)
    except Exception as e:  # noqa: BLE001 — cualquier fallo de la petición directa → plan B con Chrome
        log.info("Lectura directa falló (%s): se lee con Chrome", e)
        return None
    if not cs:
        log.info("Lectura directa sin comentarios en %s: se lee con Chrome", url)
        return None
    log.info("Lectura directa bien: %s comentarios de %s", len(cs), url)
    return {"comentarios": cs, "filtro": "recientes" if INTENT_RECIENTES else "todos", "fin": cursor is None,
            "conocido": any(c["id"] in conocidos for c in cs), "origen": "directo"}
