"""PantallasFacebook: las pantallas reales (Playwright) sobre el Navegador del agente (adaptado de `tiktok.py`).

- Tras cada paso se llama al vigía: si hay checkpoint, captcha, «vas demasiado rápido», otra cuenta o sesión
  cerrada, lanza AvisoFacebook y el agente para. Nunca se resuelve nada solo.
- Cada paso es también un toque para el vigilante de cuelgues.
- No hay «modo de prueba» aquí: lo decide el VPS (a quien no es de prueba, ni siquiera le encarga el trabajo).
"""

from __future__ import annotations

import logging
import random

from playwright.sync_api import Error as ErrorPlaywright

from bot.agente import vigilante
from bot.agente.pantallas import (
    AvisoFacebook,
    NavegadorCerrado,
    bandeja,
    chat,
    comentarios,
    perfil,
    vigia,
)
from bot.agente.pantallas.comun import TECLEO_MS, Contexto
from bot.agente.selectores import (
    COOKIE_CUENTA,
    COOKIE_IDENTIDAD,
    URL_BASE,
    URL_EN_BLANCO,
    URL_MENSAJES,
    URL_NOTIFICACIONES,
    sel,
    url_perfil,
)

log = logging.getLogger("bot.agente.pantallas.facebook")


class PantallasFacebook:
    def __init__(self, nav, rng: random.Random | None = None, tecleo_ms: tuple[int, int] = TECLEO_MS, **esperas: int):
        self.nav = nav
        self.rng = rng or random.Random()
        self.tecleo_ms = tecleo_ms
        self.esperas = esperas  # carga_ms / elemento_ms / verificar_ms / asentar_ms (los tests las acortan)
        self.cuenta_id = ""  # número de la cuenta del perfil según el VPS (vacío = no se compara)
        self.caida = False
        pagina = getattr(nav, "pagina", None)
        if hasattr(pagina, "on"):
            pagina.on("crash", lambda *_: setattr(self, "caida", True))

    # ------------------------------------------------------------ navegador

    def _vivo(self) -> None:
        pagina = getattr(self.nav, "pagina", None)
        if pagina is None or self.caida or pagina.is_closed():
            raise NavegadorCerrado()

    def comprobar_navegador(self) -> None:
        self._vivo()
        try:
            self.nav.pagina.evaluate("1")
        except ErrorPlaywright as e:
            if self.caida or self.nav.pagina.is_closed() or "crash" in str(e).lower() or "closed" in str(e).lower():
                raise NavegadorCerrado() from None
            raise

    def c_user(self) -> str | None:
        """Número de la identidad con la que trabaja el bot: la Página si la persona cambió a ella (`i_user`), si no
        la cuenta (`c_user`). Sin `c_user` no hay sesión: None (decisión del usuario, 2 dic)."""
        try:
            cuenta = self.nav.cookie(COOKIE_CUENTA)
            return (self.nav.cookie(COOKIE_IDENTIDAD) or cuenta) if cuenta else None
        except ErrorPlaywright:
            return None

    def _revisar(self) -> None:
        vigilante.latido()
        vigia.revisar(self.nav, self.cuenta_id, self.c_user())

    def contexto(self, antes_de_pulsar=None) -> Contexto:
        self._vivo()
        extra = {"antes_de_pulsar": antes_de_pulsar} if antes_de_pulsar is not None else {}
        return Contexto(nav=self.nav, cuenta_id=self.cuenta_id, revisar=self._revisar, tecleo_ms=self.tecleo_ms,
                        rng=self.rng, **extra, **self.esperas)

    def en_blanco(self) -> None:
        self._vivo()
        self.nav.pagina.goto(URL_EN_BLANCO)

    # ------------------------------------------------------------ trabajos

    def numero_de(self, alias: str) -> str:
        return perfil.numero_de(self.contexto(), alias)

    def enviar(self, numero: str, texto: str, marca: str, antes_de_pulsar, alias: str = "") -> chat.Envio:
        return chat.enviar(self.contexto(antes_de_pulsar), numero, texto, marca, alias)

    def dm_ya_enviado(self, numero: str, marca: str, alias: str = "") -> bool | None:
        return chat.ya_enviado(self.contexto(), numero, marca, alias)

    def responder(self, url: str, cid: str, texto: str, antes_de_pulsar, cuenta_alias: str = ""):
        return comentarios.responder(self.contexto(antes_de_pulsar), url, cid, texto, cuenta_alias)

    def ya_respondido(self, url: str, cid: str, cuenta_alias: str = "") -> bool | None:
        return comentarios.ya_respondido(self.contexto(), url, cid, cuenta_alias)

    def leer_comentarios(self, url: str, conocidos: set[str], completo: bool) -> dict:
        return comentarios.leer(self.contexto(), url, conocidos, completo)

    def leer_publicaciones(self, cuenta_id: str, reels: bool) -> list[dict]:
        return perfil.publicaciones(self.contexto(), cuenta_id, reels)

    def leer_notificaciones(self) -> list[dict]:
        return perfil.notificaciones(self.contexto())

    def leer_bandeja(self, firmas_vps: dict, recuerdo: dict, max_chats: int) -> dict:
        return bandeja.leer(self.contexto(), firmas_vps, recuerdo, max_chats)

    def cuenta_en_sesion(self) -> str | None:
        """Número de la cuenta con la sesión iniciada (None = no hay). Captcha y avisos siguen lanzando
        AvisoFacebook; «sin sesión» no, porque es justo lo que se pregunta."""
        self._vivo()
        pagina = self.nav.pagina
        pagina.goto(URL_BASE + "/", wait_until="domcontentloaded", timeout=self.esperas.get("carga_ms", 20_000))
        pagina.wait_for_timeout(1_000)
        c_user = self.c_user()
        aviso = vigia.analizar(pagina.content(), pagina.url, "", c_user)
        if aviso is not None and aviso[0] != "sesion_cerrada":
            self._revisar()
        return c_user if aviso is None or aviso[0] != "sesion_cerrada" else None

    def autoprueba(self) -> tuple[bool, list[str]]:
        """Abre cada pantalla SIN actuar y comprueba que encuentra los selectores (§6.5)."""
        ctx = self.contexto()
        fallos: list[str] = []

        def mirar(url: str, nombres: tuple[str, ...]) -> None:
            ctx.ir(url)
            for nombre in nombres:
                if not ctx.aparece(ctx.loc(sel(nombre)), ctx.elemento_ms):
                    fallos.append(f"{nombre} ({url})")
            ctx.revisar()

        if self.cuenta_id:
            mirar(url_perfil(self.cuenta_id), ("publicacion_enlace",))
        mirar(URL_MENSAJES, ("bandeja_lista", "bandeja_chat"))
        mirar(URL_NOTIFICACIONES, ("notificacion",))
        self.en_blanco()
        return (not fallos), fallos


__all__ = ["AvisoFacebook", "PantallasFacebook"]
