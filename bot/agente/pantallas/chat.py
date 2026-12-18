"""Chat de Messenger web (Plan 2.0, §4.3, C1 y C4; antes, DISENO-PERFIL.md §3.3).

Un solo camino para el DM:
1. Chat conocido (el que manda el VPS o uno donde ya se le escribió, guardado en `chats_cifrados.json`) → directo.
   Si no, su perfil → «Message» (lleva a Messenger o abre la ventanita de abajo).
2. Se cierran las ventanas que tapen (el PIN de Messenger nunca se escribe).
3. Sin cuadro de escribir y con «No puedes enviar mensajes…» → `cerrado`.
4. Se escribe por trozos y se comprueba el texto; si no coincide, se borra y no se pulsa Intro.
5. `pulsar_intro`: antes mira el plazo y apunta «pulsado» en el diario. Es el único Intro que publica.
6. ~2,5 s, vigía y `enviado`. Sin recargar el chat: lo que impide un DM doble es el diario del agente (I1). Si
   debajo de nuestro mensaje ya se ve un aviso de Facebook, se hace caso.
La bandeja (`abrir_hilo`) sigue confirmando de quién es cada chat por su cabecera. En el DM, si la cabecera dice
claramente que el chat es de OTRA persona, no se escribe (ChatSinConfirmar); si no se puede saber, se sigue (C1).
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import time
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlparse

from bot.agente.pantallas import AvisoFacebook, ChatSinConfirmar, ErrorPantalla
from bot.agente.pantallas.comun import (
    Contexto,
    cerrar_ventanas,
    escrito_bien,
    ir_y_cerrar,
    normalizar,
    pulsar_intro,
    teclear,
    vaciar,
)
from bot.agente.selectores import (
    AVISOS_CHAT,
    CHAT_CERRADO,
    LIMITE_SOLICITUDES,
    MARCAS_PROPIO,
    NO_ENVIADO,
    RE_BOTON_ACEPTAR,
    QUIEN_PROPIO,
    RE_ID_MENSAJE,
    RE_MENSAJE_QUIEN,
    RE_RUTA_CHAT,
    URL_BASE,
    es_de_facebook,
    sel,
    url_chat,
    url_perfil,
)

log = logging.getLogger("bot.agente.pantallas.chat")

PREFIJO_VERIFICAR = 30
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
    """enviado | cerrado | no_confirmado (se pulsó Intro pero no se pudo confirmar → incierto).
    Plan 2.0 (C1): `chat_url` = el chat donde se escribió (/messages/…), para ir directo la vez siguiente."""

    estado: str
    firma: str | None = None
    detalle: str = ""
    chat_url: str | None = None


# ---------------------------------------------------------------- Plan 2.0 (C4): escribir por trozos

TECLEADOS_AL_EMPEZAR = (6, 14)  # los primeros caracteres, tecleados uno a uno
TROZO_PEGADO = (36, 88)  # el resto, pegado en trozos de este tamaño
PAUSA_ENTRE_TROZOS_MS = (80, 250)
ESPERA_TRAS_ENVIAR_MS = 2_500  # C1: tras Intro, ~2,5 s, vigía y se da por enviado (sin recargar el chat)


@dataclass(frozen=True)
class Trozo:
    texto: str
    tecleado: bool


def trozos_de(texto: str, rng) -> list[Trozo]:
    """Los primeros 6-14 caracteres tecleados y el resto pegado en trozos de 36-88. Un trozo con salto de línea se
    teclea (Mayús+Intro): pegado, podría enviar el mensaje a medias. Pura: une los trozos y sale el texto."""
    if not texto:
        return []
    primero = rng.randint(*TECLEADOS_AL_EMPEZAR)
    trozos = [Trozo(texto[:primero], True)]
    i = primero
    while i < len(texto):
        n = rng.randint(*TROZO_PEGADO)
        parte = texto[i:i + n]
        trozos.append(Trozo(parte, "\n" in parte))
        i += n
    return trozos


def teclear_por_trozos(ctx: Contexto, editor, texto: str, rng=None) -> None:
    """Escribe `texto` en el cuadro: lo tecleado, a ritmo humano; lo pegado, de golpe. Nunca pulsa Intro sin Mayús."""
    rng = rng or ctx.rng
    editor.click()
    for trozo in trozos_de(texto.replace("\r\n", "\n").replace("\r", "\n"), rng):
        if trozo.tecleado:
            teclear(ctx, editor, trozo.texto, clic=False)
        else:
            ctx.pagina.keyboard.insert_text(trozo.texto)
        ctx.pagina.wait_for_timeout(rng.uniform(*PAUSA_ENTRE_TROZOS_MS))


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


def _texto_principal(ctx: Contexto) -> str:
    try:
        return normalizar(ctx.loc(sel("chat_principal")).first.inner_text(timeout=1_000)).casefold()
    except Exception:  # noqa: BLE001
        return ""


def _limite_solicitudes(ctx: Contexto, texto_principal: str) -> bool:
    """¿Facebook enseña el aviso de límite de solicitudes de mensaje? En la captura del 18 dic sale en la ventanita
    (`[role="dialog"]`, fuera de `[role="main"]`), así que se mira en las dos."""
    textos = [texto_principal]
    try:
        ventanitas = ctx.pagina.locator('[role="dialog"]')
        if ventanitas.count():
            textos.append(normalizar(ventanitas.last.inner_text(timeout=1_000)).casefold())
    except Exception:  # noqa: BLE001
        pass
    return any(f in t.replace("’", "'") for t in textos for f in LIMITE_SOLICITUDES)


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


# Número → su chat conocido (/messages/t/… o /messages/e2ee/t/…), guardado en disco (`ARCHIVO_CHATS`, junto a
# bandeja.json) para que sobreviva a un reinicio. El archivo guarda también alias viejos ("alias"); ya no se usan.
ARCHIVO_CHATS = "chats_cifrados.json"
MAX_RECUERDOS = 5_000  # por si acaso: se olvidan los más viejos
RE_ALIAS_VALIDO = re.compile(r"[A-Za-z0-9.\-_]{1,100}")
_CIFRADOS: dict[str, str] = {}
_ALIAS: dict[str, list] = {}
_LEIDO = False


def _archivo_chats() -> Path:
    from bot.agente import carpeta_datos

    return carpeta_datos(crear=True) / ARCHIVO_CHATS


def _leer_recuerdos() -> None:
    """Lee el archivo una vez por proceso (al primer uso). Lo que no tenga buena forma se ignora."""
    global _LEIDO
    if _LEIDO:
        return
    _LEIDO = True
    try:
        datos = json.loads(_archivo_chats().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return
    if not isinstance(datos, dict):
        return
    cifrados = datos.get("cifrados") if isinstance(datos.get("cifrados"), dict) else {}
    for n, url in cifrados.items():
        if isinstance(n, str) and n.isdigit() and isinstance(url, str) and _es_chat_conocido(url):
            _CIFRADOS.setdefault(n, url)
    alias = datos.get("alias") if isinstance(datos.get("alias"), dict) else {}
    for n, v in alias.items():
        if (isinstance(n, str) and n.isdigit() and isinstance(v, list) and len(v) == 2 and isinstance(v[0], str)
                and (v[0] == "" or RE_ALIAS_VALIDO.fullmatch(v[0])) and isinstance(v[1], (int, float))):
            _ALIAS.setdefault(n, [v[0], float(v[1])])


def _guardar_recuerdos() -> None:
    for d in (_CIFRADOS, _ALIAS):
        while len(d) > MAX_RECUERDOS:
            d.pop(next(iter(d)))
    try:
        archivo = _archivo_chats()
        tmp = archivo.with_suffix(".tmp")
        tmp.write_text(json.dumps({"cifrados": _CIFRADOS, "alias": _ALIAS}), encoding="utf-8")
        os.replace(tmp, archivo)
    except OSError as e:  # sin guardar, el agente sigue (solo lo olvidará al reiniciar)
        log.warning("No se pudieron guardar los chats cifrados conocidos: %s", e)


def _es_chat_conocido(url: str) -> bool:
    """Plan 2.0 (C1): un chat donde ya se le escribió, cifrado (/messages/e2ee/t/<n>) o no (/messages/t/<n>)."""
    return bool(es_de_facebook(url) and RE_RUTA_CHAT.search(urlparse(url or "").path))


def _es_chat_cifrado(url: str) -> bool:
    ruta = urlparse(url or "").path
    return bool(es_de_facebook(url) and "/e2ee/" in ruta and RE_RUTA_CHAT.search(ruta))


def recordar_de_bandeja(numero: str, url: str) -> None:
    """§43: chat cifrado de la bandeja ya confirmado como de esa persona (`persona_del_chat`). Así el DM lo abre
    directo (Plan 2.0, C1: chat conocido)."""
    if numero and numero.isdigit() and _es_chat_cifrado(url):
        _leer_recuerdos()
        if _CIFRADOS.get(numero) != url:
            _CIFRADOS[numero] = url
            _guardar_recuerdos()


def _primero_visible(loc):
    """El primer elemento visible del localizador, o None."""
    try:
        cuantos = loc.count()
    except Exception:  # noqa: BLE001
        return None
    for i in range(cuantos):
        try:
            if loc.nth(i).is_visible():
                return loc.nth(i)
        except Exception:  # noqa: BLE001 — se soltó del DOM: se mira el siguiente
            continue
    return None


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


_EDITOR_VENTANITA = '[role="dialog"] [role="textbox"][contenteditable="true"]'


def _url_de_chat(chat_url: str) -> str:
    """El chat conocido como dirección de www.facebook.com/messages/… (lo que manda el VPS no es fiable)."""
    url = chat_url if chat_url.startswith("https://") else URL_BASE + "/" + chat_url.lstrip("/")
    if not es_de_facebook(url) or not urlparse(url).path.startswith("/messages/"):
        raise ErrorPantalla(f"Chat no válido: {chat_url!r}")
    return url


def _editor_dm(ctx: Contexto, numero: str):
    """El cuadro de escribir: el de la página de Messenger o el de la ventanita de abajo. None si el chat está
    cerrado (no se le puede escribir). Acepta una solicitud de mensajes solo con el botón de texto EXACTO «Aceptar»."""
    fin = time.monotonic() + ctx.carga_ms / 1000
    aceptada = False
    # Fuera de Messenger (la ventanita abierta sobre su perfil, que no cambia de dirección) solo vale la caja de la
    # ventanita: la de la página puede ser «Escribe un comentario…» y el DM saldría como comentario público.
    en_messenger = urlparse(ctx.pagina.url).path.startswith("/messages/")
    cajas = (sel("chat_editor").css, _EDITOR_VENTANITA) if en_messenger else (_EDITOR_VENTANITA,)
    while True:
        for css in cajas:
            editor = ctx.pagina.locator(css)
            if editor.count() and editor.last.is_visible():
                ctx.revisar()
                return editor.last
        texto = _texto_principal(ctx)
        if any(f in texto for f in CHAT_CERRADO):
            ctx.revisar()
            return None
        if _limite_solicitudes(ctx, texto):
            # 18 dic: Facebook no deja más solicitudes de mensaje hoy. Antes no se reconocía y se esperaba hasta el
            # tiempo límite, DM tras DM. No se escribió nada: el VPS frena solo los DM 24 h.
            raise AvisoFacebook("limite_solicitudes", f"límite de solicitudes de mensaje al escribir a {numero}")
        boton = _boton_aceptar(ctx)
        if not aceptada and boton.count() and boton.first.is_visible():
            boton.first.click()
            aceptada = True
            log.info("Solicitud de mensajes de %s aceptada para poder contestarle", numero)
        if time.monotonic() >= fin:
            ctx.revisar()
            raise ctx.error(f"No aparece el cuadro para escribir a {numero}")
        ctx.pagina.wait_for_timeout(PASO_MS)


def _por_message(ctx: Contexto, numero: str, alias: str) -> None:
    """Sin chat conocido: su perfil → «Message» (lleva a Messenger o abre la ventanita, §4.3.5). Nunca escribe."""
    ir_y_cerrar(ctx, url_perfil(numero or alias))
    boton = ctx.loc(sel("perfil_mensaje"))
    if not ctx.aparece(boton, ctx.elemento_ms):
        raise ctx.error(f"No aparece «Message» en el perfil de {numero or alias}")
    visible = _primero_visible(boton)
    if visible is None:
        raise ctx.error(f"El botón «Message» del perfil de {numero or alias} no se ve")
    visible.click(timeout=3_000)
    ctx.pagina.wait_for_timeout(ctx.asentar_ms)
    cerrar_ventanas(ctx)
    ctx.revisar()


def enviar(ctx: Contexto, numero: str, texto: str, marca: str = "", alias: str = "",
           chat_url: str | None = None) -> Envio:
    """Plan 2.0 (§4.3, C1, C4): chat conocido (`chat_url` o el recordado) → directo; si no, su perfil → «Message».
    Se cierran las ventanas (PIN: nunca se escribe), se escribe por trozos, Intro, ~2,5 s, vigía y `enviado`. Sin
    recargar el chat: lo que impide un DM doble es el diario del agente. Antes de `pulsar_intro`, una excepción
    quiere decir «no se pulsó Intro». `marca` ya no se busca en el chat (el VPS la sigue mandando)."""
    if not normalizar(texto):
        raise ErrorPantalla("Texto vacío: no se envía nada")
    _leer_recuerdos()
    conocido = chat_url or _CIFRADOS.get(numero)
    if conocido:
        ir_y_cerrar(ctx, _url_de_chat(conocido))
    else:
        _por_message(ctx, numero, alias)
    editor = _editor_dm(ctx, numero or alias)
    if editor is None:
        return Envio("cerrado")
    ctx.pagina.wait_for_timeout(ASENTAR_ANTES_DE_ESCRIBIR_MS)
    try:
        persona = persona_del_chat(ctx) if numero else None
    except AvisoFacebook:
        raise
    except Exception:  # noqa: BLE001 — sin cabecera legible (p. ej. la ventanita): no se sabe, como antes de C1
        persona = None
    if persona and persona != numero:
        # El chat abierto es claramente de OTRA persona: no se escribe nada y ese chat deja de recordarse.
        if _CIFRADOS.pop(numero, None):
            _guardar_recuerdos()
        raise ctx.error(f"El chat abierto es de {persona}, no de {numero}: no se escribe", ChatSinConfirmar)
    if normalizar(editor.inner_text()):
        vaciar(ctx, editor)  # borrador de otra vez: fuera
    teclear_por_trozos(ctx, editor, texto)
    ctx.revisar()
    if not escrito_bien(editor, texto):
        quedo = len(normalizar(editor.inner_text()))
        vaciar(ctx, editor)
        raise ctx.error(f"El texto escrito no coincide con el que había que escribir (quedaron {quedo} caracteres de "
                        f"{len(normalizar(texto))}): no se pulsa Intro")
    prefijo = normalizar(texto)[:PREFIJO_VERIFICAR]
    try:  # los nuestros con el mismo texto que ya había (un DM de otra publicación): su aviso no es el de este
        antes = len(_con_prefijo(leer_mensajes(ctx), prefijo))
    except Exception:  # noqa: BLE001 — sin la lista, como antes
        antes = 0

    pulsar_intro(ctx)  # ← desde aquí, el mensaje pudo salir

    ctx.pagina.wait_for_timeout(ESPERA_TRAS_ENVIAR_MS)
    ctx.revisar()
    # Vigía ligero (C1, C3): sin recargar, si debajo de nuestro mensaje ya sale un aviso de Facebook se hace caso
    # («no se entregó» → cerrado; «vas demasiado rápido» y los demás → AvisoFacebook, el perfil para).
    try:
        mensajes = leer_mensajes(ctx)
    except AvisoFacebook:
        raise
    except Exception as e:  # noqa: BLE001 — p. ej. la ventanita no tiene la lista: vale el vigía de la página
        log.warning("No se pudieron leer los mensajes tras enviar a %s: %s", numero, e)
        mensajes = []
    nuestros = _con_prefijo(mensajes, prefijo)
    nuestros = nuestros if len(nuestros) > antes else []  # el nuevo aún no se ve: no se mira el aviso de uno viejo
    if nuestros and _por_aviso(ctx, numero, mensajes[nuestros[-1]]) == "cerrado":
        return Envio("cerrado")
    actual = urlparse(ctx.pagina.url or "")
    donde = actual.path if actual.path.startswith("/messages/") and "/messages/new" not in actual.path else None
    donde = donde or (urlparse(_url_de_chat(conocido)).path if conocido else None)
    if numero and donde:  # si resultara ser de otra persona, el próximo DM lo ve y lo olvida
        _CIFRADOS[numero] = URL_BASE + donde
        _guardar_recuerdos()
    firma = firmas(numero, mensajes)[nuestros[-1]] if nuestros else None  # la del mensaje visto, si se ve
    return Envio("enviado", firma, detalle="Intro pulsado; sin recargar el chat (Plan 2.0, C1)", chat_url=donde)


