"""Chat de Messenger web (adaptado a fondo del `chat.py` de TikTok; DISENO-PERFIL.md §3.3).

Pasos de un envío (los números son los de §3.3):
2. Abre `facebook.com/messages/t/<número>` (Facebook puede llevar a `/messages/e2ee/t/<número>`).
3. Confirma que el chat es de esa persona: la dirección es la de su chat (la suya o, en un chat cifrado,
   /messages/e2ee/t/<número del chat>) Y la cabecera enlaza a su número. Si no → no escribe nada → ChatSinConfirmar.
   Calibración del 11 dic: en un chat cifrado el número de la dirección es el del CHAT, no el de la persona.
4. Si ya hay un mensaje nuestro con la marca de ESTA publicación (`utm_content=perfil-<post>`), no escribe:
   `ya_estaba`. Protege I1 si la base del VPS vuelve de una copia.
5. Sin cuadro de escribir y con «No puedes enviar mensajes…» → `cerrado`.
6. Teclea a ritmo humano y comprueba el texto (si no coincide, borra y teclea otra vez UNA vez).
7. `pulsar_intro`: antes mira el plazo y apunta «pulsado» en el diario. Es el único Intro que publica.
8. Ve aparecer el mensaje como nuestro y mira si tiene aviso debajo.
9. Espera `asentar_ms`, vuelve a abrir el chat DESDE CERO y lo busca otra vez (`_guardado` de TikTok).
10. Visto y sin aviso → `enviado`, con la firma del mensaje.

Qué cuenta como DM confirmado (I2): el mensaje está en el chat DESPUÉS de recargarlo, es nuestro, empieza por los
primeros 30 caracteres del texto, hay uno más que antes de enviar y no tiene marca de error.
"""

from __future__ import annotations

import hashlib
import logging
import re
import time
from dataclasses import dataclass
from urllib.parse import urlparse

from bot.agente.pantallas import AvisoFacebook, ChatSinConfirmar, ErrorPantalla
from bot.agente.pantallas.comun import (
    Contexto,
    escrito_bien,
    normalizar,
    pulsar_intro,
    teclear,
    vaciar,
)
from bot.agente.selectores import (
    AVISOS_CHAT,
    CHAT_CERRADO,
    MARCAS_PROPIO,
    NO_ENVIADO,
    RE_BOTON_ACEPTAR,
    RE_ENLACE_ALIAS,
    QUIEN_PROPIO,
    RE_ENLACE_NUMERO,
    RE_ID_MENSAJE,
    RE_MENSAJE_QUIEN,
    RE_RUTA_CHAT,
    es_de_facebook,
    sel,
    url_chat,
)

log = logging.getLogger("bot.agente.pantallas.chat")

PREFIJO_VERIFICAR = 30
INTENTOS_ESCRIBIR = 2
ESPERA_LISTA_MS = 3_000  # antes de mirar los mensajes: a que salga alguno (un chat nuevo no tiene ninguno)
ASENTAR_ANTES_DE_ESCRIBIR_MS = 800
PASO_MS = 250


@dataclass(frozen=True)
class Mensaje:
    propio: bool
    texto: str
    aviso: str = ""


@dataclass(frozen=True)
class Envio:
    """enviado | ya_estaba | cerrado | no_confirmado (se pulsó Intro pero no se pudo confirmar → incierto)."""

    estado: str
    firma: str | None = None
    detalle: str = ""


_LEER_MENSAJES = """([fila, texto, marca, aviso]) => Array.from(document.querySelectorAll(fila)).map(r => {
  const m = Array.from(r.querySelectorAll(marca)).map(e => (e.textContent || '').trim().toLowerCase());
  const t = Array.from(r.querySelectorAll(texto)).filter(e => !e.parentElement.closest('[dir="auto"] [dir="auto"]'));
  const a = r.querySelector(aviso);
  return {etiqueta: r.getAttribute('aria-label') || '', id: r.getAttribute('data-message-id') || '', marcas: m,
          texto: t.map(e => e.innerText || e.textContent || '').join('\\n'),
          aviso: a ? (a.innerText || a.textContent || '') : ''};
})"""


def es_propio(etiqueta: str, marcas: list[str] | None = None) -> bool:
    """¿Lo escribió la cuenta? Por el aria-label del mensaje («At 9:07 AM, You: …»); si no lo hay, por el texto
    oculto «Enviaste» / «You sent» (plan B)."""
    m = re.match(RE_MENSAJE_QUIEN, etiqueta or "")
    if m:
        return m.group(1).strip().casefold() in QUIEN_PROPIO
    return any((x or "").strip().casefold() in MARCAS_PROPIO for x in marcas or [])


def numero_de_mensaje(id_mensaje: str) -> str | None:
    """Número de la persona del chat según el data-message-id («<número>@msgr.<id>»)."""
    m = re.match(RE_ID_MENSAJE, id_mensaje or "")
    return m.group(1) if m else None


def _crudos(ctx: Contexto) -> list[dict]:
    return ctx.pagina.evaluate(_LEER_MENSAJES, [sel("chat_mensaje").css, sel("chat_mensaje_texto").css,
                                                sel("chat_marca_propio").css, sel("chat_aviso_mensaje").css])


def leer_mensajes(ctx: Contexto) -> list[Mensaje]:
    return [Mensaje(es_propio(m["etiqueta"], m["marcas"]), normalizar(m["texto"]), normalizar(m["aviso"]))
            for m in _crudos(ctx)]


def firmas(numero: str, mensajes: list[Mensaje]) -> list[str]:
    """Firma de cada mensaje (§2.7, Lecturas): su número, quién lo escribió, su texto y los dos anteriores.
    Igual cada vez que se lee el mismo chat; el VPS la usa como `mid = perfil:<firma>` y como `ultimo_visto`.
    No guarda el texto: es un resumen (SHA-256)."""
    salida = []
    for i in range(len(mensajes)):
        trozo = [f"{int(m.propio)}:{normalizar(m.texto)}" for m in mensajes[max(0, i - 2):i + 1]]
        salida.append(hashlib.sha256("\x1f".join([str(numero), *trozo]).encode("utf-8")).hexdigest()[:32])
    return salida


_ENLACES_CABECERA = """els => els.filter(e => !e.closest('[role="log"]')).map(e => e.href)"""


def _enlaces_cabecera(ctx: Contexto) -> list[str]:
    """Enlaces del chat que NO están dentro de los mensajes (cabecera y panel de la persona)."""
    return ctx.loc(sel("chat_cabecera_enlace")).evaluate_all(_ENLACES_CABECERA)


def _cabecera_es_de(ctx: Contexto, numero: str, alias: str = "") -> bool:
    """La cabecera enlaza al perfil de esa persona: por su número o, si el VPS lo sabe, por su alias."""
    hrefs = _enlaces_cabecera(ctx)
    patrones = [re.compile(RE_ENLACE_NUMERO.format(numero=re.escape(numero)))]
    if alias:
        patrones.append(re.compile(RE_ENLACE_ALIAS.format(alias=re.escape(alias)), re.IGNORECASE))
    return any(p.search(h or "") for h in hrefs for p in patrones)


def _ruta_es_de(ctx: Contexto, numero: str) -> bool:
    """La dirección es la del chat con esa persona: /messages/t/<su número> o un chat cifrado (/messages/e2ee/t/<n.º
    del chat>, que no es el suyo: entonces lo confirma la cabecera)."""
    ruta = urlparse(ctx.pagina.url or "").path
    m = RE_RUTA_CHAT.search(ruta)
    return bool(m and (m.group(1) == numero or "/e2ee/" in ruta))


def _texto_principal(ctx: Contexto) -> str:
    try:
        return normalizar(ctx.loc(sel("chat_principal")).first.inner_text(timeout=1_000)).casefold()
    except Exception:  # noqa: BLE001
        return ""


def _boton_aceptar(ctx: Contexto):
    return ctx.loc(sel("chat_aceptar_solicitud")).filter(has_text=re.compile(RE_BOTON_ACEPTAR, re.IGNORECASE))


def _cargado(ctx: Contexto) -> bool:
    """El chat cargó: su lista de mensajes o el cuadro de escribir, y sin la rueda «Loading...» en la lista (capturas
    del 13 dic: mientras carga, la cabecera aún no enlaza al perfil). False si no sale nada en `carga_ms`; si sigue
    cargando, True y deciden las comprobaciones de después (CONTRATOS §25)."""
    if not ctx.aparece(ctx.loc(sel("chat_cargado")), ctx.carga_ms):
        return False
    cargando = ctx.loc(sel("chat_cargando"))
    fin = time.monotonic() + ctx.carga_ms / 1000
    while cargando.count() and time.monotonic() < fin:
        ctx.pagina.wait_for_timeout(PASO_MS)
    return True


# CONTRATOS §34: número → su chat cifrado ya confirmado (/messages/e2ee/t/<hilo>). En el Facebook real,
# /messages/t/<número> sigue abriendo el chat VIEJO y, tras el primer mensaje por «New message», su «Continue» ya no
# lleva a ningún sitio (log del cliente, 14 dic): sin esto, el DM salía pero quedaba «en el aire».
_CIFRADOS: dict[str, str] = {}


def _es_chat_cifrado(url: str) -> bool:
    ruta = urlparse(url or "").path
    return bool(es_de_facebook(url) and "/e2ee/" in ruta and RE_RUTA_CHAT.search(ruta))


def _recordar_cifrado(ctx: Contexto, numero: str) -> None:
    if _es_chat_cifrado(ctx.pagina.url):
        _CIFRADOS[numero] = ctx.pagina.url


def _abrir_recordado(ctx: Contexto, numero: str, alias: str) -> bool:
    """Abre el chat cifrado recordado de esa persona y confirma que es el suyo. False si no hay o ya no vale."""
    donde = _CIFRADOS.get(numero)
    if not donde:
        return False
    try:
        return _reabrir_cifrado(ctx, donde, numero, alias)
    except AvisoFacebook:
        raise
    except Exception as e:  # noqa: BLE001 — ya no es suyo o no carga: se olvida y se va por el camino de siempre
        log.warning("El chat cifrado recordado de %s ya no vale (%s): se abre por su número", numero, e)
        _CIFRADOS.pop(numero, None)
        return False


def abrir(ctx: Contexto, numero: str, aceptar: bool = False, alias: str = "") -> str:
    """Abre el chat con la persona y confirma que es el suyo. Devuelve «editor» (se puede escribir), «cerrado»
    (no se le puede escribir) o «solicitud» (escribió primero y no se ha aceptado; solo si `aceptar` es False).
    ChatSinConfirmar si no se puede confirmar que es su chat; ErrorPantalla si no carga."""
    if _abrir_recordado(ctx, numero, alias):  # §34: primero su chat cifrado ya conocido
        return _estado(ctx, numero, aceptar)
    ctx.ir(url_chat(numero))
    if not _cargado(ctx):
        ctx.revisar()
        raise ctx.error(f"No se abrió el chat con {numero}")
    if not (_ruta_es_de(ctx, numero) and _cabecera_es_de(ctx, numero, alias)):
        ctx.pagina.wait_for_timeout(1_500)  # la cabecera puede tardar en rellenarse
        ctx.revisar()
        if not (_ruta_es_de(ctx, numero) and _cabecera_es_de(ctx, numero, alias)):
            raise ctx.error(f"No se pudo confirmar que el chat abierto es el de {numero}", ChatSinConfirmar)
    nombre = _nombre_cabecera(ctx, numero, alias)  # el de SU chat, ya confirmado por su número
    if _pasar_al_cifrado(ctx, numero):
        # Otra página: se vuelve a confirmar que es su chat antes de escribir nada.
        if not _cargado(ctx):
            ctx.revisar()
            raise ctx.error(f"No se abrió el chat cifrado con {numero}")
        if _es_mensaje_nuevo(ctx):
            # Capturas del 13 dic (decisión del usuario, 14 dic): sin chat cifrado aún, «Continue» lleva a «New
            # message to <nombre>», sin enlace a su perfil. Vale si se llegó desde SU chat (ya confirmado) y en
            # «To:» solo está ese mismo nombre. Después de enviar, se confirma por su número como siempre.
            if not _nuevo_es_de(ctx, nombre):
                ctx.pagina.wait_for_timeout(1_500)
                ctx.revisar()
                if not _nuevo_es_de(ctx, nombre):
                    raise ctx.error(f"No se pudo confirmar que el mensaje nuevo es para {numero}", ChatSinConfirmar)
        elif not (_ruta_es_de(ctx, numero) and _cabecera_es_de(ctx, numero, alias)):
            ctx.pagina.wait_for_timeout(1_500)
            ctx.revisar()
            if not (_ruta_es_de(ctx, numero) and _cabecera_es_de(ctx, numero, alias)):
                raise ctx.error(f"No se pudo confirmar que el chat cifrado es el de {numero}", ChatSinConfirmar)
    _recordar_cifrado(ctx, numero)  # §34: solo si ya está confirmado que es suyo
    return _estado(ctx, numero, aceptar)


_NOMBRES_ENLACES = """els => els.filter(e => !e.closest('[role="log"]')).map(e => [e.href, e.innerText || ''])"""
_NOMBRES_DESTINATARIOS = """els => els.map(e => e.innerText || e.textContent || '')"""


def _nombre_cabecera(ctx: Contexto, numero: str, alias: str = "") -> str:
    """Nombre que enseña la cabecera junto al enlace a SU perfil ("" si no lo hay o hay más de uno)."""
    patrones = [re.compile(RE_ENLACE_NUMERO.format(numero=re.escape(numero)))]
    if alias:
        patrones.append(re.compile(RE_ENLACE_ALIAS.format(alias=re.escape(alias)), re.IGNORECASE))
    try:
        pares = ctx.loc(sel("chat_cabecera_enlace")).evaluate_all(_NOMBRES_ENLACES)
    except Exception:  # noqa: BLE001
        return ""
    nombres = {normalizar(t) for h, t in pares if normalizar(t) and any(p.search(h or "") for p in patrones)}
    return next(iter(nombres)) if len(nombres) == 1 else ""


def _es_mensaje_nuevo(ctx: Contexto) -> bool:
    return urlparse(ctx.pagina.url or "").path.rstrip("/") == "/messages/new"


def _nuevo_es_de(ctx: Contexto, nombre: str) -> bool:
    """«New message»: en «To:» hay una sola persona y es `nombre` (el de su chat confirmado). Sin nombre, nunca."""
    if not nombre:
        return False
    try:
        vistos = ctx.loc(sel("chat_nuevo_destinatario")).evaluate_all(_NOMBRES_DESTINATARIOS)
    except Exception:  # noqa: BLE001
        return False
    nombres = {normalizar(v).casefold() for v in vistos if normalizar(v)}  # Facebook pinta la lista dos veces
    return nombres == {nombre.casefold()}


def _pasar_al_cifrado(ctx: Contexto, numero: str) -> bool:
    """Chat viejo (de antes del cifrado) sin cuadro de escribir: pulsa «Continue», que lleva al chat cifrado de esa
    persona (captura del 12 dic). True si lo pulsó."""
    editor = ctx.loc(sel("chat_editor"))
    boton = ctx.loc(sel("chat_continuar_cifrado"))
    # Captura del 13 dic: «Continue» puede salir un poco después que el chat. Se espera a ver el cuadro de escribir,
    # «Continue» o el aviso de chat cerrado; antes se miraba una sola vez y el DM acababa en «no muestra ni el
    # cuadro de texto ni el aviso de cerrado».
    fin = time.monotonic() + ctx.elemento_ms / 1000
    while True:
        if editor.count() and editor.first.is_visible():
            return False
        if boton.count() == 1 and boton.first.is_visible():
            break
        if (any(f in _texto_principal(ctx) for f in CHAT_CERRADO) or _boton_aceptar(ctx).count()
                or time.monotonic() >= fin):
            return False
        ctx.pagina.wait_for_timeout(PASO_MS)
    antes = ctx.pagina.url
    # §34 (log del 13 dic): Facebook repinta el chat y el botón se suelta del DOM; un clic sin plazo esperaba 30 s y
    # el DM fallaba. Clics cortos, hasta que cambie la dirección o se acabe el tiempo.
    fin = time.monotonic() + ctx.elemento_ms / 1000
    while True:
        try:
            boton.first.click(timeout=3_000)
            break
        except AvisoFacebook:
            raise
        except Exception:  # noqa: BLE001
            ctx.revisar()
            if ctx.pagina.url != antes or time.monotonic() >= fin:
                break
            ctx.pagina.wait_for_timeout(PASO_MS)
    log.info("Chat de %s de antes del cifrado: se pasa al chat cifrado", numero)
    try:
        ctx.pagina.wait_for_url(lambda u: u != antes, timeout=ctx.carga_ms)
    except Exception:  # noqa: BLE001 — si no cambia, lo dirá la comprobación de después
        ctx.revisar()
    return True


def _numero_de_enlace(href: str) -> str | None:
    """Número del perfil de un enlace: profile.php?id=<n>, facebook.com/<n> o /people/<nombre>/<n>."""
    for patron in (r"profile\.php\?(?:[^#]*&)?id=(\d{1,30})(?:[&#]|$)", r"facebook\.com/(\d{1,30})/?(?:[?#]|$)",
                   r"facebook\.com/people/[^/?#]+/(\d{1,30})/?(?:[?#]|$)"):
        m = re.search(patron, href or "")
        if m:
            return m.group(1)
    return None


def _es_alias(href: str) -> bool:
    from bot.agente.pantallas.perfil import alias_de_url

    return bool(alias_de_url(href, ""))


def persona_del_chat(ctx: Contexto) -> str | None:
    """Número de la persona del chat abierto (para la bandeja, que solo sabe el número del CHAT): el de la cabecera
    y, si hay mensajes, el mismo que su data-message-id. Si la cabecera solo enlaza a un alias, vale el de los
    mensajes. None = no es el chat de UNA persona (grupo) o no se sabe."""
    hrefs = _enlaces_cabecera(ctx)
    en_cabecera = {n for n in (_numero_de_enlace(h) for h in hrefs) if n}
    en_mensajes = {n for n in (numero_de_mensaje(m["id"]) for m in _crudos(ctx)) if n}
    if len(en_cabecera) == 1:
        persona = next(iter(en_cabecera))
        return persona if not en_mensajes or en_mensajes == {persona} else None
    if not en_cabecera and len(en_mensajes) == 1 and any(_es_alias(h) for h in hrefs):
        return next(iter(en_mensajes))
    return None


def abrir_hilo(ctx: Contexto, hilo: str) -> tuple[str, str]:
    """Bandeja: abre un chat por el número de su dirección y dice de quién es. (número de la persona, estado como en
    `abrir`). ChatSinConfirmar si no es el chat de UNA persona; ErrorPantalla si no carga. Nunca acepta solicitudes."""
    ctx.ir(url_chat(hilo))
    if not _cargado(ctx):
        ctx.revisar()
        raise ctx.error(f"No se abrió el chat {hilo}")
    persona = persona_del_chat(ctx)
    if persona is None:
        ctx.pagina.wait_for_timeout(1_500)  # la cabecera puede tardar en rellenarse
        ctx.revisar()
        persona = persona_del_chat(ctx)
        if persona is None:
            raise ctx.error(f"El chat {hilo} no es de una sola persona", ChatSinConfirmar)
    return persona, _estado(ctx, persona, False)


def _estado(ctx: Contexto, numero: str, aceptar: bool) -> str:
    """«editor», «cerrado» o «solicitud» del chat ya confirmado."""
    fin = time.monotonic() + ctx.elemento_ms / 1000
    while True:
        editor = ctx.loc(sel("chat_editor"))
        if editor.count() and editor.first.is_visible():
            ctx.revisar()
            return "editor"
        texto = _texto_principal(ctx)
        if any(f in texto for f in CHAT_CERRADO):
            ctx.revisar()
            return "cerrado"
        boton = _boton_aceptar(ctx)
        if boton.count() and boton.first.is_visible():
            if not aceptar:
                ctx.revisar()
                return "solicitud"
            boton.first.click()  # solo el botón de texto EXACTO «Aceptar» (nunca «Bloquear» ni «Eliminar»)
            ctx.revisar()
            log.info("Solicitud de mensajes de %s aceptada para poder contestarle", numero)
            aceptar = False  # una vez
        if time.monotonic() >= fin:
            ctx.revisar()
            raise ctx.error(f"El chat con {numero} no muestra ni el cuadro de texto ni el aviso de cerrado")
        ctx.pagina.wait_for_timeout(PASO_MS)


def _esperar_mensajes(ctx: Contexto, ms: int) -> None:
    ctx.aparece(ctx.loc(sel("chat_mensaje")), ms)


def _con_prefijo(mensajes: list[Mensaje], prefijo: str) -> list[int]:
    return [i for i, m in enumerate(mensajes) if m.propio and normalizar(m.texto).startswith(prefijo)]


def _tiene_marca(texto: str, marca: str) -> bool:
    """La marca exacta: después no puede venir nada que alargue el id (`perfil-500` no es `perfil-5001` ni
    `perfil-500_2`). Si casara con otra publicación, se daría por enviado un DM que no salió (I2)."""
    return bool(marca) and re.search(re.escape(marca) + r"(?![\w-])", texto) is not None


def _con_marca(mensajes: list[Mensaje], marca: str) -> list[int]:
    return [i for i, m in enumerate(mensajes) if m.propio and _tiene_marca(m.texto, marca)]


def clasificar_aviso(texto: str) -> str:
    """cerrado | demasiado_rapido | restringido | contenido | desconocido (AVISOS_CHAT en selectores.py)."""
    buscado = normalizar(texto).casefold().replace("’", "'")
    for clase, frases in AVISOS_CHAT.items():
        if any(f.replace("’", "'") in buscado for f in frases):
            return clase
    return "desconocido"


def _no_salio(aviso: str) -> bool:
    """¿El aviso dice solo «no se envió» (sin ninguna clase conocida)? Entonces el mensaje no salió."""
    return clasificar_aviso(aviso) == "desconocido" and any(n in aviso.casefold() for n in NO_ENVIADO)


def _por_aviso(ctx: Contexto, numero: str, mensaje: Mensaje) -> str | None:
    """None = sin aviso (le llegó). «cerrado» = la persona no puede recibir. Lo demás → AvisoFacebook (parar)."""
    if not mensaje.aviso:
        return None
    clase = clasificar_aviso(mensaje.aviso)
    if clase == "cerrado":
        log.info("Mensaje a %s no entregado: %s", numero, mensaje.aviso)
        return "cerrado"
    if clase == "desconocido" and not any(n in mensaje.aviso.casefold() for n in NO_ENVIADO):
        log.warning("Aviso desconocido bajo el mensaje a %s: %s", numero, mensaje.aviso)
    captura = None
    try:
        captura = str(ctx.nav.captura(f"aviso-chat-{clase}")[0])
    except Exception as e:  # noqa: BLE001
        log.warning("No se pudo guardar la captura del aviso: %s", e)
    raise AvisoFacebook(clase, f"Aviso de Facebook bajo el mensaje a {numero}: «{mensaje.aviso}»", captura)


def _escribir(ctx: Contexto, editor, texto: str) -> None:
    ctx.pagina.wait_for_timeout(ASENTAR_ANTES_DE_ESCRIBIR_MS)
    quedo = ""
    for intento in range(INTENTOS_ESCRIBIR):
        if normalizar(editor.inner_text()):
            vaciar(ctx, editor)  # borrador de otra vez (o el intento anterior): fuera
        teclear(ctx, editor, texto)
        ctx.revisar()
        if escrito_bien(editor, texto):
            return
        quedo = normalizar(editor.inner_text())
        log.warning("Intento %s: el texto del chat no coincide", intento + 1)
        vaciar(ctx, editor)
        ctx.pagina.wait_for_timeout(ASENTAR_ANTES_DE_ESCRIBIR_MS)
    raise ctx.error(f"El texto escrito en el chat no coincide con el que había que escribir (quedaron {len(quedo)} "
                    f"caracteres de {len(normalizar(texto))})")


def _buscar_nuevo(ctx: Contexto, prefijo: str, antes: int, ms: int) -> tuple[list[Mensaje], int | None]:
    """Espera a que haya MÁS mensajes nuestros con ese principio que `antes`. Devuelve (mensajes, índice del último)."""
    fin = time.monotonic() + ms / 1000
    while True:
        mensajes = leer_mensajes(ctx)
        indices = _con_prefijo(mensajes, prefijo)
        if len(indices) > antes:
            return mensajes, indices[-1]
        if time.monotonic() >= fin:
            return mensajes, None
        ctx.pagina.wait_for_timeout(PASO_MS)


def enviar(ctx: Contexto, numero: str, texto: str, marca: str = "", alias: str = "") -> Envio:
    """Pasos 2–10 de §3.3. Las excepciones antes de `pulsar_intro` significan «no se pulsó Intro»; las de después,
    «pudo salir» (lo sabe el agente por el diario, no por la excepción)."""
    if not normalizar(texto):
        raise ErrorPantalla("Texto vacío: no se envía nada")
    if abrir(ctx, numero, aceptar=True, alias=alias) == "cerrado":
        return Envio("cerrado")
    _esperar_mensajes(ctx, ESPERA_LISTA_MS)
    mensajes = leer_mensajes(ctx)
    if marca:
        con_marca = _con_marca(mensajes, marca)
        ya = [i for i in con_marca if not mensajes[i].aviso]
        if ya:
            log.info("Ya hay un mensaje nuestro con la marca de esta publicación para %s: no se escribe", numero)
            return Envio("ya_estaba", firmas(numero, mensajes)[ya[-1]])
        if con_marca and not _no_salio(mensajes[con_marca[-1]].aviso):
            # CONTRATOS §29 (auditoría H4): ya se le escribió por esta publicación y salió un aviso debajo que no es
            # «no se envió». Nunca se escribe otro: «cerrado» vuelve como cerrado (sin teclear) y cualquier otro
            # aviso para el perfil. Con «No se pudo enviar» no le llegó: se escribe otra vez (como hasta ahora).
            log.info("Ya hay un mensaje nuestro con la marca de esta publicación para %s, con aviso: no se escribe",
                     numero)
            if _por_aviso(ctx, numero, mensajes[con_marca[-1]]) == "cerrado":
                return Envio("cerrado")
    prefijo = normalizar(texto)[:PREFIJO_VERIFICAR]
    antes = len(_con_prefijo(mensajes, prefijo))
    editor = ctx.loc(sel("chat_editor")).first
    _escribir(ctx, editor, texto)

    pulsar_intro(ctx)  # ← desde aquí, el mensaje pudo salir

    if "/messages/new" in urlparse(ctx.pagina.url).path:
        # §34: tras «New message», Facebook pasa solo al chat cifrado nuevo. Se espera a él: es el chat de verdad
        # (el viejo de /messages/t/<n> ya no lleva aquí) y es el que se vuelve a abrir para confirmar.
        try:
            ctx.pagina.wait_for_url(lambda u: "/messages/e2ee/t/" in u, timeout=ctx.verificar_ms)
        except AvisoFacebook:
            raise
        except Exception:  # noqa: BLE001 — si no pasa, lo dirá la confirmación de después
            ctx.revisar()
    mensajes, i = _buscar_nuevo(ctx, prefijo, antes, ctx.verificar_ms)
    ctx.revisar()
    if i is None:
        log.warning("Enviado a %s sin confirmación visible", numero)
        return Envio("no_confirmado", detalle="el mensaje no apareció en el chat tras pulsar Intro")
    if _por_aviso(ctx, numero, mensajes[i]) == "cerrado":
        return Envio("cerrado")
    return _guardado(ctx, numero, prefijo, antes, alias, donde=ctx.pagina.url)


def _guardado(ctx: Contexto, numero: str, prefijo: str, antes: int, alias: str = "", donde: str = "") -> Envio:
    """§3.3 paso 9: un momento para que Facebook lo guarde, se abre el chat DESDE CERO y se busca otra vez.
    Si se escribió en un chat cifrado (`donde`), se vuelve a abrir ESE chat: /messages/t/<n> puede seguir abriendo
    el chat viejo, y su «Continue» ya no lleva al cifrado (Jose Carrillo, 14 dic)."""
    ctx.pagina.wait_for_timeout(ctx.asentar_ms)
    ctx.revisar()
    if not _reabrir_cifrado(ctx, donde, numero, alias):
        abrir(ctx, numero, alias=alias)  # §34: primero su chat cifrado recordado, si lo hay  # recarga de verdad: lo que salga ahora viene de Facebook, no de la pantalla
    mensajes, i = _buscar_nuevo(ctx, prefijo, antes, ctx.verificar_ms)
    if i is None:
        log.warning("El mensaje a %s salió en pantalla pero no está al volver a abrir el chat", numero)
        return Envio("no_confirmado", detalle="el mensaje no estaba al volver a abrir el chat")
    if _por_aviso(ctx, numero, mensajes[i]) == "cerrado":
        return Envio("cerrado")
    return Envio("enviado", firmas(numero, mensajes)[i])


def _reabrir_cifrado(ctx: Contexto, donde: str, numero: str, alias: str = "") -> bool:
    """Vuelve a abrir desde cero el chat cifrado `donde` (/messages/e2ee/t/<hilo>) y confirma que es de esa persona
    (por la cabecera, como en `abrir`). False si `donde` no es un chat cifrado; ChatSinConfirmar si no es el suyo."""
    ruta = urlparse(donde or "").path
    if not (es_de_facebook(donde) and "/e2ee/" in ruta and RE_RUTA_CHAT.search(ruta)):
        return False
    ctx.ir(donde)
    if not _cargado(ctx):
        ctx.revisar()
        raise ctx.error(f"No se abrió otra vez el chat cifrado con {numero}")
    if not (_ruta_es_de(ctx, numero) and _cabecera_es_de(ctx, numero, alias)):
        ctx.pagina.wait_for_timeout(1_500)
        ctx.revisar()
        if not (_ruta_es_de(ctx, numero) and _cabecera_es_de(ctx, numero, alias)):
            raise ctx.error(f"No se pudo confirmar que el chat cifrado es el de {numero}", ChatSinConfirmar)
    _CIFRADOS[numero] = donde
    return True


def ya_enviado(ctx: Contexto, numero: str, marca: str, alias: str = "") -> bool | None:
    """`dm_ya_enviado` (§3.3): ¿hay en su chat un mensaje nuestro con la marca de esa publicación y sin aviso?
    True / False; None = no se puede saber (sin marca, chat que no abre o que no es el suyo). Nunca escribe."""
    if not marca:
        return None
    try:
        abrir(ctx, numero, alias=alias)
    except AvisoFacebook:
        raise
    except Exception as e:  # noqa: BLE001
        log.warning("No se pudo abrir el chat con %s para comprobar: %s", numero, e)
        return None
    fin = time.monotonic() + ctx.verificar_ms / 1000
    while True:
        mensajes = leer_mensajes(ctx)
        con_marca = _con_marca(mensajes, marca)
        if any(not mensajes[i].aviso for i in con_marca):
            return True
        if time.monotonic() >= fin:
            return False
        ctx.pagina.wait_for_timeout(PASO_MS)
