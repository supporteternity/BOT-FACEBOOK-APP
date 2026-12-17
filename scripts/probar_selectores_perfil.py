"""Fase 0 del perfil (DISENO-PERFIL.md §7.3, paso 3): ¿encuentra el agente lo que busca en Facebook? OK / FALLA.

Por defecto es un ENSAYO: no abre Chrome ni Facebook. Solo enseña qué pantallas miraría y qué selectores.

Con `--de-verdad` (solo con permiso del dueño para ese día y con una persona delante de la computadora):
- para el agente mientras dura la prueba y lo vuelve a arrancar al final;
- abre el Chrome del bot con su sesión y SOLO MIRA: entra en cada pantalla y cuenta lo que encuentra.
  No escribe, no envía, no comenta, no hace clic.
- Guarda el HTML y una captura de cada pantalla en <datos del agente>/calibracion/<fecha> para calibrar.
- Pide escribir «SI» antes de empezar.

Uso (desde la carpeta del bot, en la computadora del perfil):
    python scripts/probar_selectores_perfil.py                        # ensayo, no toca nada
    python scripts/probar_selectores_perfil.py --de-verdad \\
        --publicacion URL --reel URL --chat URL_DEL_CHAT_CON_UNA_CUENTA_DE_PRUEBA

Los selectores salen de `bot/agente/selectores.py` (fase P3): objetos con `nombre`, `css`, `pantalla` y `estado`.
"""

from __future__ import annotations

import argparse
import importlib
import importlib.util
import sys
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path

APP = Path(__file__).resolve().parents[1]

# Pantallas fijas y las que necesitan una URL de la persona (§7.3, paso 3).
PANTALLAS_FIJAS = {
    "notificaciones": "https://www.facebook.com/notifications",
    "biografia": "https://www.facebook.com/me",
    "chats": "https://www.facebook.com/messages/t/",
    "solicitudes": "https://www.facebook.com/messages/requests/",
}
PANTALLAS_CON_URL = ("publicacion", "reel", "chat")
# Pantallas de selectores.py que se miran en otra de las de arriba (11 dic: si no, nunca se comprobaban).
OTRO_NOMBRE = {"comentarios": "publicacion", "bandeja": "chats"}
ESPERA_PAGINA_MS = 4000


@dataclass
class Fila:
    pantalla: str
    nombre: str
    resultado: str  # OK | FALLA | SIN COMPROBAR | ENSAYO
    estado: str = ""
    detalle: str = ""


def _cargar_instalador():
    clave = "bot.agente.instalador"
    if clave in sys.modules:
        return sys.modules[clave]
    spec = importlib.util.spec_from_file_location(clave, APP / "bot" / "agente" / "instalador.py")
    modulo = importlib.util.module_from_spec(spec)
    sys.modules[clave] = modulo
    spec.loader.exec_module(modulo)
    return modulo


def cargar_selectores(nombre_modulo: str = "bot.agente.selectores") -> list:
    """Todos los selectores del módulo (lo que tenga nombre, css, pantalla y estado). Vacío si aún no existe."""
    if str(APP) not in sys.path:
        sys.path.insert(0, str(APP))
    try:
        modulo = importlib.import_module(nombre_modulo)
    except ImportError:
        return []
    vistos, lista = set(), []
    todos = getattr(modulo, "todos", None)  # 11 dic: selectores.py los guarda en un diccionario (`todos()`)
    for valor in [*(todos().values() if callable(todos) else []), *vars(modulo).values()]:
        if all(hasattr(valor, a) for a in ("nombre", "css", "pantalla", "estado")) and id(valor) not in vistos:
            vistos.add(id(valor))
            lista.append(valor)
    return sorted(lista, key=lambda s: (str(s.pantalla), str(s.nombre)))


def _clave(pantalla: str) -> str:
    clave = str(pantalla).strip().lower().replace("ó", "o").replace("í", "i").replace(" ", "_")
    return OTRO_NOMBRE.get(clave, clave)


def urls_de_pantallas(publicacion: str | None = None, reel: str | None = None, chat: str | None = None) -> dict:
    urls = dict(PANTALLAS_FIJAS)
    for nombre, url in (("publicacion", publicacion), ("reel", reel), ("chat", chat)):
        if url:
            if not url.startswith("https://www.facebook.com/"):
                raise ValueError(f"La URL de «{nombre}» tiene que ser de https://www.facebook.com/")
            urls[nombre] = url
    return urls


def plan(selectores: Iterable, urls: dict) -> list[Fila]:
    """Lo que se miraría, sin abrir nada."""
    filas = []
    for s in selectores:
        clave = _clave(s.pantalla)
        if "{" in str(s.css):
            filas.append(Fila(clave, s.nombre, "SIN COMPROBAR", str(s.estado), "necesita datos de una persona"))
        elif clave in urls:
            filas.append(Fila(clave, s.nombre, "ENSAYO", str(s.estado), urls[clave]))
        elif clave in PANTALLAS_CON_URL:
            filas.append(Fila(clave, s.nombre, "SIN COMPROBAR", str(s.estado), f"falta --{clave} URL"))
        else:
            filas.append(Fila(clave, s.nombre, "SIN COMPROBAR", str(s.estado), "pantalla sin URL en este script"))
    return filas


def imprimir(filas: list[Fila]) -> None:
    if not filas:
        print("No hay selectores que probar: falta bot/agente/selectores.py (fase P3).")
        return
    ancho = max(len(f.pantalla) for f in filas)
    nombre = max(len(f.nombre) for f in filas)
    for f in filas:
        print(f"{f.pantalla:<{ancho}}  {f.nombre:<{nombre}}  {f.resultado:<13}  {f.estado:<12}  {f.detalle}")
    cuenta = {r: sum(f.resultado == r for f in filas) for r in ("OK", "FALLA", "SIN COMPROBAR", "ENSAYO")}
    print("\n" + " · ".join(f"{r}: {n}" for r, n in cuenta.items() if n))


def confirmar(preguntar: Callable[[str], str] = input, es_terminal: bool | None = None) -> bool:
    """Solo con una persona delante (terminal) que escriba SI."""
    if es_terminal is None:
        es_terminal = sys.stdin is not None and sys.stdin.isatty()
    if not es_terminal:
        print("La prueba de verdad necesita una persona delante de la computadora. No se hace nada.")
        return False
    print("Vas a abrir Facebook con la cuenta del perfil. Solo se mira: no se escribe ni se envía nada.")
    print("Hazlo solo con permiso del dueño para hoy.")
    try:
        return preguntar("Escribe SI para seguir: ").strip() == "SI"
    except EOFError:
        return False


def guardar_pantalla(pagina, carpeta: Path, nombre: str) -> None:
    """Guarda el HTML, una captura y la dirección de la pantalla (para calibrar los selectores a distancia, 11 dic).
    Si no se puede, se avisa y la prueba sigue."""
    carpeta.mkdir(parents=True, exist_ok=True)
    try:
        (carpeta / f"{nombre}.url.txt").write_text(str(pagina.url), encoding="utf-8")
        (carpeta / f"{nombre}.html").write_text(pagina.content(), encoding="utf-8")
        pagina.screenshot(path=str(carpeta / f"{nombre}.png"), full_page=False)
    except Exception as e:  # noqa: BLE001
        print(f"  (no se pudo guardar la pantalla {nombre}: {type(e).__name__})")


def probar_de_verdad(selectores: list, urls: dict) -> list[Fila]:  # pragma: no cover — Facebook real (fase 0)
    """Abre el Chrome del bot (con su sesión), entra en cada pantalla y cuenta los elementos. No actúa."""
    from patchright.sync_api import sync_playwright

    inst = _cargar_instalador()
    datos = inst.carpeta_datos(crear=True)
    chrome = inst.ruta_chrome(inst.app_instalada(datos))
    if chrome is None:
        raise SystemExit("No encuentro el navegador del bot. Abre otra vez INSTALAR.")
    filas = plan(selectores, urls)
    por_pantalla: dict[str, list[Fila]] = {}
    for f in filas:
        if f.resultado == "ENSAYO":
            por_pantalla.setdefault(f.pantalla, []).append(f)
    css = {s.nombre: s.css for s in selectores}
    from datetime import datetime

    carpeta = datos / "calibracion" / datetime.now().strftime("%Y%m%d-%H%M%S")
    instalado = inst.servicio_instalado("agente")
    if instalado:
        inst.parar("agente")
        inst.cerrar_chrome_del_bot(datos / "perfil")
    try:
        with sync_playwright() as p:
            contexto = p.chromium.launch_persistent_context(
                str(datos / "perfil"), executable_path=str(chrome), headless=False, args=inst.ARGS_PERFIL,
                chromium_sandbox=True)
            pagina = contexto.pages[0] if contexto.pages else contexto.new_page()
            try:
                pagina.goto("https://www.facebook.com/", wait_until="domcontentloaded")
                pagina.wait_for_timeout(ESPERA_PAGINA_MS)
                guardar_pantalla(pagina, carpeta, "inicio")
                for pantalla, lista in por_pantalla.items():
                    try:
                        pagina.goto(urls[pantalla], wait_until="domcontentloaded")
                        pagina.wait_for_timeout(ESPERA_PAGINA_MS)
                    except Exception as e:  # noqa: BLE001 — una pantalla que no carga no corta las demás
                        for f in lista:
                            f.resultado, f.detalle = "FALLA", f"no cargó: {type(e).__name__}"
                        continue
                    guardar_pantalla(pagina, carpeta, pantalla)
                    for f in lista:
                        try:
                            n = pagina.locator(css[f.nombre]).count()
                            f.resultado, f.detalle = ("OK", f"{n} encontrados") if n else ("FALLA", "0 encontrados")
                        except Exception as e:  # noqa: BLE001
                            f.resultado, f.detalle = "FALLA", type(e).__name__
            finally:
                contexto.close()
    finally:
        if instalado:
            inst.arrancar("agente")
    print(f"\nPantallas guardadas (HTML y captura) en: {carpeta}\nComprime esa carpeta y mándala a soporte.")
    return filas


def main(argv: list[str] | None = None, preguntar: Callable[[str], str] = input,
         es_terminal: bool | None = None) -> int:
    parser = argparse.ArgumentParser(description="Fase 0: ¿encuentra el agente lo que busca en Facebook? (sin actuar)")
    parser.add_argument("--de-verdad", action="store_true",
                        help="Abre Facebook de verdad (solo con permiso del dueño). Sin esto, solo ensayo.")
    parser.add_argument("--publicacion", help="URL de una publicación del perfil con comentarios")
    parser.add_argument("--reel", help="URL de un reel del perfil")
    parser.add_argument("--chat", help="URL del chat con una cuenta de prueba de la agencia")
    args = parser.parse_args(argv)
    try:
        urls = urls_de_pantallas(args.publicacion, args.reel, args.chat)
    except ValueError as e:
        print(e)
        return 2
    selectores = cargar_selectores()
    if not args.de_verdad:
        print("ENSAYO: no se abre Chrome ni Facebook. Para la prueba real: --de-verdad (con permiso del dueño).\n")
        imprimir(plan(selectores, urls))
        return 0
    if not selectores:
        imprimir([])
        return 1
    if not confirmar(preguntar, es_terminal):
        print("Cancelado. No se ha tocado nada.")
        return 1
    filas = probar_de_verdad(selectores, urls)
    imprimir(filas)
    return 1 if any(f.resultado == "FALLA" for f in filas) else 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
