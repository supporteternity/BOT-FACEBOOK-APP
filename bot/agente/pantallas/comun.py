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
    from patchright.sync_api import Locator, Page, Response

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
        """Plan 2.0 (C2): cierra las ventanas conocidas ANTES del vigía (como `ir_y_cerrar`)."""
        self.pagina.goto(url, wait_until="domcontentloaded", timeout=self.carga_ms)
        cerrar_ventanas(self)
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


_VENTANAS = """(reglas) => { const marcadas = [];
  document.querySelectorAll('[role="dialog"], [role="alertdialog"]').forEach((d, i) => {
    const r = d.getBoundingClientRect(); if (!r.width || !r.height) return;
    const et = (d.getAttribute('aria-label') || '').trim().toLowerCase();
    const regla = reglas.find(([v]) => new RegExp(v, 'i').test(et)); if (!regla) return;
    const b = Array.from(d.querySelectorAll('[role="button"], button')).find(x => {
      const t = ((x.innerText || '').trim() || (x.getAttribute('aria-label') || '').trim()).toLowerCase();
      return new RegExp(regla[1], 'i').test(t); });
    if (b) { b.setAttribute('data-bot-cerrar', String(i)); marcadas.push(String(i)); } });
  return marcadas; }"""


def cerrar_ventanas(ctx: Contexto) -> int:
    """Plan 2.0 (C2): cierra las ventanas que tapan la página sin bloquear (PIN de Messenger, cookies, privacidad,
    notificaciones) pulsando «Ahora no» / «Cerrar» / solo las cookies esenciales. Nunca escribe nada. Devuelve
    cuántas cerró. Se llama ANTES del vigía: una ventana conocida ya no para al bot."""
    from bot.agente.selectores import VENTANAS_A_CERRAR

    try:
        marcadas = ctx.pagina.evaluate(_VENTANAS, [list(v) for v in VENTANAS_A_CERRAR]) or []
    except Exception as e:  # noqa: BLE001 — la página navega: no se cierra nada y el vigía decide
        log.debug("No se pudieron mirar las ventanas: %s", e)
        return 0
    cerradas = 0
    for m in marcadas:
        try:
            ctx.pagina.locator(f'[data-bot-cerrar="{m}"]').first.click(timeout=ctx.elemento_ms)
            cerradas += 1
        except Exception as e:  # noqa: BLE001
            log.info("No se pudo cerrar una ventana: %s", e)
    if cerradas:
        log.info("Ventanas cerradas antes de mirar la página: %s", cerradas)
    return cerradas


def ir_y_cerrar(ctx: Contexto, url: str) -> None:
    """Como `ctx.ir`, pero cierra las ventanas conocidas (C2) ANTES del vigía."""
    ctx.pagina.goto(url, wait_until="domcontentloaded", timeout=ctx.carga_ms)
    cerrar_ventanas(ctx)
    ctx.revisar()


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
