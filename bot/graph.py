"""Cliente síncrono de la Graph API de Meta (CONTRATOS.md §3). ESQUELETO: lo implementa la fase 2.

- Base: `https://graph.facebook.com/{version}`. El token va en la cabecera `Authorization: Bearer`, nunca en la URL.
- Los errores se clasifican siempre por código y subcódigo, nunca por el texto. Orden: no_respondible,
  destinatario_restringido, token_invalido, limite y permisos (excluyentes entre sí).
"""

from __future__ import annotations

import httpx

VERSION_POR_DEFECTO = "v27.0"


class ErrorRed(Exception):
    """Timeout, error de conexión o sin respuesta de Meta."""


class GraphError(Exception):
    """Error devuelto por la Graph API.

    Atributos: status: int; code: int | None; subcode: int | None; mensaje: str.
    Propiedades de clasificación (excluyentes; ver CONTRATOS.md §3):
    - no_respondible: 10900 | 100/2534025 | 100/2534014
    - destinatario_restringido: 10903 | 551 | subcode 1893049 | 10/2018108
    - permisos: 200 | 10904 | 3 | 10 | 100/33 (y no destinatario_restringido)
    - limite: 613 | 4 | 32
    - token_invalido: status 401 | 190 | 102
    - temporal: status >= 500 o code 1/2 (y ninguno de los anteriores)
    - detalle: "status=… code=… subcode=…: mensaje"
    - codigo: "code/subcode" para guardar en codigo_error
    """

    status: int
    code: int | None
    subcode: int | None
    mensaje: str

    @property
    def no_respondible(self) -> bool:
        raise NotImplementedError

    @property
    def destinatario_restringido(self) -> bool:
        raise NotImplementedError

    @property
    def permisos(self) -> bool:
        raise NotImplementedError

    @property
    def limite(self) -> bool:
        raise NotImplementedError

    @property
    def token_invalido(self) -> bool:
        raise NotImplementedError

    @property
    def temporal(self) -> bool:
        raise NotImplementedError

    @property
    def detalle(self) -> str:
        raise NotImplementedError

    @property
    def codigo(self) -> str:
        raise NotImplementedError


class Graph:
    def __init__(self, page_id: str, token: str, version: str = VERSION_POR_DEFECTO,
                 transport: httpx.BaseTransport | None = None, timeout: float = 15.0):
        """Cliente para una Página. `transport`: httpx.MockTransport en los tests (Graph falso)."""
        raise NotImplementedError

    def enviar_dm_comentario(self, comment_id: str, texto: str) -> dict:
        """POST /{page_id}/messages con recipient={comment_id} (respuesta privada a un comentario)."""
        raise NotImplementedError

    def enviar_mensaje(self, psid: str, texto: str) -> dict:
        """POST /{page_id}/messages con recipient={id: psid} y messaging_type=RESPONSE."""
        raise NotImplementedError

    def responder_comentario(self, comment_id: str, texto: str) -> dict:
        """POST /{comment_id}/comments {message}."""
        raise NotImplementedError

    def me_gusta(self, comment_id: str) -> None:
        """POST /{comment_id}/likes."""
        raise NotImplementedError

    def comprobar_token(self) -> dict:
        """GET /me?fields=id,name."""
        raise NotImplementedError

    def suscribir_pagina(self, campos: tuple[str, ...] = ("feed", "messages")) -> dict:
        """POST /{page_id}/subscribed_apps."""
        raise NotImplementedError


def desde_entorno(transport: httpx.BaseTransport | None = None) -> Graph:
    """Graph con META_PAGE_ID, META_PAGE_TOKEN y GRAPH_VERSION de los secretos (`config.cargar_secretos()`)."""
    raise NotImplementedError
