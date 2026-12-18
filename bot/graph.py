"""Cliente síncrono de la Graph API de Meta (CONTRATOS.md §3).

Lógica de referencia: `src/graph.ts` de lakpriya1s/hushreply (AGPL-3.0); el código es propio.

- Base: `https://graph.facebook.com/{version}`. El token va en la cabecera `Authorization: Bearer`, nunca en la URL,
  y nunca sale en `detalle`, en los logs ni en los mensajes de error.
- Los errores se clasifican siempre por código y subcódigo, nunca por el texto (Meta lo traduce). Las propiedades
  son excluyentes y se miran en este orden: no_respondible, destinatario_restringido, token_invalido, limite,
  permisos y temporal. Un error que no encaja en ninguna es «otro» (`clase == "otro"`).
- `ErrorRed`: timeout, fallo de conexión o respuesta cortada. `quiza_enviado` dice si la petición pudo llegar a Meta
  (un timeout de lectura sí; un fallo al conectar no).
"""

from __future__ import annotations

import re
from typing import Self

import httpx

from bot import config

VERSION_POR_DEFECTO = config.GRAPH_VERSION_POR_DEFECTO
BASE = "https://graph.facebook.com"
# Ids de Meta: cifras y «_» («PAGEID_POSTID»). Cualquier otra cosa no se pone en una ruta de la API.
_ID = re.compile(r"^[0-9A-Za-z_\-]{1,100}$")
_VERSION = re.compile(r"^v\d{1,3}\.\d{1,2}$")
# Los campos de la Página que el bot necesita: comentarios (feed) y Messenger (messages). Los mismos en la suscripción
# de la Página (subscribed_apps) y en la de la app (subscriptions).
CAMPOS_WEBHOOK = ("feed", "messages")


class ErrorRed(Exception):
    """Timeout, error de conexión o sin respuesta de Meta."""

    codigo = "red"
    clase = "temporal"

    def __init__(self, mensaje: str, quiza_enviado: bool = True):
        super().__init__(mensaje)
        self.mensaje = mensaje
        self.quiza_enviado = quiza_enviado

    @property
    def detalle(self) -> str:
        return f"red: {self.mensaje}"


class SinSecretos(RuntimeError):
    """Faltan META_PAGE_ID o META_PAGE_TOKEN en el `.env` (o GRAPH_VERSION no es válida)."""


# (code, subcode); `None` en subcode = cualquiera.
_NO_RESPONDIBLE = {(10900, None), (100, 2534025), (100, 2534014)}
_RESTRINGIDO_CODIGOS = {10903, 551}
_RESTRINGIDO_SUBCODIGOS = {1893049}
# Código 10 con estos subcódigos = la persona no acepta mensajes (2018108) o está fuera de la ventana de mensajes
# (2018278): es de esa persona, no de permisos de la Página.
_RESTRINGIDO_PARES = {(10, 2018108), (10, 2018278)}
_TOKEN = {190, 102}
# 613/4/32: demasiadas llamadas; 17: límite de la cuenta; 368: bloqueado temporalmente por conducta (spam);
# 80001–80014: límites de uso por Página/app (Business Use Case rate limits).
_LIMITE = {613, 4, 32, 17, 368, *range(80001, 80015)}
# 200–299: familia de permisos de Meta (200 sin permiso, 230 falta pages_messaging…).
_PERMISOS_CODIGOS = {10904, 3, 10, *range(200, 300)}
_PERMISOS_PARES = {(100, 33)}
_TEMPORAL_CODIGOS = {1, 2}


def _entero(valor) -> int | None:
    if isinstance(valor, bool):
        return None
    if isinstance(valor, int):
        return valor
    if isinstance(valor, str) and valor.strip().lstrip("-").isdigit():
        return int(valor.strip())
    return None


class GraphError(Exception):
    """Error devuelto por la Graph API.

    Atributos: status: int; code: int | None; subcode: int | None; mensaje: str.
    Propiedades de clasificación (excluyentes; ver CONTRATOS.md §3):
    - no_respondible: 10900 | 100/2534025 | 100/2534014
    - destinatario_restringido: 10903 | 551 | subcode 1893049 | 10/2018108 | 10/2018278
    - token_invalido: status 401 | 190 | 102
    - limite: 613 | 4 | 32 | 17 | 368 | 80001–80014
    - permisos: 200–299 | 10904 | 3 | 10 | 100/33 (y no destinatario_restringido)
    - temporal: status >= 500 o code 1/2 (y ninguno de los anteriores)
    - detalle: "status=… code=… subcode=…: mensaje"
    - codigo: "code/subcode" para guardar en codigo_error
    """

    def __init__(self, mensaje: str, status: int, code: int | None = None, subcode: int | None = None):
        super().__init__(mensaje)
        self.mensaje = mensaje
        self.status = status
        self.code = code
        self.subcode = subcode

    @property
    def clase(self) -> str:
        """La única clase que le toca, en el orden del contrato."""
        c, s = self.code, self.subcode
        if (c, None) in _NO_RESPONDIBLE or (c, s) in _NO_RESPONDIBLE:
            return "no_respondible"
        if c in _RESTRINGIDO_CODIGOS or s in _RESTRINGIDO_SUBCODIGOS or (c, s) in _RESTRINGIDO_PARES:
            return "destinatario_restringido"
        if self.status == 401 or c in _TOKEN:
            return "token_invalido"
        if c in _LIMITE:
            return "limite"
        if c in _PERMISOS_CODIGOS or (c, s) in _PERMISOS_PARES:
            return "permisos"
        if self.status >= 500 or c in _TEMPORAL_CODIGOS:
            return "temporal"
        return "otro"

    @property
    def no_respondible(self) -> bool:
        return self.clase == "no_respondible"

    @property
    def destinatario_restringido(self) -> bool:
        return self.clase == "destinatario_restringido"

    @property
    def permisos(self) -> bool:
        return self.clase == "permisos"

    @property
    def limite(self) -> bool:
        return self.clase == "limite"

    @property
    def token_invalido(self) -> bool:
        return self.clase == "token_invalido"

    @property
    def temporal(self) -> bool:
        return self.clase == "temporal"

    @property
    def detalle(self) -> str:
        code = "?" if self.code is None else self.code
        subcode = "-" if self.subcode is None else self.subcode
        return f"status={self.status} code={code} subcode={subcode}: {self.mensaje}"

    @property
    def codigo(self) -> str:
        """«code/subcode» («100/33»); solo «code» si no hay subcódigo; «http<status>» si Meta no dio código."""
        if self.code is None:
            return f"http{self.status}" if self.subcode is None else f"?/{self.subcode}"
        return f"{self.code}/{self.subcode}" if self.subcode is not None else str(self.code)


class Graph:
    def __init__(self, page_id: str, token: str, version: str = VERSION_POR_DEFECTO,
                 transport: httpx.BaseTransport | None = None, timeout: float = 15.0):
        """Cliente para una Página. `transport`: httpx.MockTransport en los tests (Graph falso)."""
        if not page_id or not _ID.match(str(page_id)):
            raise SinSecretos("META_PAGE_ID no es un id de Página válido")
        # Solo ASCII visible: un carácter raro (pegado a mano en el .env) rompía la cabecera Authorization (excepción
        # que no era SinSecretos, o un fallo en cada envío tomado por error de red).
        if not token or not token.isascii() or not token.isprintable() or any(c.isspace() for c in token):
            raise SinSecretos("META_PAGE_TOKEN vacío o no válido")
        if not _VERSION.match(version or ""):
            raise SinSecretos(f"GRAPH_VERSION no válida: {version!r} (ejemplo: v27.0)")
        self.page_id = str(page_id)
        self.version = version
        self._token = token
        self._cliente = httpx.Client(
            base_url=f"{BASE}/{version}", transport=transport,
            timeout=httpx.Timeout(timeout, connect=min(timeout, 10.0)),
            headers={"Authorization": f"Bearer {token}", "User-Agent": "bot-facebook"},
            follow_redirects=False)

    def __repr__(self) -> str:
        return f"Graph(page_id={self.page_id!r}, version={self.version!r}, token=***)"

    def cerrar(self) -> None:
        self._cliente.close()

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_):
        self.cerrar()

    # ------------------------------------------------------------ llamada

    def _limpio(self, texto: str) -> str:
        """Nunca el token en un mensaje (por si Meta o httpx lo repitieran)."""
        return texto.replace(self._token, "***") if self._token else texto

    def _llamar(self, metodo: str, ruta: str, cuerpo: dict | None = None, params: dict | None = None) -> dict:
        try:
            r = self._cliente.request(metodo, ruta, json=cuerpo, params=params)
        except (httpx.ConnectError, httpx.ConnectTimeout) as e:
            err = ErrorRed(self._limpio(f"{type(e).__name__}: {e}")[:300], quiza_enviado=False)
            err.no_empezado = True  # sin conexión no llegó a Meta: no gasta intento (como §15.2 en el perfil)
            raise err from None
        except (httpx.TimeoutException, httpx.TransportError) as e:
            raise ErrorRed(self._limpio(f"{type(e).__name__}: {e}")[:300], quiza_enviado=True) from None
        if 300 <= r.status_code < 400:  # no se siguen redirecciones: no se sabe qué pasó con la petición
            raise ErrorRed(f"redirección HTTP {r.status_code}", quiza_enviado=True)
        texto = r.text
        try:
            datos = r.json() if texto.strip() else {}
        except ValueError:  # Meta (o un proxy) devolvió HTML o texto
            datos = None
        if not isinstance(datos, dict):
            datos = {"raw": texto[:300]} if datos is None else {"datos": datos}
        error = datos.get("error")
        if r.status_code >= 400 or error is not None:
            error = error if isinstance(error, dict) else {}
            mensaje = error.get("message")
            if not isinstance(mensaje, str) or not mensaje:
                mensaje = f"HTTP {r.status_code}: {texto[:200]}"
            raise GraphError(self._limpio(mensaje)[:500], r.status_code, _entero(error.get("code")),
                             _entero(error.get("error_subcode")))
        return datos

    @staticmethod
    def _id(valor: str) -> str:
        if not isinstance(valor, str) or not _ID.match(valor):
            raise ValueError(f"id de Meta no válido: {valor!r}")
        return valor

    # ------------------------------------------------------------ operaciones

    @staticmethod
    def _confirmado(datos: dict) -> dict:
        """Un mensaje solo cuenta como enviado si Meta devuelve su `message_id`. Un 200 sin él (o que no es JSON)
        no confirma nada: se trata como «en el aire», nunca como entregado."""
        if not isinstance(datos.get("message_id"), str) or not datos["message_id"]:
            raise ErrorRed("Meta no confirmó el envío (respuesta sin message_id)", quiza_enviado=True)
        return datos

    def enviar_dm_comentario(self, comment_id: str, texto: str) -> dict:
        """POST /{page_id}/messages con recipient={comment_id} (respuesta privada a un comentario).
        No se usa `/{comment-id}/private_replies`: Meta lo retiró."""
        return self._confirmado(self._llamar("POST", f"/{self.page_id}/messages",
                                             {"recipient": {"comment_id": self._id(comment_id)},
                                              "message": {"text": texto}}))

    def enviar_mensaje(self, psid: str, texto: str) -> dict:
        """POST /{page_id}/messages con recipient={id: psid} y messaging_type=RESPONSE."""
        return self._confirmado(self._llamar("POST", f"/{self.page_id}/messages",
                                             {"recipient": {"id": self._id(psid)}, "messaging_type": "RESPONSE",
                                              "message": {"text": texto}}))

    def comentario_existe(self, comment_id: str) -> bool:
        """GET /{comment_id}?fields=id. False si Meta dice que no existe (código 100, p. ej. 100/33, o 404); los
        demás errores (token, red…) se lanzan."""
        try:
            self._llamar("GET", f"/{self._id(comment_id)}", params={"fields": "id"})
        except GraphError as e:
            if e.code == 100 or e.status == 404:
                return False
            raise
        return True

    def responder_comentario(self, comment_id: str, texto: str, nombre: str = "") -> dict:
        """POST /{comment_id}/comments {message}. `nombre` no se usa (la @mención es del perfil, D7)."""
        return self._llamar("POST", f"/{self._id(comment_id)}/comments", {"message": texto})

    def me_gusta(self, comment_id: str) -> None:
        """POST /{comment_id}/likes."""
        self._llamar("POST", f"/{self._id(comment_id)}/likes", {})

    PAGINAS_RESPUESTAS = 10  # 10 × 50 respuestas como mucho; si hay más, no se sabe (y no se publica)

    def pagina_ya_respondio(self, comment_id: str) -> bool:
        """GET /{comment_id}/comments?fields=from{id}&limit=50: ¿la Página ya contestó a este comentario? Se usa antes
        de repetir una respuesta pública que quedó en el aire (timeout), para no publicarla dos veces. Sigue las
        páginas (cursor `after`, nunca la URL `next`, que podría llevar el token): en un comentario con más de 50
        respuestas, la de la Página puede no estar en la primera. Si tras PAGINAS_RESPUESTAS aún hay más, lanza
        ErrorRed: sin saberlo no se publica."""
        ruta, params = f"/{self._id(comment_id)}/comments", {"fields": "from{id}", "limit": 50}
        for _ in range(self.PAGINAS_RESPUESTAS):
            datos = self._llamar("GET", ruta, params=params)
            respuestas = datos.get("data")
            if any(isinstance(r, dict) and isinstance(r.get("from"), dict) and str(r["from"].get("id")) == self.page_id
                   for r in (respuestas if isinstance(respuestas, list) else [])):
                return True
            paging = datos.get("paging") if isinstance(datos.get("paging"), dict) else {}
            cursores = paging.get("cursors") if isinstance(paging.get("cursors"), dict) else {}
            despues = cursores.get("after")
            if not paging.get("next"):
                return False
            if not isinstance(despues, str) or not despues:  # hay más, pero sin cursor no se puede mirar: no se sabe
                raise ErrorRed("Meta dice que hay más respuestas pero no da el cursor: no se pudo comprobar si la "
                               "Página ya respondió", quiza_enviado=False)
            params = {**params, "after": despues}
        raise ErrorRed(f"más de {self.PAGINAS_RESPUESTAS * 50} respuestas: no se pudo comprobar si la Página ya "
                       "respondió", quiza_enviado=False)

    def nombre_de(self, psid: str) -> str | None:
        """GET /{psid}?fields=first_name,name: el nombre de quien escribe por Messenger (None si Meta no lo da)."""
        datos = self._llamar("GET", f"/{self._id(psid)}", params={"fields": "first_name,name"})
        for clave in ("name", "first_name"):
            valor = datos.get(clave)
            if isinstance(valor, str) and valor.strip():
                return valor.strip()[:200]
        return None

    def comprobar_token(self) -> dict:
        """GET /me?fields=id,name."""
        return self._llamar("GET", "/me", params={"fields": "id,name"})

    def suscribir_pagina(self, campos: tuple[str, ...] = CAMPOS_WEBHOOK) -> dict:
        """POST /{page_id}/subscribed_apps."""
        return self._llamar("POST", f"/{self.page_id}/subscribed_apps", {"subscribed_fields": ",".join(campos)})


def suscribir_app(app_id: str, app_secret: str, callback_url: str, verify_token: str,
                  version: str = VERSION_POR_DEFECTO, campos: tuple[str, ...] = CAMPOS_WEBHOOK,
                  transport: httpx.BaseTransport | None = None, timeout: float = 30.0) -> dict:
    """POST /{app_id}/subscriptions (object=page): le dice a Meta adónde mandar los avisos de la Página (la dirección
    del túnel). Va con el token de la app («app_id|app_secret»), en la cabecera, nunca en la URL ni en los errores.
    Meta comprueba la dirección con un GET al webhook antes de contestar: la puerta tiene que estar ya abierta.
    Lanza GraphError / ErrorRed; un 200 sin `success: true` también es un error (no se sabe si la cambió)."""
    if not app_id or not str(app_id).isdigit() or len(str(app_id)) > 30:
        raise SinSecretos("META_APP_ID no es un id de app válido (solo números)")
    if not app_secret or not app_secret.isascii() or not app_secret.isprintable() or any(c.isspace() for c in app_secret):
        raise SinSecretos("META_APP_SECRET vacío o no válido")
    if not callback_url.startswith("https://"):
        raise ValueError("la dirección del webhook tiene que empezar por https://")
    with Graph(str(app_id), f"{app_id}|{app_secret}", version, transport=transport, timeout=timeout) as g:
        try:
            datos = g._llamar("POST", f"/{g.page_id}/subscriptions",
                              {"object": "page", "callback_url": callback_url, "verify_token": verify_token,
                               "fields": ",".join(campos)})
        except (GraphError, ErrorRed) as e:  # ni el secreto suelto en el mensaje (por si Meta lo repitiera)
            e.mensaje = e.mensaje.replace(app_secret, "***")
            e.args = (e.mensaje,)
            raise
    if datos.get("success") is not True:
        raise ErrorRed("Meta no confirmó el cambio de la dirección del webhook", quiza_enviado=True)
    return datos


# ---------------------------------------------------------------- «Conectar con Facebook» (CONTRATOS §7.1)

# Lo que el bot necesita de la Página (README §2). pages_show_list: ver las Páginas para elegir la del cliente.
PERMISOS = ("pages_show_list", "pages_messaging", "pages_manage_metadata", "pages_read_engagement",
            "pages_manage_engagement")
# Tareas de la Página que hacen falta para contestar comentarios y mensajes (nueva experiencia de Páginas: la persona
# necesita «acceso a Facebook con control total», o al menos estas tareas).
TAREAS_NECESARIAS = ("MESSAGING", "MODERATE")
DIALOGO = "https://www.facebook.com"


def _token_valido(token: str) -> bool:
    return bool(token) and token.isascii() and token.isprintable() and not any(c.isspace() for c in token)


def url_dialogo(app_id: str, redirect_uri: str, state: str, version: str = VERSION_POR_DEFECTO) -> str:
    """El diálogo de inicio de sesión de Facebook, que pide los PERMISOS y vuelve a `redirect_uri` con ?code&state."""
    if not str(app_id).isdigit():
        raise SinSecretos("META_APP_ID no es un id de app válido (solo números)")
    consulta = httpx.QueryParams({"client_id": app_id, "redirect_uri": redirect_uri, "state": state,
                                  "response_type": "code", "scope": ",".join(PERMISOS)})
    return f"{DIALOGO}/{version}/dialog/oauth?{consulta}"


def _oauth(app_id: str, app_secret: str, params: dict, version: str, transport, timeout: float) -> str:
    """GET /oauth/access_token → access_token. El secreto y los tokens nunca salen en un error."""
    if not app_id or not str(app_id).isdigit() or len(str(app_id)) > 30:
        raise SinSecretos("META_APP_ID no es un id de app válido (solo números)")
    if not _token_valido(app_secret or ""):
        raise SinSecretos("META_APP_SECRET vacío o no válido")
    ocultar = [app_secret, *(v for v in params.values() if isinstance(v, str) and len(v) > 20)]
    with Graph(str(app_id), f"{app_id}|{app_secret}", version, transport=transport, timeout=timeout) as g:
        try:
            datos = g._llamar("GET", "/oauth/access_token",
                              params={"client_id": app_id, "client_secret": app_secret, **params})
        except (GraphError, ErrorRed) as e:
            for s in ocultar:
                e.mensaje = e.mensaje.replace(s, "***")
            e.args = (e.mensaje,)
            raise
    token = datos.get("access_token")
    if not isinstance(token, str) or not _token_valido(token):
        raise ErrorRed("Meta no devolvió el token", quiza_enviado=False)
    return token


def token_por_codigo(app_id: str, app_secret: str, redirect_uri: str, codigo: str,
                     version: str = VERSION_POR_DEFECTO, transport: httpx.BaseTransport | None = None,
                     timeout: float = 20.0) -> str:
    """El `code` que trae la vuelta del diálogo → token de usuario (de corta duración)."""
    return _oauth(app_id, app_secret, {"redirect_uri": redirect_uri, "code": codigo}, version, transport, timeout)


def token_largo(app_id: str, app_secret: str, token_usuario: str, version: str = VERSION_POR_DEFECTO,
                transport: httpx.BaseTransport | None = None, timeout: float = 20.0) -> str:
    """Token de usuario → el de larga duración (~60 días). Los tokens de Página que se sacan con él no caducan."""
    if not _token_valido(token_usuario):
        raise SinSecretos("El token pegado no es válido (sin espacios ni caracteres raros)")
    return _oauth(app_id, app_secret, {"grant_type": "fb_exchange_token", "fb_exchange_token": token_usuario},
                  version, transport, timeout)


def paginas_del_usuario(token_usuario: str, version: str = VERSION_POR_DEFECTO,
                        transport: httpx.BaseTransport | None = None, timeout: float = 20.0) -> list[dict]:
    """GET /me/accounts: las Páginas que administra la persona, con su token. Cada una: id, nombre, categoría,
    token y las tareas que le faltan (de TAREAS_NECESARIAS). Las Páginas de creador salen igual que las demás."""
    if not _token_valido(token_usuario):
        raise SinSecretos("El token pegado no es válido (sin espacios ni caracteres raros)")
    with Graph("me", token_usuario, version, transport=transport, timeout=timeout) as g:
        datos = g._llamar("GET", "/me/accounts",
                          params={"fields": "id,name,category,access_token,tasks", "limit": "100"})
    paginas = []
    for p in datos.get("data") or []:
        if not isinstance(p, dict):
            continue
        ident, token = str(p.get("id") or ""), p.get("access_token")
        if not _ID.match(ident) or not ident.isdigit() or not isinstance(token, str) or not _token_valido(token):
            continue
        tareas = p.get("tasks") if isinstance(p.get("tasks"), list) else None
        faltan = [t for t in TAREAS_NECESARIAS if t not in tareas] if tareas is not None else []
        paginas.append({"id": ident, "nombre": str(p.get("name") or "")[:200] or ident,
                        "categoria": str(p.get("category") or "")[:100], "token": token, "faltan": faltan})
    return paginas


def desde_entorno(transport: httpx.BaseTransport | None = None) -> Graph:
    """Graph con META_PAGE_ID, META_PAGE_TOKEN y GRAPH_VERSION de los secretos (`config.cargar_secretos()`).
    Lanza `SinSecretos` si falta alguno."""
    secretos = config.cargar_secretos()
    page_id, token = secretos.get("META_PAGE_ID"), secretos.get("META_PAGE_TOKEN")
    faltan = [n for n, v in (("META_PAGE_ID", page_id), ("META_PAGE_TOKEN", token)) if not v]
    if faltan:
        raise SinSecretos("Faltan en el .env: " + ", ".join(faltan))
    return Graph(page_id, token, secretos.get("GRAPH_VERSION") or VERSION_POR_DEFECTO, transport=transport)
