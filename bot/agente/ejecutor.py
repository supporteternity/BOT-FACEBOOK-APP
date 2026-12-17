"""Ejecutor: hace UN trabajo en Facebook con las pantallas y devuelve los datos del resultado (`ok`) o lanza.

Lo usa el bucle del agente (bucle.py), que es quien convierte excepciones en resultados según conste en el diario si
se pulsó Intro. Aquí solo se valida lo que manda el VPS (dato no fiable: ids con su formato, textos con tope, URLs
solo de www.facebook.com) y se llama a la pantalla que toca. Importa Playwright solo al abrir el navegador.
"""

from __future__ import annotations

import json
import logging
import os
import re
from collections.abc import Callable
from pathlib import Path
from typing import Any

from bot.agente import carpeta_datos, sesion
from bot.agente.pantallas import AntesDeEnviar, NavegadorCerrado, NoDisponible, SinCaja
from bot.agente.pantallas.comentarios import OtraPublicacion
from bot.agente.selectores import RE_RUTA_CHAT, es_de_facebook, url_publicacion
from bot.agente.trabajos import MAX_TEXTO, Trabajo, ok

log = logging.getLogger("bot.agente.ejecutor")

RE_NUMERO = re.compile(r"\d{1,25}")
RE_ALIAS = re.compile(r"[A-Za-z0-9.\-_]{1,80}")
ARCHIVO_BANDEJA = "bandeja.json"


class DatosNoValidos(AntesDeEnviar):
    """Lo que mandó el VPS no tiene el formato esperado: no se toca Facebook."""


class NoEmpezado(Exception):
    """El trabajo no se puede empezar ahora (→ `no_empezado`). No se ha tocado Facebook."""


class SesionAbierta(NoEmpezado):
    """La ventana de inicio de sesión está abierta: no se puede usar el perfil de Chrome."""


# El VPS rechaza cuerpos de más de 2 MB (bot/perfil/api.py). Una lectura más grande se recorta por el final y lo que
# queda fuera llega en la siguiente lectura: lo leído no avanza en el VPS hasta que lo recibe (revisión final, D3).
MAX_RESULTADO = 1_500_000


def recortar(datos: dict, clave: str, limite: int = MAX_RESULTADO) -> dict:
    lista = datos.get(clave)
    if not isinstance(lista, list) or len(json.dumps(datos, ensure_ascii=False).encode("utf-8")) <= limite:
        return datos
    n = len(lista)
    while n > 0 and len(json.dumps({**datos, clave: lista[:n]}, ensure_ascii=False).encode("utf-8")) > limite:
        n //= 2
    log.warning("Lectura demasiado grande: se devuelven %s de %s %s (el resto, en la siguiente)", n, len(lista), clave)
    return {**datos, clave: lista[:n], "recortado": True}


def _numero(datos: dict, clave: str = "numero", obligatorio: bool = True) -> str | None:
    v = datos.get(clave)
    if v is None and not obligatorio:
        return None
    v = str(v or "").removeprefix("perfil:")
    if not RE_NUMERO.fullmatch(v):
        raise DatosNoValidos(f"«{clave}» no es un número de Facebook")
    return v


def _texto(datos: dict, clave: str = "texto") -> str:
    v = datos.get(clave)
    if not isinstance(v, str) or not v.strip() or len(v) > MAX_TEXTO:
        raise DatosNoValidos(f"«{clave}» vacío o demasiado largo")
    return v


def _url_post(datos: dict) -> str:
    url = datos.get("url")
    if url:
        if not isinstance(url, str) or not es_de_facebook(url):
            raise DatosNoValidos("«url» no es una dirección de www.facebook.com")
        return url
    return url_publicacion(_numero(datos, "post_id"))


def _marca(datos: dict) -> str:
    v = datos.get("marca") or ""
    if not isinstance(v, str) or len(v) > 300:
        raise DatosNoValidos("«marca» no válida")
    return v.strip()


def _alias(datos: dict, clave: str = "cuenta_alias") -> str:
    v = str(datos.get(clave) or "").lstrip("@")
    return v if RE_ALIAS.fullmatch(v) else ""


def _chat(datos: dict) -> str:
    """contracts/agente-vps.md (`enviar_dm`): dato opcional `chat`, el chat conocido (`/messages/t/<id>`). Lo que no
    tenga esa forma se ignora: sin él, el DM va por su perfil → «Message»."""
    v = datos.get("chat")
    if not isinstance(v, str) or len(v) > 300 or not v.startswith("/messages/") or not RE_RUTA_CHAT.search(v):
        return ""
    return v


class Ejecutor:
    """Abre el navegador cuando hace falta y reparte cada trabajo a su pantalla."""

    def __init__(self, abrir_pantallas: Callable[[], Any] | None = None, carpeta: Path | None = None):
        self._abrir_pantallas = abrir_pantallas or _pantallas_reales
        self.carpeta = carpeta or carpeta_datos(crear=True)
        self.pantallas = None
        self.cuenta_id = ""  # la que dice el VPS (latido o datos del trabajo)
        self.ultima_cuenta: str | None = None  # c_user visto la última vez (va en el latido)
        # CONTRATOS §16: si arranca con la ventana de inicio de sesión de INICIAR-SESION abierta, no abre su Chrome.
        self.sesion_abierta = (self.carpeta / "sesion_chrome.pid").exists()
        self.version_chrome: str | None = None  # la de Chrome abierto la última vez (va en el latido)

    # ------------------------------------------------------------ navegador

    def _p(self):
        if self.sesion_abierta:
            if sesion.ventana_abierta():
                raise SesionAbierta("La ventana de inicio de sesión está abierta")
            # Sin pestañas (Mac: botón rojo) cuenta como cerrada: se cierra ese Chrome para liberar el perfil (§15.3).
            try:
                sesion.cerrar_si_sin_pestanas()
            except Exception as e:  # noqa: BLE001 — si sigue ocupado, abrir el navegador esperará o fallará
                log.warning("No se pudo cerrar el Chrome de inicio de sesión: %s", e)
            self.sesion_abierta = False
        if self.pantallas is None:
            self.pantallas = self._abrir_pantallas()
        self.pantallas.cuenta_id = self.cuenta_id
        return self.pantallas

    def cerrar(self) -> None:
        if self.pantallas is not None:
            try:
                self.pantallas.nav.cerrar()
            except Exception as e:  # noqa: BLE001
                log.warning("No se pudo cerrar el navegador: %s", e)
            self.pantallas = None

    def tras_trabajo(self) -> None:
        if self.pantallas is not None:
            try:
                self.ultima_cuenta = self.pantallas.c_user()
            except Exception as e:  # noqa: BLE001 — solo es para el latido
                log.debug("No se pudo leer la cuenta con sesión: %s", e)
            if self.version_chrome is None:
                try:
                    self.version_chrome = self.pantallas.nav.version_chrome()
                except Exception as e:  # noqa: BLE001 — solo es para el latido
                    log.debug("No se pudo leer la versión de Chrome: %s", e)

    def capturar(self, nombre: str) -> str | None:
        """PNG + HTML de la página actual (CONTRATOS §26). Solo con el navegador ya abierto: nunca lo abre para esto.
        None si no se pudo; nunca lanza (una captura no puede tapar el fallo que se quiere ver)."""
        if self.pantallas is None:
            return None
        try:
            png, _ = self.pantallas.nav.captura(nombre)
            return str(png)
        except (Exception, NavegadorCerrado) as e:  # noqa: BLE001 — el fallo de verdad ya se está tratando
            log.warning("No se pudo guardar la captura del fallo: %s", e)
            return None

    def en_blanco(self) -> None:
        if self.pantallas is not None:
            try:
                self.pantallas.en_blanco()
            except BaseException as e:  # noqa: BLE001 — también NavegadorCerrado: solo es dejarlo en blanco
                log.info("No se pudo dejar el navegador en blanco: %s", e)

    # ------------------------------------------------------------ bandeja (archivo local, solo resúmenes)

    def _recuerdo(self) -> dict:
        try:
            datos = json.loads((self.carpeta / ARCHIVO_BANDEJA).read_text(encoding="utf-8"))
            return datos if isinstance(datos, dict) else {}
        except (OSError, ValueError):
            return {}

    def _guardar_recuerdo(self, recuerdo: dict) -> None:
        archivo = self.carpeta / ARCHIVO_BANDEJA
        tmp = archivo.with_suffix(".tmp")
        tmp.write_text(json.dumps(recuerdo), encoding="utf-8")
        os.replace(tmp, archivo)

    # ------------------------------------------------------------ trabajos

    def hacer(self, t: Trabajo, antes_de_pulsar: Callable[[], None]) -> dict:
        d = t.datos
        if isinstance(d.get("cuenta_id"), str) and RE_NUMERO.fullmatch(d["cuenta_id"]):
            self.cuenta_id = d["cuenta_id"]
        metodo = getattr(self, "_" + t.tipo, None)
        if metodo is None:
            raise DatosNoValidos(f"Tipo de trabajo desconocido: {t.tipo!r}")
        return metodo(t, antes_de_pulsar)

    def _destinatario(self, d: dict) -> str:
        numero = _numero(d, obligatorio=False)
        if numero:
            return numero
        alias = str(d.get("alias") or "").lstrip("@")
        if not RE_ALIAS.fullmatch(alias):
            raise DatosNoValidos("Falta «numero» (o «alias») de la persona")
        return self._p().numero_de(alias)

    def _enviar(self, t: Trabajo, antes_de_pulsar, marca: str) -> dict:
        numero = self._destinatario(t.datos)
        texto = _texto(t.datos)
        chat = _chat(t.datos)
        extra = {"chat_url": chat} if chat else {}
        envio = self._p().enviar(numero, texto, marca, antes_de_pulsar, _alias(t.datos, "alias"), **extra)
        if envio.estado == "enviado":  # contracts/agente-vps.md: `ya_estaba` desaparece (Plan 2.0)
            r = ok(recipient_id=f"perfil:{numero}", message_id=envio.firma)
            if envio.chat_url:  # contracts/agente-vps.md: devuelve `chat` para que el VPS lo recuerde
                r["chat"] = envio.chat_url
            return r
        if envio.estado == "cerrado":
            return {"error": "cerrado"}
        return {"error": "tras_enviar", "detalle": envio.detalle or "no se pudo confirmar"}

    def _enviar_dm(self, t: Trabajo, antes_de_pulsar) -> dict:
        marca = _marca(t.datos)
        if not marca:
            raise DatosNoValidos("Un DM de un comentario necesita «marca» (utm_content de la publicación)")
        return self._enviar(t, antes_de_pulsar, marca)

    def _enviar_mensaje(self, t: Trabajo, antes_de_pulsar) -> dict:
        return self._enviar(t, antes_de_pulsar, _marca(t.datos))

    def _responder(self, t: Trabajo, antes_de_pulsar) -> dict:
        cid = _numero(t.datos, "comentario_id")
        url = _url_post(t.datos)
        nombre = str(t.datos.get("nombre") or "")[:200]  # Plan 2.0 (D7): para la @mención
        try:
            r = self._p().responder(url, cid, _texto(t.datos), antes_de_pulsar, _alias(t.datos), nombre)
        except SinCaja as e:
            return {"error": "sin_caja", "detalle": str(e)}
        except OtraPublicacion as e:  # CONTRATOS §45: no se escribió nada y el VPS no manda el DM
            return {"error": "otra_publicacion", "detalle": str(e)}
        return ok(**r)

    def _leer_comentarios(self, t: Trabajo, _antes) -> dict:
        post_id = _numero(t.datos, "post_id")
        conocidos = t.datos.get("conocidos") or []
        if not isinstance(conocidos, list):
            raise DatosNoValidos("«conocidos» no es una lista")
        conocidos = {str(c).rsplit("_", 1)[-1] for c in conocidos[:5000]}
        datos = self._p().leer_comentarios(_url_post(t.datos), conocidos, bool(t.datos.get("completo")))
        return ok(post_id=post_id, **recortar(datos, "comentarios"))

    def _leer_publicaciones(self, t: Trabajo, _antes) -> dict:
        cuenta = _numero(t.datos, "cuenta_id", obligatorio=False) or self.cuenta_id or self._p().c_user()
        if not cuenta or not RE_NUMERO.fullmatch(cuenta):
            raise DatosNoValidos("No se sabe el número de la cuenta del perfil")
        return ok(publicaciones=self._p().leer_publicaciones(cuenta, t.datos.get("reels", True) is not False))

    def _leer_notificaciones(self, t: Trabajo, _antes) -> dict:
        return ok(avisos=self._p().leer_notificaciones())  # Plan 2.0: antes «publicaciones»

    def _leer_bandeja(self, t: Trabajo, _antes) -> dict:
        crudas = t.datos.get("firmas") or {}
        if not isinstance(crudas, dict):
            raise DatosNoValidos("«firmas» no es un objeto")
        firmas = {str(k).removeprefix("perfil:"): v for k, v in crudas.items()
                  if isinstance(v, str) and RE_NUMERO.fullmatch(str(k).removeprefix("perfil:"))}
        max_chats = t.datos.get("max_chats", 15)
        max_chats = max_chats if isinstance(max_chats, int) and 1 <= max_chats <= 50 else 15
        recuerdo = self._recuerdo()
        try:
            datos = self._p().leer_bandeja(firmas, recuerdo, max_chats)
        finally:
            self._guardar_recuerdo(recuerdo)
        return ok(**recortar(datos, "chats"))

    def _comprobar_sesion(self, t: Trabajo, _antes) -> dict:
        cuenta = self._p().cuenta_en_sesion()
        self.ultima_cuenta = cuenta
        return ok(cuenta_id=cuenta, sesion=cuenta is not None)

    def _autoprueba(self, t: Trabajo, _antes) -> dict:
        bien, fallos = self._p().autoprueba()
        return ok(correcta=bien, fallos=fallos)

    def _abrir_sesion(self, t: Trabajo, _antes) -> dict:
        self.cerrar()  # el perfil de Chrome no se puede abrir dos veces
        sesion.abrir_ventana()
        self.sesion_abierta = True
        return ok(ventana=True)

    def _cerrar_sesion(self, t: Trabajo, _antes) -> dict:
        cerrada = sesion.cerrar_ventana()
        self.sesion_abierta = False
        return ok(cerrada=cerrada)

    def _actualizar(self, t: Trabajo, _antes) -> dict:
        try:
            from bot.agente import actualizar  # fase P4 (otro archivo, otro dueño)
        except ImportError:
            actualizar = None
        hacer = getattr(actualizar, "desde_trabajo", None)
        if hacer is None:
            raise NoEmpezado("Esta versión del agente aún no sabe actualizarse desde el panel")
        self.cerrar()
        return hacer(t.datos)


def _pantallas_reales():  # pragma: no cover — abre Chrome de verdad
    from bot.agente.navegador import Navegador, abrir_con_espera, asegurar_chrome
    from bot.agente.pantallas.facebook import PantallasFacebook

    asegurar_chrome()  # Mac: venir de la versión con Chrome for Testing por el panel no instala Google Chrome
    nav = abrir_con_espera(Navegador(visible=True, minimizada=True), espera_perfil_s=30)
    return PantallasFacebook(nav)


__all__ = ["DatosNoValidos", "Ejecutor", "NoDisponible", "NoEmpezado", "SesionAbierta"]
