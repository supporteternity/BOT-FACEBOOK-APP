"""TODOS los selectores, URLs, claves de JSON y textos de pantalla de Facebook del agente (patrón del bot de TikTok).

Nada de esto se escribe en otro archivo: si Facebook cambia su web, se toca solo aquí.

Cada selector lleva su estado:
- CONFIRMADO: visto en la web real (fase 0, DISENO-PERFIL.md §7.3).
- POR_CALIBRAR: la mejor suposición hasta la fase 0. Hoy lo son TODOS: aún no se ha visto Facebook real con la
  cuenta del cliente. Se calibran con `scripts/probar_selectores_perfil.py` y se cambia aquí su estado.

Orden de preferencia (Facebook no tiene `data-e2e`): `role` + `aria-label` → texto visible → `data-*` estables.
Nunca clases CSS (Facebook las genera y cambian en cada versión).
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Literal
from urllib.parse import urlencode, urlparse

Estado = Literal["confirmado", "por_calibrar"]
CONFIRMADO: Estado = "confirmado"
POR_CALIBRAR: Estado = "por_calibrar"


@dataclass(frozen=True)
class Selector:
    nombre: str
    css: str  # selector de Playwright (`{x}` se rellena con .con(x=...))
    pantalla: str
    estado: Estado
    nota: str = ""

    def con(self, **valores: str) -> str:
        return self.css.format(**valores)


# --------------------------------------------------------------------------------------------- URLs

DOMINIO = "www.facebook.com"
URL_BASE = f"https://{DOMINIO}"
URL_INICIO_SESION = f"{URL_BASE}/login"
URL_MENSAJES = f"{URL_BASE}/messages/t/"  # lista de chats (sin chat abierto)
URL_SOLICITUDES = f"{URL_BASE}/messages/requests/"  # POR_CALIBRAR: «Solicitudes de mensajes»
URL_NOTIFICACIONES = f"{URL_BASE}/notifications"
URL_EN_BLANCO = "about:blank"
COOKIE_CUENTA = "c_user"  # número de la cuenta con la sesión iniciada
# Experiencia nueva de Páginas (2 dic): al cambiar a la Página, Facebook guarda su número en `i_user` y todo lo que se
# hace (comentar, Messenger) sale como la Página. El bot trabaja como esa identidad.
COOKIE_IDENTIDAD = "i_user"


def url_chat(numero: str) -> str:
    """Chat con una persona por su número (Facebook puede llevar a /messages/e2ee/t/<número>)."""
    return f"{URL_BASE}/messages/t/{numero}"


def url_perfil(numero_o_alias: str) -> str:
    v = numero_o_alias.strip().lstrip("@")
    return f"{URL_BASE}/profile.php?{urlencode({'id': v})}" if v.isdigit() else f"{URL_BASE}/{v}"


def url_reels(numero: str) -> str:
    return f"{URL_BASE}/profile.php?{urlencode({'id': numero, 'sk': 'reels_tab'})}"


def url_publicacion(post_id: str) -> str:
    return f"{URL_BASE}/{post_id}"


def es_de_facebook(url: str) -> bool:
    """Solo se abren direcciones https de www.facebook.com (lo que manda el VPS se trata como dato no fiable)."""
    try:
        u = urlparse(url)
    except ValueError:
        return False
    return u.scheme == "https" and u.hostname == DOMINIO


def url_comentario(url_post: str, comentario_id: str) -> str:
    """Enlace al comentario: el de la publicación con `comment_id=<id>` (§3.4 paso 2)."""
    sep = "&" if "?" in url_post else "?"
    return f"{url_post}{sep}{urlencode({'comment_id': comentario_id})}"


# Rutas de chat: /messages/t/<n> o /messages/e2ee/t/<n>.
RE_RUTA_CHAT = re.compile(r"/messages/(?:e2ee/)?t/(\d+)/?$")
# Un enlace al PERFIL de una persona por su número (profile.php?id=<n>, facebook.com/<n> o, CONTRATOS §41,
# facebook.com/people/<nombre>/<n>). Un enlace a un chat (/messages/t/<n>) no cuenta: así un grupo nunca pasa por el
# chat de una persona.
RE_ENLACE_NUMERO = (r"(?:profile\.php\?(?:[^#]*&)?id={numero}(?:[&#]|$)|facebook\.com/{numero}/?(?:[?#]|$)"
                    r"|facebook\.com/people/[^/?#]+/{numero}/?(?:[?#]|$))")
# Lo mismo con un alias (facebook.com/<alias>), para perfiles con nombre de usuario propio.
RE_ENLACE_ALIAS = r"facebook\.com/{alias}/?(?:[?#]|$)"
# Ids de publicaciones en enlaces (biografía, notificaciones): /posts/<id>, /reel/<id>, /videos/<id>, story_fbid=<id>.
RE_ENLACE_POST = re.compile(r"/(?:posts|reel|videos|permalink)/(\d+)|[?&]story_fbid=(\d+)|[?&]fbid=(\d+)")
RE_COMMENT_ID = re.compile(r"[?&]comment_id=(\d+)")
RE_REPLY_ID = re.compile(r"[?&]reply_comment_id=(\d+)")
# Número de una persona en el HTML de su perfil (POR_CALIBRAR con la fase 0).
RE_USER_ID_PERFIL = re.compile(r'"userID"\s*:\s*"(\d+)"')
# Dueño del reel en los datos de la página: el PRIMER «owner» es el del reel que se ve; luego viene el del siguiente
# reel ya cargado (calibración 11 dic: {"owner":{"__typename":"User","id":"…"}).
RE_DUENO_REEL = re.compile(r'"owner"\s*:\s*\{\s*"__typename"\s*:\s*"(?:User|Page)"\s*,(?:\s*"__isActor"\s*:\s*"\w+"\s*,)?'
                           r'\s*"id"\s*:\s*"(\d+)"')

# --------------------------------------------------------------------------------------------- API de la página

RUTA_GRAPHQL = "/api/graphql/"
# Nombres de operación de /api/graphql/ (campo `fb_api_req_friendly_name`). POR_CALIBRAR (fase 0, §7.3 punto 4).
OPERACIONES_COMENTARIOS = ("CommentsListComponentsPaginationQuery", "CommentListQuery", "ComentariosLista")
OPERACIONES_CREAR_COMENTARIO = ("useCometUFICreateCommentMutation", "CrearComentario")

# --------------------------------------------------------------------------------------------- selectores

_S: dict[str, Selector] = {}


def _def(nombre: str, css: str, pantalla: str, estado: Estado = POR_CALIBRAR, nota: str = "") -> None:
    _S[nombre] = Selector(nombre, css, pantalla, estado, nota)


# Chat (Messenger web, §3.3). Calibración del 11 dic con chats reales del cliente (Messenger en inglés):
# - No hay role=banner en el chat (el banner es la barra de Facebook): la cabecera va dentro de main y enlaza al perfil
#   con «/<número>/» (role=link). En main también hay enlaces dentro de los mensajes: esos no cuentan.
# - Los mensajes van en role=log («Messages in conversation with …»), cada uno con aria-roledescription=message,
#   aria-label «At <hora>, You: <texto>» (o el nombre de la persona) y data-message-id «<número de la persona>@msgr.…».
# - El texto está en div[dir=auto] (hay un span[dir=auto] oculto «Enter, Message sent…» que no es el texto).
_def("chat_principal", '[role="main"]', "chat", CONFIRMADO)
_def("chat_cargado", '[role="main"] [role="log"], [role="main"] [role="textbox"][contenteditable="true"]', "chat",
     CONFIRMADO, nota="el chat ya cargó (un grupo no tiene enlace en la cabecera, pero sí esto)")
# Capturas del 13 dic (23:01): mientras el chat carga, la lista de mensajes solo tiene «Loading...» con esta marca y la
# cabecera aún no enlaza al perfil. No sale en los chats ya cargados (CONTRATOS §25).
_def("chat_cargando", '[role="main"] [role="log"] [data-visualcompletion="loading-state"]', "chat", CONFIRMADO)
_def("chat_cabecera_enlace",'[role="main"] a[href]', "chat", CONFIRMADO,
     nota="se descartan los que están dentro de role=log (enlaces dentro de los mensajes)")
_def("chat_lista_mensajes", '[role="main"] [role="log"]', "chat", CONFIRMADO)
_def("chat_mensaje", '[role="main"] [role="log"] [aria-roledescription="message"]', "chat", CONFIRMADO)
_def("chat_mensaje_texto", 'div[dir="auto"]', "chat", CONFIRMADO, nota="dentro de un mensaje; puede haber varios")
_def("chat_marca_propio", "h5, h6", "chat", nota="plan B: texto oculto «Enviaste» / «You sent»")
_def("chat_aviso_mensaje", '[role="note"]', "chat", nota="aviso rojo bajo un mensaje («No se envió»…)")
_def("chat_editor", '[role="main"] [role="textbox"][contenteditable="true"]', "chat", CONFIRMADO)
# Captura del 12 dic: /messages/t/<número> puede abrir el chat VIEJO (de antes del cifrado), sin cuadro de escribir,
# con «These messages were sent before this chat was secured…» y este botón, que lleva al chat cifrado.
_def("chat_continuar_cifrado", '[role="main"] [role="button"][aria-label="Continue"], '
     '[role="main"] [role="button"][aria-label="Continuar"]', "chat", CONFIRMADO,
     nota="«Continue» confirmado en inglés; «Continuar» sin ver")
# Capturas del 13 dic: sin chat cifrado aún, «Continue» lleva a /messages/new/ («New message to <nombre>»). En «To:»,
# una lista con el nombre de la persona (sin enlace a su perfil).
_def("chat_nuevo_destinatario", '[role="main"] [aria-label="Selected values"] [role="listitem"], '
     '[role="main"] [aria-label="Valores seleccionados"] [role="listitem"]', "chat", CONFIRMADO,
     nota="«Selected values» confirmado en inglés; «Valores seleccionados» sin ver")
# CONTRATOS §41 (plan B): si «Continue» no lleva a ninguna parte, se abre el perfil de la persona y se pulsa su botón
# «Message» / «Enviar mensaje». POR_CALIBRAR: en el Facebook real puede abrir una ventanita de chat sin cambiar de
# dirección; entonces el plan B no sirve y el chat se da por no confirmado, como antes.
_def("perfil_mensaje", '[role="main"] [role="button"][aria-label="Message"], [role="main"] [role="button"]'
     '[aria-label="Enviar mensaje"], [role="main"] [role="button"][aria-label="Mensaje"]', "biografia",
     nota="sale en el perfil de OTRA persona (en la biografía propia, no): calibrar con el perfil de alguien")
_def("chat_aceptar_solicitud", '[role="main"] [role="button"]', "chat", nota=f"solo con texto exacto {r'Aceptar|Accept'}")

# Bandeja (§3.5)
_def("bandeja_lista", '[role="navigation"] [role="grid"]', "bandeja")
_def("bandeja_chat", '[role="navigation"] [role="grid"] [role="row"] a[href*="/messages/"]', "bandeja")

# Comentarios (§3.1 y §3.4)
_def("comentario", '[role="article"]', "comentarios")
_def("comentario_filtro", '[role="button"]', "comentarios", nota="el que dice «Más relevantes» / «Most relevant»")
_def("menu_opcion", '[role="menuitem"]', "comentarios")
_def("comentario_ver_mas", '[role="button"]', "comentarios", nota="«Ver más comentarios» / «View more comments»")
_def("comentario_responder", '[role="button"]', "comentarios", nota="«Responder» / «Reply» dentro del comentario")
_def("comentario_ver_respuestas", '[role="button"]', "comentarios", nota="«Ver 1 respuesta» / «View all 3 replies»")
_def("comentario_editor", '[role="textbox"][contenteditable="true"]', "comentarios")
_def("reel_comentar", '[role="button"][aria-label^="Comment"], [role="button"][aria-label^="Comentar"]', "reel",
     CONFIRMADO, nota="real (calibración 11 dic): «Comment, 13 comments». Hay otro del siguiente reel fuera de la "
                      "vista: se pulsa el que está en pantalla. Pulsarlo no publica nada")

# Biografía y notificaciones
_def("publicacion_enlace", 'a[href*="/posts/"], a[href*="/reel/"], a[href*="/videos/"], a[href*="story_fbid="]',
     "biografia")
_def("notificacion", 'a[href*="notif_id="]', "notificaciones", CONFIRMADO,
     nota="real (calibración 11 dic): la página no tiene role=main; cada aviso enlaza con notif_id")


def sel(nombre: str) -> Selector:
    return _S[nombre]


def todos() -> dict[str, Selector]:
    return dict(_S)


# --------------------------------------------------------------------------------------------- textos (por calibrar)

RE_FILTRO_RELEVANTES = r"^\s*(más relevantes|most relevant|los más relevantes)\s*$"
RE_FILTRO_TODOS = r"^\s*(todos los comentarios|all comments|más recientes|newest)\s*$"
# CONTRATOS §15.6: se pide SIEMPRE «Más recientes» (el más nuevo primero: así se puede parar al llegar a uno conocido).
# «Todos los comentarios» no va por fecha (pone primero los más relevantes): solo es el plan B de §40 cuando el menú
# no trae «Más recientes» (al menos no esconde comentarios), y entonces se lee todo. Solo el principio: en el menú,
# cada opción lleva debajo una explicación («Mostrar todos los comentarios, con los más recientes primero»).
RE_FILTRO_RECIENTES = r"^\s*(más recientes|newest|most recent)(\s|$)"
RE_FILTRO_TODOS_COMENTARIOS = r"^\s*(todos los comentarios|all comments)(\s|$)"
# CONTRATOS §40: aria-label / placeholder de una caja que responde a un comentario («Reply to Ana», «Replying to
# Ana», «Responder a Ana», «Respondiendo a Ana»). Por calibrar con el reel real.
RE_CAJA_RESPUESTA = r"^\s*(reply|replying|responder|respondiendo|responde)\b"
RE_VER_MAS = r"^\s*(ver más comentarios|view more comments|ver comentarios anteriores|view previous comments)\s*$"
RE_RESPONDER = r"^\s*(responder|reply)\s*$"
# «Ver/View/See N respuestas», «1 reply», «View all replies»… Nunca «Hide/Ocultar» (pliega las que hay) ni el
# «Reply» solo (abre la caja). CONTRATOS §28 (auditoría H2).
RE_VER_RESPUESTAS = (r"^(?!.*\b(hide|ocultar)\b).*(\d+\s+(respuestas?|repl(y|ies))\b|"
                     r"\b(ver|view|see)\s+(all\s+|todas\s+las\s+|las\s+|more\s+|previous\s+|más\s+)?(respuestas|replies)\b)")
RE_BOTON_ACEPTAR = r"^\s*(aceptar|accept)\s*$"  # nunca «Bloquear» / «Eliminar»
MARCAS_PROPIO = ("enviaste", "you sent", "tú enviaste")
# aria-label de un mensaje: «At <hora>, <quién>: <texto>». Propio si <quién> es «You» / «Tú». La parte antes de la hora
# no puede llevar «:» (así un «10:30, You:» dentro del texto de otro no cuenta). Calibración del 11 dic.
RE_MENSAJE_QUIEN = r"^[^:]*?\d{1,2}:\d{2}(?:\s?[AaPp]\.?\s?[Mm]\.?)?, ([^:,]+): "
QUIEN_PROPIO = ("you", "tú", "tu")
# data-message-id de un mensaje: «<número de la persona del chat>@msgr.<id>».
RE_ID_MENSAJE = r"^(\d{1,30})@"

# Comentario o publicación que ya no está (§3.4).
NO_DISPONIBLE = (
    "este contenido no está disponible", "this content isn't available", "este comentario se eliminó",
    "comentario eliminado", "this comment has been deleted", "los comentarios están desactivados",
    "comments are turned off", "se desactivaron los comentarios",
)

# Chat en el que no se puede escribir (§3.3 paso 5) → `cerrado`.
CHAT_CERRADO = (
    "no puedes enviar mensajes a esta cuenta", "you can't message this account", "esta persona no está disponible",
    "this person isn't available", "no puedes responder a esta conversación", "you can't reply to this conversation",
    "no está disponible en messenger", "isn't available on messenger",
)

# Avisos bajo NUESTRO mensaje (§3.3, como AVISOS_CHAT de TikTok). Clase → frases (minúsculas).
AVISOS_CHAT: dict[str, tuple[str, ...]] = {
    # CONTRATOS §29 (auditoría H4): frases de «esta persona no puede recibir», no un «isn't available» suelto
    # («Link preview isn't available» es una nota cualquiera: un aviso que no se conoce para el perfil, D67).
    "cerrado": ("no puede recibir", "can't receive", "cannot receive",
                "no está disponible en messenger", "isn't available on messenger", "is unavailable on messenger",
                "no acepta mensajes", "not accepting messages"),
    "demasiado_rapido": ("vas demasiado rápido", "estás yendo demasiado rápido", "going too fast",
                         "limitamos la frecuencia", "we limit how often"),
    "restringido": ("no puedes enviar mensajes durante", "you can't send messages for", "bloqueado temporalmente",
                    "temporarily blocked", "se ha bloqueado temporalmente"),
    "contenido": ("incluye contenido que otras personas denunciaron", "contains content that others have reported",
                  "enlace bloqueado", "link is blocked", "infringe nuestras normas comunitarias"),
}
# Límite diario de solicitudes de mensaje (Cristian, 18 dic). La frase en inglés sale de la captura del cliente del
# 18 dic («You've reached the message request limit»); las de español NO se han visto aún en el Facebook real.
LIMITE_SOLICITUDES = ("message request limit", "limit to how many requests you can send",
                      "límite de solicitudes de mensajes", "límite de solicitudes de mensaje",
                      "límite de cuántas solicitudes puedes enviar")
# Marcas de «no se envió» genéricas: si solo hay esto, el aviso es desconocido (se para, D67).
NO_ENVIADO = ("no se envió", "no se pudo enviar", "not sent", "failed to send", "couldn't send")

# Avisos del vigía (§4): solo dentro de ZONAS DE AVISO. Español e inglés. Clase → frases (minúsculas).
AVISOS: dict[str, tuple[str, ...]] = {
    "verificacion": ("confirma tu identidad", "verifica que eres tú", "introduce el código", "sube una foto tuya",
                     "confirm your identity", "confirm it's you", "enter the code", "upload a photo of yourself"),
    "suspendida": ("hemos suspendido tu cuenta", "tu cuenta está inhabilitada", "we suspended your account",
                   "your account has been disabled", "your account is disabled"),
    "demasiado_rapido": ("estás yendo demasiado rápido", "vas demasiado rápido", "estás comentando demasiado rápido",
                         "limitamos la frecuencia", "you're going too fast", "you’re going too fast",
                         "we limit how often", "commenting too fast"),
    "restringido": ("se ha bloqueado temporalmente", "bloqueado temporalmente", "no puedes enviar mensajes durante",
                    "you're temporarily blocked", "you’re temporarily blocked", "you can't send messages for",
                    "parece que es spam", "looks like spam", "se marcó como spam", "marked as spam"),
}

RUTAS_VERIFICACION = ("/checkpoint", "two_step_verification", "/recover/", "/two_factor")
RUTAS_SIN_SESION = ("/login", "/login.php")
MARCAS_CAPTCHA = ("captcha", "arkoselabs", "recaptcha", "hcaptcha")

# Ventanas (role=dialog / aria-modal) que NO paran al bot: por el PRINCIPIO de su aria-label (minúsculas), o por el
# final en DIALOGOS_CONOCIDOS_FIN. El bot nunca las cierra ni pulsa nada en ellas (salvo las de CERRABLES).
DIALOGOS_CONOCIDOS = (
    "publicación de", "post de", "comentarios", "comments", "notificaciones", "notifications",
    "menú", "menu", "permitir cookies", "allow the use of cookies",
)
DIALOGOS_CONOCIDOS_FIN = ("'s post", "’s post")
# Por el nombre ENTERO (no el principio): el panel de chats de la portada (cliente, 11 dic) y la tarjeta de una
# persona al pasar el ratón por su nombre en los comentarios (cliente, 12 dic; «Vista previa…» en español sin ver).
# Otro nombre que empiece igual sigue siendo desconocido.
DIALOGOS_CONOCIDOS_EXACTOS = ("messenger", "link preview")
# Plan 2.0 (C2): ventanas que se CIERRAN antes de mirar la página (nunca se escribe nada en ellas, tampoco un PIN):
# (aria-label de la ventana, texto exacto o aria-label del botón que la cierra sin aceptar nada). Cookies: solo las
# esenciales. Textos sin comprobar con el Facebook real salvo «Ahora no» / «Not now».
VENTANAS_A_CERRAR: tuple[tuple[str, str], ...] = (
    (r"\bpin\b|restaurar tus chats|restore your chats|chats? cifrad|end-to-end encrypted",
     r"^(ahora no|not now|cerrar|close|omitir|skip)$"),
    (r"cookies", r"^(rechazar cookies opcionales|decline optional cookies|permitir solo las cookies esenciales|"
                 r"only allow essential cookies)$"),
    (r"privacidad|privacy", r"^(ahora no|not now|cerrar|close)$"),
    (r"^(activar notificaciones|turn on notifications)", r"^(ahora no|not now)$"),
)
CERRABLES: dict[str, str] = {
    # aria-label del diálogo (minúsculas, principio) → texto exacto del botón que lo cierra sin aceptar nada.
    "activar notificaciones": "Ahora no",
    "turn on notifications": "Not now",
}
