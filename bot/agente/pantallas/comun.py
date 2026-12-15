"""Piezas comunes de las pantallas reales (copiado casi tal cual del bot de TikTok): contexto, tecleo humano,
escucha de JSON y errores. Novedad: `antes_de_pulsar`, que se llama justo antes de cada Intro que publica algo."""

from __future__ import annotations

import json
import logging
import random
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Self

from bot.agente.pantallas import ErrorPantalla
from bot.agente.selectores import Selector

if TYPE_CHECKING:  # solo tipos: así chat.py y bandeja.py se pueden importar sin Playwright
    from playwright.sync_api import Locator, Page, Response

log = logging.getLogger("bot.agente.pantallas")

TECLEO_MS = (50, 120)  # §5.2: 50–120 ms por letra


def _nada() -> None:
    return None


@dataclass
class Contexto:
    """Lo que necesita cada pantalla. `revisar` = vigía (se llama tras CADA paso; lanza AvisoFacebook).
    `antes_de_pulsar` = lo último antes de pulsar Intro: mira el plazo y apunta «pulsado» en el diario (con fsync).
    Si lanza, NO se pulsa."""

    nav: Any  # bot.agente.navegador.Navegador (o uno de prueba con .pagina y .captura)
    cuenta_id: str  # número de la cuenta del perfil (cookie c_user)
    revisar: Callable[[], None]
    antes_de_pulsar: Callable[[], None] = _nada
    tecleo_ms: tuple[int, int] = TECLEO_MS
    rng: random.Random = field(default_factory=random.Random)
    # Esperas máximas (ms). Son esperas POR CONDICIÓN: se sigue en cuanto aparece lo esperado.
    carga_ms: int = 20_000
    elemento_ms: int = 10_000
    verificar_ms: int = 15_000
    asentar_ms: int = 5_000  # §3.3 paso 9: tras enviar, cuánto se espera antes de volver a abrir el chat

    @property
    def pagina(self) -> Page:
        return self.nav.pagina

    def loc(self, s: Selector, **valores: str) -> Locator:
        return self.pagina.locator(s.con(**valores) if valores else s.css)

    def ir(self, url: str) -> None:
        self.pagina.goto(url, wait_until="domcontentloaded", timeout=self.carga_ms)
        self.revisar()

    def error(self, detalle: str, clase: type[ErrorPantalla] = ErrorPantalla) -> ErrorPantalla:
        """ErrorPantalla (o `clase`) con captura (PNG + HTML) para revisar a distancia."""
        captura = None
        try:
            png, _ = self.nav.captura("error-" + detalle[:40])
            captura = str(png)
        except Exception as e:  # noqa: BLE001 — sin captura también hay que avisar
            log.warning("No se pudo guardar la captura: %s", e)
        return clase(detalle, captura)

    def aparece(self, loc: Locator, ms: int | None = None) -> bool:
        try:
            loc.first.wait_for(state="visible", timeout=self.elemento_ms if ms is None else ms)
            return True
        except Exception:  # noqa: BLE001 — TimeoutError de Playwright
            return False


def normalizar(texto: str) -> str:
    return re.sub(r"\s+", " ", texto or "").strip()


def teclear(ctx: Contexto, campo: Locator, texto: str, clic: bool = True) -> None:
    """Escribe con el teclado, carácter a carácter a ritmo humano. Los saltos de línea van con Mayús+Intro
    (Intro solo enviaría). Nunca pulsa Intro sin Mayús. `clic=False`: el cursor ya está donde hay que escribir."""
    if clic:
        campo.click()
    pagina = ctx.pagina
    texto = texto.replace("\r\n", "\n").replace("\r", "\n")
    for i, linea in enumerate(texto.split("\n")):
        if i:
            pagina.keyboard.press("Shift+Enter")
        for caracter in linea:
            pagina.keyboard.type(caracter)
            pagina.wait_for_timeout(ctx.rng.uniform(*ctx.tecleo_ms))


def vaciar(ctx: Contexto, campo: Locator) -> None:
    campo.click()
    ctx.pagina.keyboard.press("ControlOrMeta+a")
    ctx.pagina.keyboard.press("Backspace")


def escrito_bien(campo: Locator, texto: str) -> bool:
    return normalizar(campo.inner_text()) == normalizar(texto)


def pulsar_intro(ctx: Contexto) -> None:
    """El ÚNICO sitio donde se pulsa Intro para publicar. Antes, `antes_de_pulsar` (plazo + diario)."""
    ctx.antes_de_pulsar()
    ctx.pagina.keyboard.press("Enter")


def json_de_texto(texto: str) -> list[Any]:
    """Respuestas de /api/graphql/: a veces llevan `for (;;);` delante o varios JSON, uno por línea."""
    texto = (texto or "").strip()
    texto = texto.removeprefix("for (;;);")
    try:
        return [json.loads(texto)]
    except ValueError:
        pass
    datos = []
    for linea in texto.splitlines():
        linea = linea.strip()
        if not linea:
            continue
        try:
            datos.append(json.loads(linea))
        except ValueError:
            continue
    return datos


class Escucha:
    """Guarda las respuestas de la página cuya URL contiene alguno de los trozos (page.on("response")).
    El JSON se lee después, fuera del evento (Playwright no deja leer el cuerpo dentro del aviso).
    Además apunta qué operación se pidió (`fb_api_req_friendly_name` del cuerpo de la petición)."""

    def __init__(self, pagina: Page, *trozos: str):
        self.pagina, self.trozos = pagina, trozos
        self.respuestas: list[Response] = []
        self._leidas = 0

    def _al_responder(self, respuesta: Response) -> None:
        if any(t in respuesta.url for t in self.trozos):
            self.respuestas.append(respuesta)

    def __enter__(self) -> Self:
        self.pagina.on("response", self._al_responder)
        return self

    def __exit__(self, *_exc) -> None:
        self.pagina.remove_listener("response", self._al_responder)

    @staticmethod
    def operacion(respuesta: Response) -> str:
        try:
            datos = respuesta.request.post_data or ""
        except Exception:  # noqa: BLE001
            return ""
        m = re.search(r"fb_api_req_friendly_name=([^&]+)", datos)
        if m:
            return m.group(1)
        m = re.search(r'"fb_api_req_friendly_name"\s*:\s*"([^"]+)"', datos)
        return m.group(1) if m else ""

    def nuevos(self) -> list[tuple[str, Any]]:
        """(operación, JSON) de las respuestas que aún no se habían leído."""
        datos = []
        for respuesta in self.respuestas[self._leidas:]:
            try:
                texto = respuesta.text()
            except Exception as e:  # noqa: BLE001 — respuesta ya descartada o cortada
                log.debug("Respuesta sin cuerpo legible: %s", e)
                continue
            op = self.operacion(respuesta)
            datos.extend((op, d) for d in json_de_texto(texto))
        self._leidas = len(self.respuestas)
        return datos
