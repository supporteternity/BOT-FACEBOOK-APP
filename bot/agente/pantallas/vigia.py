"""Vigía de Facebook (adaptado del de TikTok; DISENO-PERFIL.md §4): tras CADA paso se revisa la pantalla.
Si hay algo que no sea normal, se lanza AvisoFacebook y el agente devuelve `parada`. Ante la duda, parar.

Señales (de más a menos fiables):
- Sesión: la cookie `c_user` (número de la cuenta dentro). Sin ella o en /login → sesion_cerrada.
  Otra cuenta dentro (c_user ≠ la del perfil) → también sesion_cerrada.
- Verificación: la URL (/checkpoint/, two_step_verification, /recover/) o textos de verificación en zonas de aviso.
- Captcha: elementos o iframes con captcha / arkoselabs / recaptcha / hcaptcha.
- Avisos (demasiado rápido, restringido, suspendida): textos dentro de ZONAS DE AVISO (role alert/status/dialog,
  aria-live, aria-modal). Nunca en el resto de la página ni dentro de un comentario (`role=article`) o de la lista de
  mensajes (`role=grid/row/log`): «vas demasiado rápido» escrito por alguien no es un aviso.
- Ventana modal (aria-modal o alertdialog) que no está en la lista de conocidas → desconocido. Un role=dialog sin
  aria-modal (desplegable que no tapa la página) no para por su nombre (11 dic).

Sin Playwright: `analizar` trabaja con el HTML, la URL y la cookie. `revisar` lo aplica al navegador.
"""

from __future__ import annotations

import html as html_lib
import logging
import re
from html.parser import HTMLParser
from urllib.parse import urlparse

from bot.agente.pantallas import AvisoFacebook
from bot.agente.selectores import (
    AVISOS,
    DIALOGOS_CONOCIDOS,
    DIALOGOS_CONOCIDOS_EXACTOS,
    DIALOGOS_CONOCIDOS_FIN,
    MARCAS_CAPTCHA,
    RUTAS_SIN_SESION,
    RUTAS_VERIFICACION,
)

log = logging.getLogger("bot.agente.vigia")

_SCRIPT = re.compile(r"<(script|style|noscript|template)\b.*?</\1>", re.DOTALL | re.IGNORECASE)
_ETIQUETA = re.compile(r"<[^>]+>")
_VACIAS = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "source", "track", "wbr"}
_ROLES_AVISO = {"alert", "alertdialog", "status", "dialog"}
_ROLES_CONTENIDO = {"article", "grid", "row", "log", "gridcell", "feed"}  # lo que escribe la gente

SIN_DATO = object()  # `c_user` no comprobado (p. ej. al analizar solo un HTML)


def _marcado(html: str) -> str:
    return _SCRIPT.sub(" ", html)


def texto_visible(html: str) -> str:
    return re.sub(r"\s+", " ", html_lib.unescape(_ETIQUETA.sub(" ", _marcado(html)))).casefold()


def _es_conocido(nombre: str) -> bool:
    n = (nombre or "").strip().casefold()
    return bool(n) and (n.startswith(DIALOGOS_CONOCIDOS) or n.endswith(DIALOGOS_CONOCIDOS_FIN)
                        or n in DIALOGOS_CONOCIDOS_EXACTOS)


class _Lector(HTMLParser):
    """Junta el texto de las zonas de aviso (fuera de contenido de la gente) y las ventanas modales."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.pila: list[tuple[bool, bool]] = []  # por etiqueta abierta: (abre zona de aviso, abre contenido)
        self.zonas = 0
        self.contenido = 0
        self.ignorar = 0
        self.trozos: list[str] = []
        self.modales: list[str] = []  # aria-label de las ventanas modales (o "sin nombre")

    def handle_starttag(self, tag, attrs):
        if tag in _VACIAS:
            return
        a = {k: (v or "") for k, v in attrs}
        if tag in ("script", "style", "noscript", "template"):
            self.ignorar += 1
        rol = a.get("role", "").lower()
        # Solo para por su nombre la ventana que TAPA la página (aria-modal o alertdialog). Un role=dialog sin
        # aria-modal es un desplegable (Messenger, cuenta, un chat abierto): no para, pero se leen sus avisos (abajo).
        es_modal = a.get("aria-modal") == "true" or rol == "alertdialog"
        conocido = es_modal and _es_conocido(a.get("aria-label", ""))
        if es_modal and not self.contenido and not conocido:
            self.modales.append(a.get("aria-label") or "sin nombre")
        # También dentro de una ventana conocida se buscan avisos (pero nunca dentro de un comentario o un chat).
        zona = rol in _ROLES_AVISO or "aria-live" in a or a.get("aria-modal") == "true"
        contenido = rol in _ROLES_CONTENIDO
        self.pila.append((zona, contenido))
        self.zonas += zona
        self.contenido += contenido

    def handle_endtag(self, tag):
        if tag in _VACIAS or not self.pila:
            return
        if tag in ("script", "style", "noscript", "template"):
            self.ignorar = max(0, self.ignorar - 1)
        zona, contenido = self.pila.pop()
        self.zonas -= zona
        self.contenido -= contenido

    def handle_data(self, data):
        if self.zonas > 0 and not self.contenido and not self.ignorar:
            self.trozos.append(data)


def leer(html: str) -> _Lector:
    lector = _Lector()
    lector.feed(html)
    return lector


def texto_de_avisos(html: str) -> str:
    return re.sub(r"\s+", " ", " ".join(leer(html).trozos)).casefold().replace("’", "'")


def analizar(html: str, url: str, cuenta_id: str = "", c_user=SIN_DATO) -> tuple[str, str] | None:
    """(clase, detalle) si hay que parar; None si la pantalla es normal.
    `cuenta_id`: número de la cuenta del perfil (vacío = no se compara). `c_user`: cookie de la sesión (None = no
    hay; SIN_DATO = no se miró)."""
    u = urlparse(url or "")
    ruta = (u.path or "").casefold()
    if any(ruta == r or ruta.startswith((r + "/", r + "?")) for r in RUTAS_SIN_SESION):
        return "sesion_cerrada", f"Facebook ha llevado al bot a la página de inicio de sesión ({u.path})"
    if any(r in ruta for r in RUTAS_VERIFICACION):
        return "verificacion", f"Facebook pide una verificación ({u.path})"
    if c_user is not SIN_DATO:
        if not c_user:
            return "sesion_cerrada", "No hay ninguna cuenta con la sesión iniciada (falta la cookie c_user)"
        if cuenta_id and str(c_user) != str(cuenta_id):
            return "sesion_cerrada", f"Hay otra cuenta iniciada ({c_user}) en lugar de la del perfil ({cuenta_id})"

    marcado = _marcado(html)
    marcas = "|".join(MARCAS_CAPTCHA)
    if re.search(rf'<[^>]+(?:id|class|name|data-[\w-]+)="[^"]*(?:{marcas})[^"]*"', marcado, re.IGNORECASE) or re.search(
            rf'<iframe[^>]+src="[^"]*(?:{marcas})[^"]*"', marcado, re.IGNORECASE):
        return "captcha", "Facebook muestra un captcha"

    lector = leer(html)
    avisos = re.sub(r"\s+", " ", " ".join(lector.trozos)).casefold().replace("’", "'")
    for clase, frases in AVISOS.items():
        for frase in frases:
            if frase.replace("’", "'") in avisos:
                return clase, f"Aviso de Facebook: «{frase}»"
    if lector.modales:
        return "desconocido", f"Ventana desconocida en pantalla: «{lector.modales[0]}»"
    return None


def revisar(nav, cuenta_id: str, c_user) -> None:
    """Revisa la página actual del navegador del agente. Lanza AvisoFacebook (con captura) si hay que parar.
    La página se deja tal cual: la persona lo resuelve en esa misma ventana (§4)."""
    pagina = nav.pagina
    try:
        html = pagina.content()
    except Exception:  # noqa: BLE001 — «la página está navegando» justo tras un clic: se espera y se mira otra vez
        pagina.wait_for_timeout(1_500)
        html = pagina.content()
    resultado = analizar(html, pagina.url, cuenta_id, c_user)
    if resultado is None:
        return
    clase, detalle = resultado
    try:
        png, _ = nav.captura(f"vigia-{clase}")
        captura = str(png)
    except Exception as e:  # noqa: BLE001 — sin captura el aviso se lanza igual
        log.warning("No se pudo guardar la captura del aviso: %s", e)
        captura = None
    raise AvisoFacebook(clase, detalle, captura)
