"""Chrome del agente con un perfil propio en su carpeta de datos (copiado casi tal cual del bot de TikTok).

- Nunca toca el perfil personal del cliente.
- La sesión de Facebook se guarda en ese perfil: se inicia una vez a mano (sesion.py) y se conserva.
- Una sola pestaña de trabajo; capturas (PNG + HTML) en `capturas/` para revisar errores a distancia.
- Cambios respecto a TikTok: la carpeta del perfil es la del agente, y la copia para el correo / el VPS sale
  SIEMPRE con lo personal borroso (chats en /messages; publicaciones y comentarios en el resto). Solo esa copia sale
  de la computadora (§2.7, captura).
"""

from __future__ import annotations

import base64
import logging
import re
import sys
from datetime import datetime
from pathlib import Path
from typing import Self
from urllib.parse import urlparse

from playwright.sync_api import BrowserContext, Page, Playwright, sync_playwright
from playwright.sync_api import Error as ErrorPlaywright

from bot.agente import carpeta_datos

log = logging.getLogger("bot.agente.navegador")



def opciones_chrome() -> dict[str, str]:
    """Con qué Chrome abre Playwright el perfil: siempre Google Chrome (decisión del usuario, 5 dic). En Mac antes era
    «Google Chrome for Testing» (app aparte en el Dock), pero Facebook lo veía como «tipo de dispositivo desconocido»
    y bloqueaba el inicio de sesión. En Mac se le da la ruta (puede estar en ~/Applications); fuera de Mac, el canal.
    Ojo (25 nov): en Mac, macOS junta el Chrome del bot con el Chrome personal; por eso la persona navega con Safari."""
    if sys.platform == "darwin":
        ruta = ruta_chrome()
        if ruta is None:
            raise FaltaNavegador("Falta Google Chrome, el navegador del bot. Vuelve a ejecutar el instalador.")
        return {"executable_path": str(ruta)}
    return {"channel": "chrome"}


class FaltaNavegador(RuntimeError):
    """No está instalado el navegador que usa el bot."""


# Última vez que el agente intentó instalar Google Chrome (time.monotonic()); no más de una vez por hora.
_ultimo_intento_chrome: float | None = None
ESPERA_REINTENTO_CHROME_S = 3600


def asegurar_chrome(instalar=None, forzar: bool = False) -> bool:
    """Mac: si falta Google Chrome, lo instala (5 dic). Hace falta aquí y no solo en INSTALAR/ACTUALIZAR: la
    actualización desde el panel corre el `actualizar.py` de la versión VIEJA, que no sabe instalar Chrome.
    Devuelve True si Chrome está. Si no se puede, lo deja en el log y lo reintenta como mucho una vez por hora
    (`forzar`: sin esa espera, cuando lo pide una persona, p. ej. al abrir la ventana de inicio de sesión)."""
    import time

    global _ultimo_intento_chrome
    if sys.platform != "darwin" or ruta_chrome() is not None:
        return True
    ahora = time.monotonic()
    if not forzar and _ultimo_intento_chrome is not None and ahora - _ultimo_intento_chrome < ESPERA_REINTENTO_CHROME_S:
        return False
    _ultimo_intento_chrome = ahora
    if instalar is None:
        from bot.agente.instalador import instalar_chrome_mac as instalar
    log.warning("Falta Google Chrome, el navegador del bot: instalándolo")
    try:
        instalar()
    except Exception as e:  # noqa: BLE001 — sin Chrome, el trabajo falla con FaltaNavegador y el panel lo ve
        log.error("No se pudo instalar Google Chrome: %s", e)
        return False
    log.info("Google Chrome instalado")
    return ruta_chrome() is not None


class PerfilOcupado(RuntimeError):
    """El perfil del bot ya está abierto en otra ventana de Chrome."""


def carpeta_perfil() -> Path:
    return carpeta_datos(crear=True) / "perfil"


# Lo personal, borroso en la copia que sale de la computadora: en /messages, la lista de chats y los mensajes;
# en el resto, publicaciones y comentarios (role=article) y la lista de notificaciones. Los avisos (role=alert,
# dialog) se quedan nítidos: son lo que hay que ver. `todo` = toda la página borrosa (página que no se conoce).
_OCULTAR = """(todo) => {
  const s = document.createElement('style');
  s.setAttribute('data-bot-privado', '');
  s.textContent = todo ? 'body { filter: blur(12px) !important; }' :
                  '[role="grid"], [role="article"], [role="navigation"], [role="feed"], [role="main"] a, ' +
                  '[role="main"] [dir="auto"], [role="banner"] ' +
                  '{ filter: blur(10px) !important; }';
  (document.head || document.documentElement).appendChild(s);
}"""



# 30 nov: las capturas salen al menos Full HD de ancho (antes 1280×720, el tamaño de la ventana del bot).
ANCHO_CAPTURA = 1920
ESCALA_MAXIMA = 3
SUFIJO_CORREO = "-correo"


def copia_para_correo(png: Path) -> Path:
    """La copia de una captura que puede ir por correo (mensajes y nombres de los chats borrosos)."""
    return png.with_name(png.stem + SUFIJO_CORREO + png.suffix)


def carpeta_capturas() -> Path:
    ruta = carpeta_datos(crear=True) / "capturas"
    ruta.mkdir(parents=True, exist_ok=True)
    return ruta


# D65: cuánto se guardan las capturas (PNG + HTML de errores y avisos). Antes no se borraban nunca y, con el bot
# encendido día y noche, la carpeta crecía sin límite.
DIAS_CAPTURAS = 30

# D65: Chrome del bot sin sonido. Al abrir un vídeo (p. ej. para fijar el comentario) podía sonar en la computadora
# del cliente, también de noche. No cambia nada de lo que ve Facebook.
ARGS_CHROME = ("--mute-audio",
               # 2 dic (decisión del usuario: todo por navegador): como un Chrome normal, sin navigator.webdriver.
               "--disable-blink-features=AutomationControlled")
# Playwright añade --enable-automation (la barra «Chrome está controlado por software automatizado»): fuera.
SIN_ARGS_DE_FABRICA = ("--enable-automation",)


def limpiar_capturas(ahora: datetime | None = None, dias: int = DIAS_CAPTURAS) -> list[str]:
    """Borra las capturas de más de `dias` días. Devuelve los nombres de los archivos borrados."""
    carpeta = carpeta_datos() / "capturas"
    if not carpeta.is_dir():
        return []
    limite = (ahora or datetime.now()).timestamp() - dias * 86_400
    borrados: list[str] = []
    for archivo in carpeta.iterdir():
        try:
            if archivo.is_file() and archivo.suffix in (".png", ".html") and archivo.stat().st_mtime < limite:
                archivo.unlink()
                borrados.append(archivo.name)
        except OSError as e:  # un archivo abierto en Windows, etc.: se intenta otro día
            log.warning("No se pudo borrar la captura %s: %s", archivo.name, e)
    if borrados:
        log.info("Capturas de más de %d días borradas: %d archivos", dias, len(borrados))
    return borrados


class Navegador:
    def __init__(self, visible: bool = True, minimizada: bool = False, args_extra: tuple[str, ...] = ()):
        self.visible = visible
        self.minimizada = minimizada
        self.args_extra = tuple(args_extra)  # los tests apagan el tráfico de fondo de Chrome
        self._pw: Playwright | None = None
        self.contexto: BrowserContext | None = None
        self.pagina: Page | None = None

    # ------------------------------------------------------------ abrir / cerrar

    def abrir(self) -> Navegador:
        perfil = carpeta_perfil()
        perfil.mkdir(parents=True, exist_ok=True)
        opciones = opciones_chrome()
        self._pw = sync_playwright().start()
        try:
            self.contexto = self._pw.chromium.launch_persistent_context(
                user_data_dir=str(perfil),
                **opciones,
                headless=not self.visible,
                viewport=None,  # tamaño de ventana normal de Chrome
                args=[*ARGS_CHROME, *self.args_extra],
                ignore_default_args=list(SIN_ARGS_DE_FABRICA),
                chromium_sandbox=True,  # si no, Playwright pone --no-sandbox (barra amarilla en Chrome, 11 dic)
            )
        except ErrorPlaywright as e:
            self._pw.stop()
            self._pw = None
            texto = str(e)
            if "Executable doesn't exist" in texto or "is not found at" in texto or "distribution" in texto.lower():
                raise FaltaNavegador("Falta el navegador del bot. Vuelve a ejecutar el instalador.") from e
            if "ProcessSingleton" in texto or "SingletonLock" in texto or "already in use" in texto or "existing browser session" in texto:
                raise PerfilOcupado(
                    "El perfil del bot ya está abierto en otra ventana de Chrome. Ciérrala y vuelve a intentarlo."
                ) from e
            raise
        self.pagina = self.contexto.pages[0] if self.contexto.pages else self.contexto.new_page()
        log.info("Chrome abierto con el perfil del bot")
        if self.visible and self.minimizada:
            self.minimizar()
        return self

    def minimizar(self, intentos: int = 5) -> bool:
        """Minimiza la ventana (no la oculta ni la saca de la pantalla): el bot sigue igual y quien quiera
        mirar la abre desde el Dock / la barra de tareas. Por CDP, igual en Mac y Windows.
        Se comprueba y se reintenta: si se minimiza mientras la ventana aún se está abriendo, a veces vuelve.
        Solo se hace al arrancar: si alguien la abre para mirar, el bot no se la vuelve a esconder.
        Si falla, el bot sigue con la ventana normal (no es motivo para parar)."""
        try:
            cdp = self.contexto.new_cdp_session(self.pagina)
            ventana = cdp.send("Browser.getWindowForTarget")["windowId"]
            try:
                for _ in range(intentos):
                    cdp.send("Browser.setWindowBounds", {"windowId": ventana, "bounds": {"windowState": "minimized"}})
                    self.pagina.wait_for_timeout(1_000)  # la animación de minimizar tarda (Mac)
                    if cdp.send("Browser.getWindowBounds", {"windowId": ventana})["bounds"]["windowState"] == "minimized":
                        log.info("Ventana del bot minimizada")
                        return True
            finally:
                cdp.detach()
        except ErrorPlaywright as e:
            log.warning("No se pudo minimizar la ventana del bot: %s", e)
            return False
        log.warning("La ventana del bot no se quedó minimizada; sigue abierta (el bot funciona igual)")
        return False

    def cerrar(self) -> None:
        try:
            if self.contexto is not None:
                self.contexto.close()
        except ErrorPlaywright:
            pass  # la ventana ya estaba cerrada
        finally:
            self.contexto = None
            self.pagina = None
            if self._pw is not None:
                self._pw.stop()
                self._pw = None
        log.info("Chrome cerrado")

    def __enter__(self) -> Self:
        return self.abrir()

    def __exit__(self, *_exc) -> None:
        self.cerrar()

    # ------------------------------------------------------------ utilidades

    def captura(self, nombre: str) -> tuple[Path, Path]:
        """Guarda PNG + HTML de la página actual (nítidos, se quedan en la computadora) y una copia «-correo.png»
        con lo personal borroso: es la ÚNICA que puede subirse al VPS (correo y Administración)."""
        limpio = re.sub(r"[^\w-]+", "_", nombre).strip("_") or "captura"
        base = carpeta_capturas() / f"{datetime.now():%Y%m%d-%H%M%S}-{limpio}"
        png, html = base.with_suffix(".png"), base.with_suffix(".html")
        html.write_text(self.pagina.content(), encoding="utf-8")
        self._foto(png)
        ruta = urlparse(self.pagina.url or "").path or "/"
        conocida = ruta.startswith(("/messages", "/notifications", "/profile.php", "/checkpoint", "/login")) or \
            "/posts/" in ruta or "/reel/" in ruta
        self.pagina.evaluate(_OCULTAR, not conocida and ruta not in ("/", ""))
        try:
            self._foto(copia_para_correo(png))
        finally:
            self.pagina.evaluate("document.querySelectorAll('style[data-bot-privado]').forEach(e => e.remove())")
        return png, html

    def cookie(self, nombre: str, url: str = "https://www.facebook.com") -> str | None:
        """Valor de una cookie del perfil del agente (p. ej. `c_user`: la cuenta con la sesión iniciada)."""
        for c in self.contexto.cookies(url):
            if c.get("name") == nombre:
                return c.get("value") or None
        return None

    def _foto(self, ruta: Path) -> None:
        """Captura de lo que se ve, con al menos `ANCHO_CAPTURA` píxeles de ancho. Durante la foto se sube la densidad
        de píxeles (mismo tamaño de página) y después se vuelven a poner los valores EXACTOS de antes. La sesión de
        Chrome se queda abierta: al cerrarla, Chrome quita todos los ajustes de pantalla y la página cambiaba de tamaño
        (visto al probarlo, 30 nov). Si algo falla, la captura normal de Playwright."""
        pagina = self.pagina
        try:
            w, h, densidad = pagina.evaluate("[innerWidth, innerHeight, devicePixelRatio]")
            escala = min(ESCALA_MAXIMA, ANCHO_CAPTURA / w) if w else 1
            if escala <= densidad:
                pagina.screenshot(path=str(ruta))
                return
            cdp = self._sesion_cdp()
            cdp.send("Emulation.setDeviceMetricsOverride",
                     {"width": w, "height": h, "deviceScaleFactor": escala, "mobile": False})
            try:
                datos = cdp.send("Page.captureScreenshot", {"format": "png"})["data"]
            finally:
                cdp.send("Emulation.setDeviceMetricsOverride",
                         {"width": w, "height": h, "deviceScaleFactor": densidad, "mobile": False})
            ruta.write_bytes(base64.b64decode(datos))
        except Exception as e:  # noqa: BLE001 — sin alta resolución, la captura normal sirve igual
            log.info("Captura sin alta resolución: %s", e)
            pagina.screenshot(path=str(ruta))

    def version_chrome(self) -> str | None:
        """La versión de Chrome abierto (va en el latido; p. ej. «131.0.6778.33»). None si no se puede saber."""
        try:
            producto = str(self._sesion_cdp().send("Browser.getVersion").get("product") or "")
        except Exception as e:  # noqa: BLE001 — solo es un dato para el panel
            log.debug("No se pudo leer la versión de Chrome: %s", e)
            return None
        version = producto.rsplit("/", 1)[-1][:40]
        return version if re.fullmatch(r"[0-9.]{1,40}", version) else None

    def _sesion_cdp(self):
        if getattr(self, "_cdp", None) is None or self._cdp[0] is not self.pagina:
            self._cdp = (self.pagina, self.contexto.new_cdp_session(self.pagina))
        return self._cdp[1]

    def esperar_a_que_cierren(self) -> None:
        """Bloquea hasta que la persona cierre la ventana (todas las pestañas) o salga de Chrome.
        En Mac, cerrar la ventana no cierra Chrome: por eso se espera a que no quede ninguna pestaña."""
        try:
            while self.contexto.pages:
                self.contexto.pages[0].wait_for_event("close", timeout=0)
        except ErrorPlaywright:
            pass  # Chrome se cerró del todo (⌘Q / salir)


def abrir_con_espera(nav: Navegador, espera_perfil_s: float = 0, pausa_s: float = 2) -> Navegador:
    """Abre el navegador; si el perfil está ocupado, reintenta hasta `espera_perfil_s` (el Chrome del servicio
    recién parado puede tardar unos segundos en cerrarse, sobre todo en Windows)."""
    import time

    limite = time.monotonic() + espera_perfil_s
    while True:
        try:
            return nav.abrir()
        except PerfilOcupado:
            if time.monotonic() >= limite:
                raise
            time.sleep(pausa_s)


def ruta_chrome() -> Path | None:
    """El mismo navegador que usa el bot: Google Chrome instalado. None si falta."""
    import os

    if sys.platform == "darwin":
        from bot.agente.instalador import ruta_chrome as ruta_en_mac  # solo biblioteca estándar

        return ruta_en_mac(sistema="darwin")
    if sys.platform.startswith("win"):
        candidatos = [Path(os.environ.get(v, "")) / "Google/Chrome/Application/chrome.exe"
                      for v in ("PROGRAMFILES", "PROGRAMFILES(X86)", "LOCALAPPDATA") if os.environ.get(v)]
    else:
        candidatos = [Path("/usr/bin/google-chrome"), Path("/opt/google/chrome/chrome")]
    return next((c for c in candidatos if c.exists()), None)


# Mismo almacén de claves que el Chrome que abre Playwright: así el bot puede leer las cookies de la sesión
# que la persona inicia aquí (con el llavero normal de la Mac quedarían cifradas con otra clave).
ARGS_PERFIL = ["--use-mock-keychain", "--password-store=basic", "--no-first-run", "--no-default-browser-check"]


def _perfil_en_uso(perfil: Path) -> bool:
    """Chrome deja `SingletonLock` → «equipo-pid» mientras usa el perfil. Si ese proceso ya no existe, está libre."""
    import os
    import sys

    if sys.platform == "win32":
        # En Windows Chrome no usa SingletonLock sino `lockfile`, abierto en exclusiva mientras usa el perfil.
        candado = perfil / "lockfile"
        if not candado.exists():
            return False
        try:
            with open(candado, "a"):
                return False
        except OSError:
            return True
    candado = perfil / "SingletonLock"
    if not candado.is_symlink():
        return candado.exists()
    try:
        pid = int(os.readlink(candado).rsplit("-", 1)[1])
        os.kill(pid, 0)
    except (ValueError, IndexError, ProcessLookupError):
        return False
    except (PermissionError, OSError):
        return True
    return True
