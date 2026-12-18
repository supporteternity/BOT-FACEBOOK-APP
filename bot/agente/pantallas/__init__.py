"""Pantallas de Facebook del agente (adaptadas del bot de TikTok, `bot/pantallas/`). DISENO-PERFIL.md §3 y §4.

Este módulo no importa Playwright: solo las excepciones comunes. Las pantallas reales están en `comun`, `vigia`,
`chat`, `bandeja`, `comentarios`, `perfil` y `facebook` (esta última junta todo en `PantallasFacebook`).
"""

from __future__ import annotations

import re


class AvisoFacebook(Exception):
    """Facebook muestra algo ante lo que hay que PARAR (lo detecta el vigía o el aviso bajo un mensaje).

    `clase`: sesion_cerrada | verificacion | captcha | demasiado_rapido | restringido | suspendida | contenido |
    desconocido. Nunca se resuelve nada solo: se devuelve `parada` al VPS y una persona decide.
    `tras_enviar`: ya se había pulsado Intro (lo pone el agente, no la pantalla)."""

    def __init__(self, clase: str, detalle: str = "", captura: str | None = None):
        super().__init__(f"{clase}: {detalle}")
        self.clase, self.detalle, self.captura = clase, detalle, captura


class ErrorPantalla(Exception):
    """Fallo técnico (no encuentra un elemento, no carga...). Lleva captura si la hay."""

    def __init__(self, detalle: str, captura: str | None = None):
        super().__init__(detalle)
        self.detalle, self.captura = detalle, captura


class ChatSinConfirmar(ErrorPantalla):
    """Se abrió un chat pero no se pudo confirmar que fuera el de esa persona: no se escribió nada (§3.3 paso 3)."""


class NoDisponible(ErrorPantalla):
    """El comentario o la persona ya no están («Este contenido no está disponible», comentario borrado…)."""


class SinCaja(ErrorPantalla):
    """Plan 2.0 (D7): tras 1 reintento no apareció la caja del comentario y tampoco la de la publicación para la
    @mención. No se publicó nada."""


class AntesDeEnviar(ErrorPantalla):
    """Se dejó de hacer antes de pulsar Intro a propósito (plazo casi vencido, diario sin escribir)."""


class NavegadorCerrado(BaseException):
    """La ventana de Chrome del agente se cerró o la pestaña cayó. BaseException a propósito: no es un fallo
    técnico más; el agente cierra Playwright y lo vuelve a abrir para el siguiente trabajo."""


# Mensajes de Playwright cuando Chrome o la pestaña ya no están («Target page, context or browser has been closed»,
# «Page crashed»…). Llegan como un Error normal, no como NavegadorCerrado.
RE_NAVEGADOR_CAIDO = re.compile(r"has been closed|target closed|browser closed|connection closed|crash", re.IGNORECASE)


def navegador_caido(e: BaseException) -> bool:
    return isinstance(e, NavegadorCerrado) or bool(RE_NAVEGADOR_CAIDO.search(str(e)))
