"""PantallasFacebook: las pantallas reales (Playwright) sobre el Navegador del agente (adaptado de `tiktok.py`).

- Tras cada paso se llama al vigía: si hay checkpoint, captcha, «vas demasiado rápido», otra cuenta o sesión
  cerrada, lanza AvisoFacebook y el agente para. Nunca se resuelve nada solo.
- Cada paso es también un toque para el vigilante de cuelgues.
- No hay «modo de prueba» aquí: lo decide el VPS (a quien no es de prueba, ni siquiera le encarga el trabajo).
"""

from __future__ import annotations

import json
import logging
import os
import random
import time
from pathlib import Path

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
from bot.agente.pantallas.comun import TECLEO_MS, Contexto, cerrar_ventanas  # noqa: F401 — Plan 2.0 (C2)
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

# Alias de la propia cuenta (CONTRATOS §15.1), guardado en la carpeta de datos del agente: {"cuenta", "alias", "t"}.
# "" = la cuenta no tiene alias. Se vuelve a mirar de vez en cuando (el alias se puede cambiar).
ARCHIVO_ALIAS = "cuenta_alias.json"
VIGENCIA_ALIAS_S = 7 * 24 * 3600
VIGENCIA_SIN_ALIAS_S = 24 * 3600


class PantallasFacebook:
    def __init__(self, nav, rng: random.Random | None = None, tecleo_ms: tuple[int, int] = TECLEO_MS,
                 carpeta: Path | None = None, **esperas: int):
        self.nav = nav
        self.carpeta = carpeta  # carpeta de datos del agente (None = la de siempre)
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

    # ------------------------------------------------------------ alias de la propia cuenta (§15.1)

    def _archivo_alias(self) -> Path:
        if self.carpeta is None:
            from bot.agente import carpeta_datos

            return carpeta_datos(crear=True) / ARCHIVO_ALIAS
        return Path(self.carpeta) / ARCHIVO_ALIAS

    def _alias_guardado(self, cuenta: str) -> str | None:
        try:
            datos = json.loads(self._archivo_alias().read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        if not isinstance(datos, dict) or datos.get("cuenta") != cuenta or not isinstance(datos.get("alias"), str):
            return None
        edad = time.time() - float(datos.get("t") or 0)
        if not 0 <= edad <= (VIGENCIA_ALIAS_S if datos["alias"] else VIGENCIA_SIN_ALIAS_S):
            return None
        return datos["alias"]

    def _guardar_alias(self, cuenta: str, alias: str) -> None:
        archivo = self._archivo_alias()
        try:
            archivo.parent.mkdir(parents=True, exist_ok=True)
            tmp = archivo.with_suffix(".tmp")
            tmp.write_text(json.dumps({"cuenta": cuenta, "alias": alias, "t": time.time()}), encoding="utf-8")
            os.replace(tmp, archivo)
        except OSError as e:  # se volverá a mirar la próxima vez
            log.warning("No se pudo guardar el alias de la cuenta: %s", e)

    def alias_propio(self) -> str | None:
        """Alias de la cuenta del perfil ("" = no tiene; None = no se sabe). Se averigua una vez (abriendo su perfil)
        y se guarda en la carpeta del agente."""
        cuenta = self.cuenta_id or self.c_user()
        if not cuenta:
            return None
        alias = self._alias_guardado(cuenta)
        if alias is not None:
            return alias
        try:
            alias = perfil.alias_de_cuenta(self.contexto(), cuenta)
        except (AvisoFacebook, NavegadorCerrado):
            raise  # paradas y navegador cerrado: como en cualquier otro paso
        except Exception as e:  # noqa: BLE001 — sin alias el trabajo sigue: solo no se reconocerán respuestas con alias
            log.warning("No se pudo averiguar el alias de la cuenta: %s", e)
            return None
        if alias is not None:
            log.info("Alias de la cuenta del perfil: %s", alias or "(no tiene)")
            self._guardar_alias(cuenta, alias)
        return alias

    def _alias_para(self, cuenta_alias: str | None) -> str | None:
        """El que manda el VPS, si lo manda; si no, el que sabe el agente."""
        return cuenta_alias or self.alias_propio()

    # ------------------------------------------------------------ trabajos

    def numero_de(self, alias: str) -> str:
        return perfil.numero_de(self.contexto(), alias)

    def enviar(self, numero: str, texto: str, marca: str, antes_de_pulsar, alias: str = "") -> chat.Envio:
        return chat.enviar(self.contexto(antes_de_pulsar), numero, texto, marca, alias)

    def dm_ya_enviado(self, numero: str, marca: str, alias: str = "") -> bool | None:
        return chat.ya_enviado(self.contexto(), numero, marca, alias)

    def responder(self, url: str, cid: str, texto: str, antes_de_pulsar, cuenta_alias: str = "", nombre: str = ""):
        """Plan 2.0: `{"respuesta_id", "via", "existe"}` (comentarios.responder)."""
        return comentarios.responder(self.contexto(antes_de_pulsar), url, cid, texto, nombre, cuenta_alias)

    def ya_respondido(self, url: str, cid: str, cuenta_alias: str = "") -> bool | None:
        return comentarios.ya_respondido(self.contexto(), url, cid, self._alias_para(cuenta_alias))

    def estado_comentario(self, url: str, cid: str, cuenta_alias: str = "") -> tuple[bool | None, bool | None]:
        """(respondido, existe): lo que devuelve el trabajo `ya_respondido` (CONTRATOS §44.5 b)."""
        return comentarios.estado_comentario(self.contexto(), url, cid, self._alias_para(cuenta_alias))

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
