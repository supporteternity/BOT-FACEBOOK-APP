"""Comentarios de una publicación: leer, responder y comprobar si ya se respondió (DISENO-PERFIL.md §3.1 y §3.4).

Patrón de `studio_comentarios.py` / `reel.py` de TikTok: se escucha el JSON que pide la propia página
(`/api/graphql/`, con `Escucha`) y se confirma una respuesta por la respuesta del servidor. El DOM es el plan B.

- Sin id estable del comentario → no se devuelve. Nunca se inventa un id.
- Leer: se cambia el filtro a «Más recientes» (el de por defecto esconde comentarios y no va por fecha), se espera a
  la lista nueva y se carga más hasta llegar a un comentario ya conocido (o hasta el final, en un repaso). Para parar
  solo cuentan los comentarios de las listas que llegan DESPUÉS de poner el filtro: los del HTML inicial y los de
  antes son los «más relevantes» (CONTRATOS §15.6). Si el filtro no quedó puesto, se lee todo (`completo`).
- Responder: se localiza el comentario por su id, «Responder», se BORRA la mención automática, se teclea, se
  comprueba el texto y `pulsar_intro`. Confirmación: el id nuevo en la respuesta del servidor; si no llega, se recarga
  y se busca nuestra respuesta bajo el comentario.
"""

from __future__ import annotations

import logging
import re
import time
from typing import Any
from urllib.parse import parse_qs, urlparse

from bot.agente.pantallas import AvisoFacebook, ErrorPantalla, NoDisponible, SinCaja
from bot.agente.pantallas.comun import (
    Contexto,
    Escucha,
    escrito_bien,
    ir_y_cerrar,
    normalizar,
    pulsar_intro,
    teclear,
    vaciar,
)
from bot.agente.selectores import (
    NO_DISPONIBLE,
    OPERACIONES_COMENTARIOS,
    OPERACIONES_CREAR_COMENTARIO,
    RE_CAJA_RESPUESTA,
    RE_DUENO_REEL,
    RE_ENLACE_NUMERO,
    RE_FILTRO_RECIENTES,
    RE_FILTRO_RELEVANTES,
    RE_FILTRO_TODOS_COMENTARIOS,
    RE_RESPONDER,
    RE_VER_MAS,
    RE_VER_RESPUESTAS,
    RUTA_GRAPHQL,
    sel,
    url_comentario,
)

log = logging.getLogger("bot.agente.pantallas.comentarios")

MAX_PAGINAS = 30  # «Ver más comentarios» como mucho por lectura
PREFIJO_VERIFICAR = 30
PASO_MS = 250
ESPERA_CARGA_MS = 4_000


# ---------------------------------------------------------------- JSON de la página


def nodos_comentario(obj: Any) -> list[dict]:
    """Todos los objetos que parecen un comentario (tienen `legacy_fbid`, `author` y `body`), en orden."""
    salida: list[dict] = []
    pila = [obj]
    while pila:
        x = pila.pop()
        if isinstance(x, dict):
            if "legacy_fbid" in x and "body" in x and "author" in x:
                salida.append(x)
            pila.extend(reversed(list(x.values())))
        elif isinstance(x, list):
            pila.extend(reversed(x))
    return salida


def _digitos(v: Any) -> str | None:
    v = str(v or "")
    return v if re.fullmatch(r"\d{1,25}", v) else None


def _alias(url: str) -> str | None:
    try:
        u = urlparse(url or "")
    except ValueError:
        return None
    if u.hostname not in ("www.facebook.com", "facebook.com", "m.facebook.com"):
        return None
    ruta = u.path.strip("/")
    if not ruta or "/" in ruta or ruta == "profile.php":
        return None
    return ruta if re.fullmatch(r"[A-Za-z0-9.\-_]{1,80}", ruta) else None


def comentario_de_nodo(n: dict) -> dict | None:
    """El formato que devuelve el agente (§2.7). None si no tiene un id estable."""
    cid = _digitos(n.get("legacy_fbid"))
    if cid is None:
        return None
    autor = n.get("author") if isinstance(n.get("author"), dict) else {}
    cuerpo = n.get("body") if isinstance(n.get("body"), dict) else {}
    padre = n.get("comment_parent") or n.get("parent_comment")
    respuesta_a = _digitos(padre.get("legacy_fbid")) if isinstance(padre, dict) else None
    if respuesta_a is None and (n.get("depth") or 0) > 0:
        respuesta_a = "desconocido"
    fecha = n.get("created_time")
    return {
        "id": cid,
        "autor_id": _digitos(autor.get("id")),
        "autor_nombre": normalizar(str(autor.get("name") or ""))[:200] or None,
        "autor_alias": _alias(str(autor.get("url") or "")),
        "texto": str(cuerpo.get("text") or "")[:5000],
        "fecha": fecha if isinstance(fecha, int) and not isinstance(fecha, bool) else None,
        "respuesta_a": respuesta_a,
    }


def _es_lista_comentarios(op: str, datos: Any) -> bool:
    """¿Trae comentarios de la publicación? Por el contenido, no por el nombre: Facebook cambia los nombres internos
    de sus consultas sin avisar y, con un nombre desconocido, antes no se leía nada (auditoría 2 dic). Las respuestas
    de «crear comentario» no cuentan (son nuestras)."""
    if op in OPERACIONES_CREAR_COMENTARIO:
        return False
    return op in OPERACIONES_COMENTARIOS or bool(nodos_comentario(datos))


MAX_JSON_INICIAL = 3_000_000  # caracteres por <script>: los enormes no llevan los comentarios
_LEER_JSON_INICIAL = """(maximo) => Array.from(document.querySelectorAll('script[type="application/json"]'))
  .map(s => s.textContent || '').filter(t => t.length < maximo && t.includes('legacy_fbid'))"""


def json_inicial(ctx: Contexto) -> list[Any]:
    """Los datos que Facebook mete dentro de la página al cargarla (<script type="application/json">): ahí vienen los
    primeros comentarios, que nunca pasan por /api/graphql/ (auditoría 2 dic)."""
    import json

    salida = []
    try:
        textos = ctx.pagina.evaluate(_LEER_JSON_INICIAL, MAX_JSON_INICIAL)
    except Exception as e:  # noqa: BLE001 — sin estos datos queda el JSON de /api/graphql/ y el DOM
        log.debug("No se pudo leer el JSON de la página: %s", e)
        return salida
    for t in textos or []:
        try:
            salida.append(json.loads(t))
        except ValueError:
            continue
    return salida


def _creado(datos: Any) -> tuple[str | None, str | None]:
    """(id del comentario nuevo, id del comentario del que cuelga) en la respuesta de «crear comentario». El segundo
    es None si no lo dice (CONTRATOS §27: entonces se mira en la página)."""
    if not isinstance(datos, dict) or datos.get("errors"):
        return None, None
    pila = [datos]
    while pila:
        x = pila.pop()
        if isinstance(x, dict):
            if "comment_create" in x and isinstance(x["comment_create"], dict):
                for n in nodos_comentario(x["comment_create"]) or [x["comment_create"].get("comment") or {}]:
                    cid = _digitos((n or {}).get("legacy_fbid"))
                    if cid:
                        padre = n.get("comment_parent") or n.get("parent_comment")
                        return cid, _digitos(padre.get("legacy_fbid")) if isinstance(padre, dict) else None
            pila.extend(x.values())
        elif isinstance(x, list):
            pila.extend(x)
    return None, None


# ---------------------------------------------------------------- DOM


_LEER_ARTICULOS = """() => Array.from(document.querySelectorAll('[role="article"]')).map((a, i) => {
  const propios = Array.from(a.querySelectorAll('a[href]')).filter(l => l.closest('[role="article"]') === a);
  const perma = propios.map(l => l.href).filter(h => h.includes('comment_id='));
  const textos = Array.from(a.querySelectorAll('[dir="auto"]')).filter(t => t.closest('[role="article"]') === a);
  return {i, enlaces: propios.map(l => l.href), perma, texto: textos.length ? (textos[0].innerText || '') : '',
          dentro: !!a.parentElement && !!a.parentElement.closest('[role="article"]')};
})"""


def articulos(ctx: Contexto) -> list[dict]:
    return ctx.pagina.evaluate(_LEER_ARTICULOS)


def _id_de_articulo(art: dict) -> tuple[str | None, str | None]:
    """(comment_id, reply_comment_id) del enlace permanente del propio artículo."""
    for h in art.get("perma") or []:
        q = parse_qs(urlparse(h).query)
        cid = (q.get("comment_id") or [None])[0]
        rid = (q.get("reply_comment_id") or [None])[0]
        if _digitos(cid):
            return cid, _digitos(rid)
    return None, None


def _css_articulo(cid: str) -> str:
    """CSS del artículo de ESE comentario (CONTRATOS §27): el más interior que lleva su enlace permanente
    (`comment_id=<cid>` exacto y sin `reply_comment_id`). Sus respuestas van dentro de él y él puede ir dentro del de la
    publicación: los dos de fuera también «tienen» el enlace, pero no son el más interior."""
    if not _digitos(cid):
        raise ValueError(f"id de comentario no válido: {cid!r}")
    art = sel("comentario").css
    propios = [f'a[href*="comment_id={cid}{fin}"]:not([href*="reply_comment_id"])' for fin in ("&", "#")]
    propios.append(f'a[href$="comment_id={cid}"]:not([href*="reply_comment_id"])')
    return f'{art}:has({", ".join(propios)}):not(:has({", ".join(f"{art} {p}" for p in propios)}))'


def _articulo_por_id(ctx: Contexto, cid: str):
    """El artículo del comentario. Playwright lo vuelve a buscar en cada paso: si la lista cambia (llega otro arriba,
    se reordena), sigue siendo ESE comentario; si desaparece, falla. Nunca es el de otra persona (antes, `nth(i)`)."""
    return ctx.pagina.locator(_css_articulo(cid)).first


def _no_disponible(ctx: Contexto) -> bool:
    try:
        texto = normalizar(ctx.pagina.locator("body").inner_text(timeout=2_000)).casefold()
    except Exception:  # noqa: BLE001
        return False
    return any(f in texto for f in NO_DISPONIBLE)


def _es_permanente(h: str) -> bool:
    """El enlace permanente de un comentario o respuesta (la hora): `?comment_id=<número>` o `reply_comment_id`.
    Los enlaces al autor también pueden llevar `comment_id`, pero no numérico (Facebook pone uno codificado)."""
    q = parse_qs(urlparse(h or "").query)
    return bool(q.get("reply_comment_id")) or any(_digitos(c) for c in q.get("comment_id") or [])


def _numero_de_enlace(h: str) -> str | None:
    """Número del perfil de un enlace de autor: profile.php?id=<n>, facebook.com/<n> o /people/<nombre>/<n>."""
    try:
        u = urlparse(h or "")
    except ValueError:
        return None
    if u.hostname not in ("www.facebook.com", "facebook.com", "m.facebook.com"):
        return None
    partes = [p for p in u.path.split("/") if p]
    if partes == ["profile.php"]:
        return _digitos((parse_qs(u.query).get("id") or [None])[0])
    if len(partes) == 1 and _digitos(partes[0]):
        return partes[0]
    if len(partes) == 3 and partes[0] == "people" and _digitos(partes[2]):
        return partes[2]
    return None


def _es_de_cuenta(enlaces: list[str], cuenta_id: str, cuenta_alias: str | None = "") -> bool | None:
    """¿El autor (primer enlace del comentario que no es su enlace permanente) es la cuenta del perfil?
    `cuenta_alias`: el alias de la cuenta (facebook.com/<alias>); "" = no tiene; None = no se sabe.
    True / False, o None si el autor sale por un alias y no se sabe el de la cuenta (CONTRATOS §15.1)."""
    autores = [h for h in enlaces if h and not _es_permanente(h)][:2]  # foto y nombre: el mismo enlace
    dudoso = False
    for h in autores:
        numero = _numero_de_enlace(h)
        if numero is not None:
            if cuenta_id and numero == cuenta_id:
                return True
            continue
        alias = _alias(h)
        if alias is None:
            continue
        if cuenta_alias is None:
            dudoso = True
        elif cuenta_alias and alias.casefold() == cuenta_alias.casefold():
            return True
    return None if dudoso else False


def _boton(ctx: Contexto, dentro, patron: str):
    return dentro.locator(sel("comentario_responder").css).filter(has_text=re.compile(patron, re.IGNORECASE))


# ---------------------------------------------------------------- reels


ESPERA_PANEL_MS = 3_000


def es_reel(url: str) -> bool:
    """¿Es la dirección de un reel? /reel/<id>[/?…] o /watch/?v=<id> (CONTRATOS §40: el servidor da de alta reels
    desde la URL de un aviso, con lo que lleve detrás)."""
    try:
        u = urlparse(url or "")
    except ValueError:
        return False
    if re.match(r"/reel/\d+(/|$)", u.path):
        return True
    return u.path.rstrip("/") == "/watch" and _digitos((parse_qs(u.query).get("v") or [None])[0]) is not None


def id_reel(url: str) -> str | None:
    """Número del reel de la dirección (/reel/<id> o /watch/?v=<id>), o None si no es un reel. Las publicaciones
    normales no se comparan: Facebook redirige su número a /posts/pfbid… y la comparación daría falsos cambios."""
    if not es_reel(url):
        return None
    u = urlparse(url)
    m = re.match(r"/reel/(\d+)", u.path)
    return m.group(1) if m else _digitos((parse_qs(u.query).get("v") or [None])[0])


def _sigue_en(ctx: Contexto, url: str) -> None:
    """CONTRATOS §44: el visor de reels pasa solo al reel siguiente (otra cuenta) y lo que llega después son SUS
    comentarios (16 dic: 236 de otro reel guardados como del cliente y un DM a un desconocido). Si la dirección ya es
    la de otro reel, la lectura entera se descarta: error con captura, sin devolver nada."""
    pedido = id_reel(url)
    if pedido is None:
        return
    actual = ctx.pagina.url
    if es_reel(actual) and id_reel(actual) != pedido:
        raise ctx.error(f"La página pasó sola a otra publicación ({actual}) mientras se leía el reel {pedido}: "
                        "lectura descartada")


# CONTRATOS §44.5 c: el vídeo del reel, en pausa y en bucle (un vídeo en bucle nunca dispara «ended», que es lo que
# hace pasar al visor al reel siguiente). Sin autoplay, y si Facebook lo reanuda se vuelve a pausar.
_PAUSAR_VIDEOS = """() => {
  let n = 0;
  for (const v of document.querySelectorAll('video')) {
    try {
      v.loop = true; v.autoplay = false; v.removeAttribute('autoplay'); v.pause(); n++;
      if (!v.dataset.botPausa) {
        v.dataset.botPausa = '1';
        v.addEventListener('play', () => { try { v.loop = true; v.pause(); } catch (e) {} });
      }
    } catch (e) {}
  }
  return n;
}"""


def _pausar_video(ctx: Contexto, url: str) -> None:
    """CONTRATOS §44.5 c: que el reel no pase solo al siguiente mientras se leen sus comentarios. Es una ayuda, no un
    requisito: sin vídeo o si falla, no pasa nada (`_sigue_en` sigue siendo la red de seguridad)."""
    if not es_reel(url):
        return
    try:
        ctx.pagina.evaluate(_PAUSAR_VIDEOS)
    except Exception as e:  # noqa: BLE001 — nunca debe romper la lectura
        log.debug("No se pudo pausar el vídeo del reel %s: %s", url, e)


def _abrir_panel_reel(ctx: Contexto, url: str) -> None:
    """En un reel (/reel/<id> o /watch/?v=<id>) los comentarios no salen hasta pulsar «Comentar» (11 dic). Si ya se
    ven comentarios o el filtro, no se pulsa nada. Pulsar «Comentar» solo abre el panel: no publica nada."""
    if not es_reel(url):
        return
    ya = ctx.pagina.locator(f'{sel("comentario").css} a[href*="comment_id="], {sel("comentario_filtro").css}')
    boton = ctx.pagina.locator(sel("reel_comentar").css)
    fin = time.monotonic() + ESPERA_PANEL_MS / 1000
    while time.monotonic() < fin:
        if ya.count() and _visible(ya.first) and not (boton.count() and _visible(boton.first)):
            return
        if boton.count() and _visible(boton.first):
            break
        ctx.pagina.wait_for_timeout(PASO_MS)
    if not (boton.count() and _visible(boton.first)):
        return
    # Capturas del cliente (13 dic): «Comentar» abre Y CIERRA el panel, y Facebook a veces lo abre solo (enlace con
    # ?comment_id=) o no hace caso al primer clic. Lo que manda es su `aria-expanded`: solo se pulsa si dice
    # «false», y si tras pulsar sigue cerrado (o se cerró), se vuelve a pulsar (como mucho CLICS_PANEL veces).
    for _ in range(CLICS_PANEL):
        filtro = ya.filter(has_text=re.compile(RE_FILTRO_RELEVANTES + "|" + RE_FILTRO_RECIENTES, re.IGNORECASE))
        if filtro.count() and _visible(filtro.first):
            return  # el panel ya está abierto
        i = _en_pantalla(boton)
        if i is None:
            log.warning("Reel sin botón «Comentar» a la vista: no se abre el panel")
            return
        if _abierto(boton.nth(i)):
            ctx.aparece(ya, ESPERA_CARGA_MS)  # se abrió solo: a que carguen los comentarios, sin tocar nada
        else:
            boton.nth(i).click()
            ctx.revisar()
            ctx.aparece(ya, ESPERA_CARGA_MS)
        i = _en_pantalla(boton)
        if ya.count() and _visible(ya.first) and (i is None or _abierto(boton.nth(i)) is not False):
            return
    log.warning("El panel de comentarios del reel no se quedó abierto tras %s intentos", CLICS_PANEL)


CLICS_PANEL = 3


def _abierto(loc) -> bool | None:
    """`aria-expanded` del botón «Comentar»: True / False, o None si no lo lleva."""
    try:
        v = loc.get_attribute("aria-expanded", timeout=1_000)
    except Exception:  # noqa: BLE001
        return None
    return {"true": True, "false": False}.get((v or "").strip().lower())


_EN_PANTALLA = """els => els.findIndex(e => { const r = e.getBoundingClientRect();
  return r.width > 0 && r.height > 0 && r.top >= 0 && r.bottom <= window.innerHeight; })"""


def _en_pantalla(loc) -> int | None:
    """Índice del primero que se ve dentro de la ventana (Facebook ya tiene cargado el siguiente reel, más abajo)."""
    try:
        i = loc.evaluate_all(_EN_PANTALLA)
    except Exception:  # noqa: BLE001
        return None
    return i if isinstance(i, int) and i >= 0 else None


def _visible(loc) -> bool:
    try:
        return loc.is_visible()
    except Exception:  # noqa: BLE001
        return False


# ---------------------------------------------------------------- leer


def _elegir_orden(ctx: Contexto, opcion, recoger, cuentan: bool) -> bool:
    """Pulsa la opción del menú del filtro y espera a que llegue la lista nueva. True si llegó."""
    recoger(False)  # lo que llegó antes de cambiar el filtro: se guarda, pero no sirve para parar
    opcion.first.click()
    ctx.revisar()
    fin = time.monotonic() + ctx.carga_ms / 1000
    while time.monotonic() < fin:
        if recoger(cuentan):
            return True
        ctx.pagina.wait_for_timeout(PASO_MS)
    return False


def _poner_recientes(ctx: Contexto, recoger) -> str:
    """Pide «Más recientes» y espera a que llegue la lista nueva. Devuelve el orden en que quedó la lista (CONTRATOS
    §40): «recientes» (llegó, o el filtro ya estaba puesto), «todos» (el menú no tiene «Más recientes» y se pidió
    «Todos los comentarios», que no esconde comentarios pero no va por fecha) o «relevantes» (ni lo uno ni lo otro).
    `recoger(para_parar)` guarda lo que ha llegado; devuelve cuántas listas de comentarios había."""
    pagina = ctx.pagina
    botones = pagina.locator(sel("comentario_filtro").css)
    filtro = botones.filter(has_text=re.compile(RE_FILTRO_RELEVANTES, re.IGNORECASE))
    if not ctx.aparece(filtro, ESPERA_CARGA_MS):
        # Ya en «Más recientes»: lo que se cargue al pedir más sí va por fecha (lo de la página no cuenta igual).
        if botones.filter(has_text=re.compile(RE_FILTRO_RECIENTES, re.IGNORECASE)).count():
            return "recientes"
        if botones.filter(has_text=re.compile(RE_FILTRO_TODOS_COMENTARIOS, re.IGNORECASE)).count():
            return "todos"
        return "relevantes"
    filtro.first.click()
    ctx.revisar()
    menu = pagina.locator(sel("menu_opcion").css)
    opcion = menu.filter(has_text=re.compile(RE_FILTRO_RECIENTES, re.IGNORECASE))
    if ctx.aparece(opcion):
        if _elegir_orden(ctx, opcion, recoger, True):
            return "recientes"
        log.warning("No llegó la lista de «Más recientes»: se lee todo")
        return "relevantes"
    todos = menu.filter(has_text=re.compile(RE_FILTRO_TODOS_COMENTARIOS, re.IGNORECASE))
    if todos.count() and _visible(todos.first):
        log.warning("No aparece «Más recientes» en el filtro de comentarios: se piden «Todos los comentarios» y se "
                    "lee todo")
        if _elegir_orden(ctx, todos, recoger, False):
            return "todos"
        log.warning("No llegó la lista de «Todos los comentarios»: se lee todo en «Más relevantes»")
        return "relevantes"
    log.warning("No aparecen «Más recientes» ni «Todos los comentarios» en el filtro: se lee todo en «Más relevantes»")
    return "relevantes"


def dueno_reel(html: str) -> str | None:
    """Número del dueño del reel que se ve (el primer «owner» de los datos de la página). None = no se sabe."""
    m = RE_DUENO_REEL.search(html or "")
    return m.group(1) if m else None


def _reel_ajeno(ctx: Contexto, url: str) -> bool:
    """¿Es un reel de OTRA cuenta? Solo cuando se sabe seguro: sin dato del dueño o sin cuenta, no."""
    if not es_reel(url) or not ctx.cuenta_id:
        return False
    try:
        dueno = dueno_reel(ctx.pagina.content())
    except Exception:  # noqa: BLE001
        return False
    if dueno is None or dueno == ctx.cuenta_id:
        return False
    log.warning("El reel %s es de otra cuenta (%s): no se leen sus comentarios", url, dueno)
    return True


def leer(ctx: Contexto, url: str, conocidos: set[str], completo: bool = False,
         max_paginas: int = MAX_PAGINAS) -> dict:
    """Comentarios de una publicación. Para al ver uno conocido (salvo `completo`: repaso de toda la publicación).
    Plan 2.0 (C9): primero la lectura directa, sin abrir el visor; si no sale, con Chrome (`origen = "chrome"`)."""
    from bot.agente.pantallas.lectura_directa import leer_directo  # aquí: lectura_directa importa este módulo

    directo = leer_directo(ctx, url, conocidos)
    if directo is not None:
        return directo
    vistos: dict[str, dict] = {}
    para_parar: set[str] = set()  # ids que llegaron con «Más recientes» puesto (los únicos que dejan parar)
    with Escucha(ctx.pagina, RUTA_GRAPHQL) as escucha:
        ctx.ir(url)
        _pausar_video(ctx, url)
        if _no_disponible(ctx):
            raise NoDisponible("La publicación no está disponible")
        if _reel_ajeno(ctx, url):
            ctx.revisar()
            return {"comentarios": [], "filtro": False, "fin": True, "conocido": False, "origen": "ajena"}
        _abrir_panel_reel(ctx, url)
        _pausar_video(ctx, url)
        _sigue_en(ctx, url)
        paginas, fin, conocido = 0, False, False

        def recoger(cuentan: bool = True) -> int:
            """Guarda los comentarios de las respuestas nuevas. Devuelve cuántas listas de comentarios llegaron."""
            _sigue_en(ctx, url)  # §44: nada de lo que llegue con la página en otro reel
            _pausar_video(ctx, url)  # §44.5 c: Facebook puede reanudar el vídeo
            listas = 0
            for op, datos in escucha.nuevos():
                if not _es_lista_comentarios(op, datos):
                    continue
                listas += 1
                for n in nodos_comentario(datos):
                    c = comentario_de_nodo(n)
                    if c is None:
                        continue
                    vistos.setdefault(c["id"], c)
                    if cuentan:
                        para_parar.add(c["id"])
            return listas

        orden = _poner_recientes(ctx, recoger)
        filtro = orden == "recientes"
        if not filtro:
            completo = True  # sin el orden por fecha, parar en uno conocido podría dejar fuera comentarios nuevos
        ctx.pagina.wait_for_timeout(500)
        for datos in json_inicial(ctx):  # los primeros comentarios, ya dentro de la página (no sirven para parar)
            for n in nodos_comentario(datos):
                c = comentario_de_nodo(n)
                if c is not None:
                    vistos.setdefault(c["id"], c)
        while True:
            recoger(filtro)
            conocido = any(c in conocidos for c in para_parar)
            if conocido and not completo:
                break
            mas = ctx.pagina.locator(sel("comentario_ver_mas").css).filter(has_text=re.compile(RE_VER_MAS, re.IGNORECASE))
            if paginas >= max_paginas or not (mas.count() and mas.first.is_visible()):
                fin = not (mas.count() and mas.first.is_visible())
                break
            antes = len(vistos)
            mas.first.click()
            ctx.revisar()
            paginas += 1
            fin_espera = time.monotonic() + ESPERA_CARGA_MS / 1000
            while len(vistos) == antes and time.monotonic() < fin_espera:
                recoger(filtro)
                ctx.pagina.wait_for_timeout(PASO_MS)
        recoger(filtro)
        conocido = any(c in conocidos for c in para_parar)
    _sigue_en(ctx, url)
    origen = "chrome"
    if not vistos:
        # Plan B: el DOM (artículos con enlace permanente). Sin JSON no hay número de autor fiable: solo el enlace.
        for art in articulos(ctx):
            cid, rid = _id_de_articulo(art)
            if cid is None or art.get("dentro"):
                continue
            autor = next((h for h in art.get("enlaces") or [] if "comment_id=" not in h), "")
            m = re.search(r"[?&]id=(\d+)", autor)
            vistos[cid] = {"id": cid, "autor_id": m.group(1) if m else None, "autor_nombre": None,
                           "autor_alias": _alias(autor), "texto": normalizar(art.get("texto") or "")[:5000],
                           "fecha": None, "respuesta_a": rid and cid}
    ctx.revisar()
    return {"comentarios": list(vistos.values()), "filtro": filtro, "fin": fin, "conocido": conocido,
            "origen": origen, "orden": orden}


# ---------------------------------------------------------------- responder


class ComentarioNoEncontrado(ErrorPantalla):
    """CONTRATOS §44.5 b: la publicación pedida cargó con sus comentarios y ESE no está (p. ej. era de otro reel).
    Sin esa seguridad (no cargó, pasó a otro reel…) es un ErrorPantalla normal: no se sabe."""


def _publicacion_con_otros(ctx: Contexto, url: str) -> bool:
    """¿Se ve la publicación pedida con comentarios cargados? Un reel tiene que seguir siendo el mismo (§44)."""
    pedido = id_reel(url)
    try:
        actual = ctx.pagina.url
        if pedido is not None and id_reel(actual) != pedido:
            return False
        return any(_id_de_articulo(a)[0] for a in articulos(ctx))
    except Exception:  # noqa: BLE001 — sin poder mirarlo, no se sabe
        return False


def _abrir_comentario(ctx: Contexto, url: str, cid: str):
    """Abre el enlace del comentario y devuelve su artículo. NoDisponible si ya no está; ComentarioNoEncontrado si la
    publicación cargó con otros comentarios y ese no aparece."""
    ir_y_cerrar(ctx, url_comentario(url, cid))  # Plan 2.0 (C2): primero se cierran las ventanas, después el vigía
    articulo = _articulo_por_id(ctx, cid)
    if not articulo.count() and not _no_disponible(ctx):
        _abrir_panel_reel(ctx, url)
    fin = time.monotonic() + ctx.carga_ms / 1000
    while True:
        if articulo.count():
            ctx.revisar()
            return articulo
        if _no_disponible(ctx):
            ctx.revisar()
            raise NoDisponible(f"El comentario {cid} no está disponible")
        if time.monotonic() >= fin:
            ctx.revisar()
            clase = ComentarioNoEncontrado if _publicacion_con_otros(ctx, url) else ErrorPantalla
            raise ctx.error(f"No se encontró el comentario {cid} en su publicación", clase)
        ctx.pagina.wait_for_timeout(PASO_MS)


# Lo que dice una caja de sí misma: aria-label y textos de ejemplo (placeholder), unidos con « | ».
_ETIQUETA_JS = """const etiqueta = e => ['aria-label', 'aria-placeholder', 'placeholder', 'data-placeholder']
    .map(x => (e.getAttribute(x) || '').trim()).filter(Boolean).join(' | ');"""
# Antes de pulsar «Responder», las cajas que ya hay (la de «Escribe un comentario…» de la publicación, entre otras)
# quedan marcadas: la de la respuesta es la que aparece DESPUÉS (CONTRATOS §32). Se guarda también cómo eran (su
# etiqueta, su texto y si tenían el foco), para ver si «Responder» las convirtió en la de responder (§40).
_MARCAR_CAJAS = """(s) => { %s
  const f = document.activeElement;
  document.querySelectorAll(s).forEach(e => { e.setAttribute('data-bot-previa', '1');
    e.setAttribute('data-bot-etiqueta', etiqueta(e)); e.setAttribute('data-bot-texto', (e.innerText || '').slice(0, 300));
    if (f && (e === f || e.contains(f))) e.setAttribute('data-bot-foco', '1'); else e.removeAttribute('data-bot-foco');
  }); }""" % _ETIQUETA_JS
# CONTRATOS §40 (reel real, 15 dic): la caja de responder puede estar FUERA del comentario (la fija de abajo, que
# «Reply» convierte en la de responder, o una nueva lejos). Vale una caja visible con alguna señal de que responde a
# ESE comentario: (E) su etiqueta dice «Reply to / Replying to / Responder a…» y, si se sabe el nombre, el suyo (en
# una caja de antes, la etiqueta tiene que haber cambiado); (M) lleva ahora la mención de la persona y antes no; (F)
# tiene el foco y antes no. Una etiqueta de respuesta con OTRO nombre la descarta. Si hay UNA candidata, se marca;
# ninguna o varias → no se elige (nunca a ciegas). Devuelve además un resumen para el diagnóstico.
_CAJA_GLOBAL = """([s, nombre, patron, marca]) => { %s
  const re = new RegExp(patron, 'i');
  const norm = t => (t || '').normalize('NFC').replace(/\\s+/g, ' ').trim().toLowerCase();
  const n = norm(nombre), f = document.activeElement;
  const info = Array.from(document.querySelectorAll(s)).filter(e => {
      const r = e.getBoundingClientRect(); return r.width > 0 && r.height > 0; }).map(e => {
    const previa = e.hasAttribute('data-bot-previa'), et = etiqueta(e), antes = e.getAttribute('data-bot-etiqueta') || '';
    const tx = norm(e.innerText), txAntes = norm(e.getAttribute('data-bot-texto'));
    const foco = !!f && (e === f || e.contains(f)), focoAntes = e.hasAttribute('data-bot-foco');
    const deRespuesta = et.split(' | ').some(x => re.test(x));
    const aOtro = deRespuesta && !!n && !norm(et).includes(n);
    const E = deRespuesta && !aOtro && (!previa || et !== antes);
    const M = !!n && tx.includes(n) && !txAntes.includes(n);
    const F = foco && (!previa || !focoAntes);
    return {e, previa, et, cambio: previa && (et !== antes || tx !== txAntes || foco !== focoAntes),
            candidata: !aOtro && (E || M || F), senal: (E ? 'E' : '') + (M ? 'M' : '') + (F ? 'F' : '')};
  });
  const candidatas = info.filter(x => x.candidata);
  if (candidatas.length === 1) candidatas[0].e.setAttribute('data-bot-caja', marca);
  return {elegida: candidatas.length === 1, cajas: info.length, nuevas: info.filter(x => !x.previa).length,
          candidatas: candidatas.length, cambio: info.some(x => x.cambio), foco: info.some(x => x.senal.includes('F')),
          etiquetas: info.slice(0, 4).map(x =>
            (x.previa ? '' : '+') + x.et.slice(0, 40) + (x.senal ? '(' + x.senal + ')' : ''))};
}""" % _ETIQUETA_JS
# Nombre del autor del comentario: el texto del primer enlace propio del artículo que no es su enlace permanente.
_NOMBRE_AUTOR = """(a) => { for (const l of Array.from(a.querySelectorAll('a[href]'))) {
    if (l.closest('[role="article"]') !== a) continue;
    let u; try { u = new URL(l.href, location.href); } catch (e) { continue; }
    if (/^\\d+$/.test(u.searchParams.get('comment_id') || '') || u.searchParams.get('reply_comment_id')) continue;
    const t = (l.innerText || '').replace(/\\s+/g, ' ').trim(); if (t) return t.slice(0, 80); }
  return ''; }"""
MAX_RESUMEN = 300
# La caja nueva más cercana al artículo, subiendo por sus contenedores mientras no lleven otro comentario de primer
# nivel. Una sola caja nueva → se marca con `marca`; ninguna o varias → false (nunca se elige a ciegas).
_CAJA_CERCANA = """(a, [cid, s, marca]) => {
  const otros = (el) => Array.from(el.querySelectorAll('a[href]')).some(l => {
    let u; try { u = new URL(l.href, location.href); } catch (e) { return false; }
    const c = u.searchParams.get('comment_id');
    return !!c && /^\\d+$/.test(c) && c !== cid && !u.searchParams.get('reply_comment_id'); });
  let nodo = a.parentElement;
  for (let i = 0; i < 6 && nodo && nodo !== document.body; i++, nodo = nodo.parentElement) {
    if (otros(nodo)) return false;
    const nuevas = Array.from(nodo.querySelectorAll(s)).filter(e => !e.hasAttribute('data-bot-previa'));
    if (nuevas.length === 1) { nuevas[0].setAttribute('data-bot-caja', marca); return true; }
    if (nuevas.length > 1) return false;
  }
  return false; }"""


def _marcar_cajas(ctx: Contexto) -> None:
    try:
        ctx.pagina.evaluate(_MARCAR_CAJAS, sel("comentario_editor").css)
    except Exception as e:  # noqa: BLE001
        raise ctx.error(f"No se pudieron marcar las cajas de texto antes de responder: {e}") from e


def nombre_autor(articulo) -> str:
    """Nombre del autor del comentario, tal como sale en su artículo ("" si no se puede leer)."""
    try:
        return normalizar(str(articulo.evaluate(_NOMBRE_AUTOR) or ""))
    except Exception:  # noqa: BLE001 — sin nombre solo quedan las señales que no lo necesitan
        return ""


def resumen_cajas(datos: dict | None) -> str:
    """Resumen corto (≤ MAX_RESUMEN) de las cajas que había, para calibrar con el Facebook real (CONTRATOS §40)."""
    if not isinstance(datos, dict):
        return "sin datos de las cajas"
    texto = (f"cajas={datos.get('cajas', '?')} nuevas={datos.get('nuevas', '?')} "
             f"candidatas={datos.get('candidatas', '?')} cambió={'sí' if datos.get('cambio') else 'no'} "
             f"foco={'sí' if datos.get('foco') else 'no'}")
    etiquetas = [normalizar(str(e)) for e in datos.get("etiquetas") or []]
    if etiquetas:
        texto += "; " + "; ".join(f"«{e}»" for e in etiquetas)
    return texto[:MAX_RESUMEN]


def _editor(ctx: Contexto, articulo, cid: str = "", nombre: str = ""):
    """El cuadro de respuesta de ESE comentario (CONTRATOS §28, §32 y §40). Primero, dentro de su artículo. Si no, el
    que apareció al pulsar «Responder» justo debajo del artículo (así lo pinta el Facebook real, 14 dic), dentro de
    un contenedor sin ningún otro comentario de primer nivel. Si no, en un reel (15 dic), la ÚNICA caja de la página
    que «Responder» convirtió en la de responder a ese comentario (`_CAJA_GLOBAL`). Nunca otra: «Write a comment…»
    sin cambios publica un comentario suelto (auditoría H1). Si falla, el error lleva un resumen de las cajas.
    Devuelve (caja, fuera): `fuera` = es la caja de la página (§40.7: no se borra su mención)."""
    css = sel("comentario_editor").css
    dentro = articulo.locator(css)
    marca = f"r{cid}-{time.monotonic_ns()}"
    caja = ctx.pagina.locator(f'[data-bot-caja="{marca}"]')
    datos: dict | None = None
    fin = time.monotonic() + ctx.elemento_ms / 1000
    while True:
        if dentro.count() and dentro.first.is_visible():
            return dentro.first, False
        if cid:
            try:
                cerca = articulo.evaluate(_CAJA_CERCANA, [cid, css, marca])
            except Exception:  # noqa: BLE001 — el artículo se repinta: se vuelve a mirar
                cerca = False
            if cerca and caja.count() and caja.first.is_visible():
                return caja.first, False
            try:
                datos = ctx.pagina.evaluate(_CAJA_GLOBAL, [css, nombre, RE_CAJA_RESPUESTA, marca])
            except Exception as e:  # noqa: BLE001 — la página se repinta: se vuelve a mirar
                log.debug("No se pudieron mirar las cajas de la página: %s", e)
                datos = None
            if isinstance(datos, dict) and datos.get("elegida") and caja.count() and caja.first.is_visible():
                log.info("Caja de respuesta del comentario %s fuera de su artículo: %s", cid, resumen_cajas(datos))
                return caja.first, True
        if time.monotonic() >= fin:
            break
        ctx.pagina.wait_for_timeout(PASO_MS)
    resumen = resumen_cajas(datos)
    if isinstance(datos, dict) and (datos.get("candidatas") or 0) > 1:
        raise ctx.error(f"Hay {datos['candidatas']} cajas que podrían ser la de responder a ese comentario: no se "
                        f"escribe en ninguna [{resumen}]")
    raise ctx.error(f"No apareció el cuadro para responder en ese comentario: no se escribe en ningún otro [{resumen}]")


_OTROS_COMENTARIOS = """(a, cid) => Array.from(a.querySelectorAll('a[href]')).some(l => {
  let u; try { u = new URL(l.href, location.href); } catch (e) { return false; }
  const c = u.searchParams.get('comment_id');
  return !!c && /^\\d+$/.test(c) && c !== cid && !u.searchParams.get('reply_comment_id'); })"""


def _solo_suyo(ctx: Contexto, articulo, cid: str) -> None:
    """CONTRATOS §28 (auditoría H6): el artículo donde se va a pulsar «Responder» no puede llevar el enlace permanente
    de OTRO comentario de primer nivel. Si lo lleva, no es el de ese comentario (p. ej. el de la publicación entera,
    si el comentario no lleva `role="article"`): su primer «Responder» sería el de otra persona."""
    try:
        otro = articulo.evaluate(_OTROS_COMENTARIOS, cid)
    except Exception as e:
        raise ctx.error(f"No se pudo comprobar el artículo del comentario {cid}: {e}") from e
    if otro:
        raise ctx.error(f"El artículo del comentario {cid} lleva otros comentarios: no se responde ahí")


_AL_FINAL = """el => { el.focus(); const r = document.createRange(); r.selectNodeContents(el); r.collapse(false);
  const s = window.getSelection(); s.removeAllRanges(); s.addRange(r); }"""


def _escribir_tras_mencion(ctx: Contexto, editor, texto: str, nombre: str) -> str:
    """CONTRATOS §40.7: en la caja de fuera del comentario (la fija del reel) NO se borra la mención que puso
    Facebook: borrarla puede quitar el modo respuesta y la respuesta saldría suelta. Se escribe detrás. Solo si la
    caja está vacía o lleva únicamente la mención de esa persona; si no, no se escribe. Devuelve el texto final."""
    crudo = editor.inner_text()
    previo = normalizar(crudo)
    propio = normalizar(nombre).lstrip("@").casefold()
    if previo and not (propio and previo.lstrip("@").casefold() == propio):
        raise ctx.error(f"La caja de responder ya tenía otro texto («{previo[:40]}»): no se escribe")
    editor.evaluate(_AL_FINAL)
    teclear(ctx, editor, (" " if previo and not crudo[-1:].isspace() else "") + texto, clic=False)
    ctx.revisar()
    final = normalizar(f"{previo} {texto}")
    if normalizar(editor.inner_text()) != final:
        raise ctx.error("El texto de la respuesta no coincide con el que había que escribir")
    return final


def _escribir(ctx: Contexto, editor, texto: str) -> None:
    for intento in range(2):
        vaciar(ctx, editor)  # fuera la mención «@Nombre» que pone Facebook (§3.4 paso 3)
        teclear(ctx, editor, texto)
        ctx.revisar()
        if escrito_bien(editor, texto):
            return
        log.warning("Intento %s: el texto de la respuesta no coincide", intento + 1)
    raise ctx.error("El texto de la respuesta no coincide con el que había que escribir")


# Caja «Escribe un comentario…» de la publicación (para la @mención, D7). Sin comprobar con el real salvo la 1.ª.
RE_CAJA_PUBLICACION = (r"escribe un comentario|write a comment|comenta como|comment as|añade un comentario|"
                       r"add a comment")
INTENTOS_CAJA = 2  # la caja del comentario: 1 intento + 1 reintento
CONFIRMAR_MS = 3_000  # C5: ~3 s esperando la respuesta del servidor; sin volver a abrir la página
_CAJA_PUBLICACION = """([s, patron, marca]) => { %s
  const re = new RegExp(patron, 'i');
  const e = Array.from(document.querySelectorAll(s)).find(x => { const r = x.getBoundingClientRect();
    return r.width > 0 && r.height > 0 && etiqueta(x).split(' | ').some(t => re.test(t)); });
  if (e) e.setAttribute('data-bot-publicacion', marca); return !!e; }""" % _ETIQUETA_JS


def _caja_del_comentario(ctx: Contexto, articulo, cid: str, nombre: str):
    """«Responder» dentro del comentario y su caja. (caja, fuera). ErrorPantalla si no aparece."""
    boton = _boton(ctx, articulo, RE_RESPONDER)
    if not ctx.aparece(boton):
        if _no_disponible(ctx):
            raise NoDisponible(f"No se puede responder al comentario {cid}")
        raise ctx.error(f"No aparece «Responder» en el comentario {cid}")
    _solo_suyo(ctx, articulo, cid)
    _marcar_cajas(ctx)
    boton.first.click()
    ctx.revisar()
    return _editor(ctx, articulo, cid, nombre)


def _publicar(ctx: Contexto) -> tuple[str | None, str | None]:
    """Intro y ~3 s escuchando «crear comentario» (C5). (id nuevo, id del padre) o (None, None) si no llegó: se da
    por publicado igual (nunca se repite). Spam / bloqueo → el vigía lanza AvisoFacebook."""
    with Escucha(ctx.pagina, RUTA_GRAPHQL) as escucha:
        pulsar_intro(ctx)  # ← desde aquí, el comentario pudo publicarse
        fin = time.monotonic() + min(CONFIRMAR_MS, ctx.verificar_ms) / 1000
        while time.monotonic() < fin:
            for op, datos in escucha.nuevos():
                if op and op not in OPERACIONES_CREAR_COMENTARIO and "comment_create" not in str(datos)[:5000]:
                    continue
                nuevo, padre = _creado(datos)
                if nuevo:
                    ctx.revisar()
                    return nuevo, padre
            ctx.revisar()
            ctx.pagina.wait_for_timeout(PASO_MS)
    ctx.revisar()
    return None, None


def _mencion(ctx: Contexto, texto: str, nombre: str, antes: str = "") -> dict:
    """D7: comentario de primer nivel en la publicación con «@nombre» delante, eligiendo a la persona en el
    desplegable de mención si sale (si no, queda «@nombre» escrito). SinCaja si no está la caja de la publicación."""
    nombre = normalizar(nombre).lstrip("@")
    marca = f"p{time.monotonic_ns()}"
    try:
        hay = ctx.pagina.evaluate(_CAJA_PUBLICACION, [sel("comentario_editor").css, RE_CAJA_PUBLICACION, marca])
    except Exception:  # noqa: BLE001
        hay = False
    if not hay or not nombre:
        raise ctx.error("No apareció la caja del comentario ni la de la publicación: no se publica nada"
                        + (f" (último intento: {antes})" if antes else ""), SinCaja)
    editor = ctx.pagina.locator(f'[data-bot-publicacion="{marca}"]').first
    vaciar(ctx, editor)
    teclear(ctx, editor, "@" + nombre, clic=False)
    opcion = ctx.pagina.locator('[role="listbox"] [role="option"]').filter(has_text=nombre)
    if ctx.aparece(opcion, ctx.elemento_ms):
        opcion.first.click()
    else:
        log.info("No salió el desplegable de mención para «%s»: queda escrito «@%s»", nombre, nombre)
    editor.evaluate(_AL_FINAL)
    teclear(ctx, editor, ("" if editor.inner_text()[-1:].isspace() else " ") + texto, clic=False)
    ctx.revisar()
    if normalizar(editor.inner_text()).lstrip("@") != normalizar(f"{nombre} {texto}"):
        raise ctx.error("El texto de la @mención no coincide con el que había que escribir")
    nuevo, _padre = _publicar(ctx)
    return {"respuesta_id": nuevo, "via": "mencion", "existe": True}


def responder(ctx: Contexto, url: str, cid: str, texto: str, nombre: str = "", cuenta_alias: str | None = "") -> dict:
    """Plan 2.0 (§4.2, D7): `{"respuesta_id", "via": "respuesta" | "mencion", "existe"}`.
    En la caja de ESE comentario; si no aparece, 1 reintento; si tampoco, comentario en la publicación con @mención.
    Comentario borrado (o la publicación) → `existe = False` y nada publicado (el VPS no manda el DM). Tras Intro
    nunca se repite. `cuenta_alias` se queda para el trabajo `ya_respondido` (se quita en la tarea 9)."""
    if not normalizar(texto):
        raise ErrorPantalla("Texto vacío: no se publica nada")
    ultimo = ""
    for intento in range(INTENTOS_CAJA):
        try:
            articulo = _abrir_comentario(ctx, url, cid)
            nombre = nombre or nombre_autor(articulo)
            editor, fuera = _caja_del_comentario(ctx, articulo, cid, nombre)
        except (NoDisponible, ComentarioNoEncontrado) as e:
            log.info("El comentario %s ya no está (%s): no se responde", cid, e)
            return {"respuesta_id": None, "via": None, "existe": False}
        except AvisoFacebook:
            raise
        except ErrorPantalla as e:
            log.warning("Intento %s: sin caja para responder al comentario %s (%s)", intento + 1, cid, e)
            ultimo = e.detalle
            continue
        if fuera:
            _escribir_tras_mencion(ctx, editor, texto, nombre)
        else:
            _escribir(ctx, editor, texto)
        nuevo, padre = _publicar(ctx)
        # §27/§28: tiene que colgar de SU comentario (por la respuesta del servidor o su enlace en la página, sin
        # recargar). Colgada de otro o suelta → AvisoFacebook (se para). No se sabe → sin id, pero publicada.
        bien = bool(nuevo) and _comprobar_padre(ctx, cid, nuevo, padre)
        return {"respuesta_id": nuevo if bien else None, "via": "respuesta", "existe": True}
    log.info("Sin caja en el comentario %s tras %s intentos: comentario con @mención (D7)", cid, INTENTOS_CAJA)
    return _mencion(ctx, texto, nombre, ultimo)


def _padre_en_pagina(ctx: Contexto, nuevo: str) -> str | None:
    """De qué comentario cuelga la respuesta `nuevo`, por su enlace permanente en la página
    (`comment_id=<padre>&reply_comment_id=<nuevo>`). "" si salió como comentario suelto (`comment_id=<nuevo>` sin
    `reply_comment_id`, §28). None si no sale en `ESPERA_CARGA_MS`."""
    fin = time.monotonic() + ESPERA_CARGA_MS / 1000
    while True:
        for art in articulos(ctx):
            c, r = _id_de_articulo(art)
            if r == nuevo:
                return c
            if c == nuevo and r is None:
                return ""
        if time.monotonic() >= fin:
            return None
        ctx.pagina.wait_for_timeout(PASO_MS)


def _comprobar_padre(ctx: Contexto, cid: str, nuevo: str, padre: str | None) -> bool:
    """CONTRATOS §27: la respuesta nueva tiene que colgar de SU comentario. Si cuelga de otro, se para (con captura):
    reintentar publicaría otra en el suyo y la equivocada se quedaría a la vista. True = cuelga del suyo.
    §28 (auditoría H1): False = no se sabe de cuál cuelga (pudo salir como comentario suelto): no se da por buena."""
    if padre is None:
        padre = _padre_en_pagina(ctx, nuevo)
    if padre is None:
        log.warning("No se sabe de qué comentario cuelga la respuesta %s: se busca bajo el comentario %s", nuevo, cid)
        return False
    if padre == cid:
        return True
    donde = f"en el comentario {padre}" if padre else "como comentario suelto de la publicación"
    detalle = f"La respuesta {nuevo} se publicó {donde}, no en {cid}: hay que borrarla a mano"
    log.error(detalle)
    captura = None
    try:
        captura = str(ctx.nav.captura("respuesta-en-otro-comentario")[0])
    except Exception as e:  # noqa: BLE001 — sin captura también hay que parar
        log.warning("No se pudo guardar la captura: %s", e)
    raise AvisoFacebook("desconocido", detalle, captura)


def _desplegar(ctx: Contexto, articulo) -> bool:
    """Pulsa «Ver N respuestas» hasta que no quede ninguno. False si había y no se pudo."""
    for _ in range(6):
        boton = _boton(ctx, articulo, RE_VER_RESPUESTAS)
        if not boton.count():
            return True
        try:
            boton.first.click()
        except Exception:  # noqa: BLE001
            return False
        ctx.revisar()
        ctx.pagina.wait_for_timeout(800)
    return not _boton(ctx, articulo, RE_VER_RESPUESTAS).count()


_VER_FUERA = """(args) => { const [css, patron] = args; const re = new RegExp(patron, 'i');
  return Array.from(document.querySelectorAll(css)).some(b => !b.closest('[role="article"]') &&
    re.test((b.innerText || b.textContent || '').trim()) && b.getBoundingClientRect().height > 0); }"""


def _ver_respuestas_fuera(ctx: Contexto) -> bool:
    """§28 (auditoría H2): ¿hay un «Ver N respuestas» FUERA de todo artículo? Entonces no se sabe de qué comentario
    son esas respuestas ni si alguna es nuestra: «no se sabe», nunca «no hay»."""
    try:
        return bool(ctx.pagina.evaluate(_VER_FUERA, [sel("comentario_responder").css, RE_VER_RESPUESTAS]))
    except Exception:  # noqa: BLE001
        return True


def _buscar_propia(ctx: Contexto, url: str, cid: str, cuenta_alias: str | None = "",
                   prefijo: str = "") -> tuple[str | None, bool]:
    """(id de una respuesta NUESTRA bajo el comentario —«?» si la hay pero sin id legible— o None, dudoso).
    `dudoso`: hay respuestas con alias que podrían ser nuestras, pero no se sabe el alias de la cuenta, o hay
    respuestas sin desplegar fuera del artículo (§28)."""
    articulo = _abrir_comentario(ctx, url, cid)
    if not _desplegar(ctx, articulo):
        raise ctx.error(f"No se pudieron desplegar las respuestas del comentario {cid}")
    sueltas = _ver_respuestas_fuera(ctx)
    fin = time.monotonic() + ESPERA_CARGA_MS / 1000
    while True:
        dudoso = sueltas
        for art in articulos(ctx):
            c, r = _id_de_articulo(art)
            if c != cid or r is None:
                continue
            if not normalizar(art.get("texto") or "").startswith(prefijo):
                continue
            propia = _es_de_cuenta(art.get("enlaces") or [], ctx.cuenta_id, cuenta_alias)
            if propia:
                return r or "?", False
            dudoso = dudoso or propia is None
        if time.monotonic() >= fin:
            return None, dudoso
        ctx.pagina.wait_for_timeout(PASO_MS)


def _respuesta_propia(ctx: Contexto, url: str, cid: str, cuenta_alias: str | None = "", prefijo: str = "") -> str | None:
    """Id de una respuesta NUESTRA bajo el comentario («?» si la hay pero sin id legible); None si no hay."""
    return _buscar_propia(ctx, url, cid, cuenta_alias, prefijo)[0]


def estado_comentario(ctx: Contexto, url: str, cid: str,
                      cuenta_alias: str | None = "") -> tuple[bool | None, bool | None]:
    """(respondido, existe) del trabajo `ya_respondido`.
    `respondido` (§3.4): ¿hay una respuesta de la propia cuenta bajo el comentario? None = no se puede saber: también
    si hay respuestas con alias y no se sabe el alias de la cuenta (CONTRATOS §15.1: nunca False a ciegas).
    `existe` (CONTRATOS §44.5 b, lo mira el VPS antes del DM): True si se abrió el comentario; False si la publicación
    dice que no está disponible o cargó con otros comentarios y ese no aparece; None si no se pudo saber."""
    try:
        propia, dudoso = _buscar_propia(ctx, url, cid, cuenta_alias)
    except (NoDisponible, ComentarioNoEncontrado) as e:
        log.warning("El comentario %s no está en su publicación: %s", cid, e.detalle)
        return None, False
    except ErrorPantalla as e:
        log.warning("No se pudo abrir el comentario %s o mirar sus respuestas: %s", cid, e.detalle)
        return None, None
    if propia is not None:
        return True, True
    if dudoso:
        log.warning("Comentario %s: hay respuestas que podrían ser nuestras y no se pueden comprobar: no se sabe", cid)
        return None, True
    return False, True


def ya_respondido(ctx: Contexto, url: str, cid: str, cuenta_alias: str | None = "") -> bool | None:
    """`ya_respondido` (§3.4): solo `respondido` de `estado_comentario`."""
    return estado_comentario(ctx, url, cid, cuenta_alias)[0]
