"""Webhook de Meta (CONTRATOS.md §4). ESQUELETO: lo implementa la fase 2.

- GET /webhook: verificación (hub.mode, hub.verify_token, hub.challenge).
- POST /webhook: cuerpo de 1 MB como máximo (413), firma `X-Hub-Signature-256` (401 y `avisos_meta.firma_ok=0` si
  no vale), JSON ilegible (400). Si todo va bien guarda con `guardar`, contesta `200 EVENT_RECEIVED` y no hace nada
  más: el envío lo hace `python -m bot trabajar`.
- Los mensajes con `is_echo` se ignoran; los entrantes van a `mensajes` con `de='persona'` y `procesado=0`.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import datetime

from fastapi import APIRouter

router = APIRouter()


@dataclass
class EventoComentario:
    comment_id: str
    post_id: str
    user_id: str | None
    nombre: str | None
    texto: str
    comentado_en: str | None
    es_respuesta: bool
    page_id: str


@dataclass
class EventoMensaje:
    mid: str
    psid: str
    texto: str
    recibido_en: str
    page_id: str
    es_eco: bool


def verificar_firma(cuerpo: bytes, cabecera: str | None, secreto: str) -> bool:
    """`sha256=<hex>` del cuerpo con META_APP_SECRET, comparado con hmac.compare_digest."""
    raise NotImplementedError


def parsear_comentarios(cuerpo: dict) -> list[EventoComentario]:
    """object=page, field=feed, item=comment, verb=add."""
    raise NotImplementedError


def parsear_mensajes(cuerpo: dict) -> list[EventoMensaje]:
    """object=page, entry[].messaging[] con message.text."""
    raise NotImplementedError


def guardar(conn: sqlite3.Connection, comentarios: list[EventoComentario], mensajes: list[EventoMensaje],
            ahora: datetime) -> None:
    """INSERT OR IGNORE por comment_id; crea las publicaciones nuevas. Nunca llama a Graph."""
    raise NotImplementedError
